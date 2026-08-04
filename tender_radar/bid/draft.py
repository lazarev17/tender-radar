"""Bid pack generation.

Three passes, in this order, because doing it in one pass produces confident
nonsense:

  1. EXTRACT   — pull the buyer's actual requirements out of the notice and any
                 attached documents. Structured, no drafting.
  2. MAP       — for each requirement, decide whether the evidence library can
                 support a response. Requirements with no evidence become
                 explicit gaps, not invented claims.
  3. DRAFT     — write each section using ONLY the mapped evidence, marking
                 every unsupported point as [GAP: ...] inline.

The gaps are the deliverable as much as the prose is. A bid document that
quietly fabricates an ISO 27001 certificate is worse than no document — in UK
procurement a false declaration is grounds for exclusion from public contracts,
and under the Procurement Act 2023 it can put you on the central debarment list.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any

import httpx
from anthropic import Anthropic

from ..config import evidence_by_id, profile, settings
from ..models import Tender
from ..scoring import _parse_json

log = logging.getLogger(__name__)


@dataclass
class Requirement:
    id: str
    text: str
    category: str            # technical | commercial | compliance | social_value | process
    mandatory: bool
    weighting: str | None = None
    evidence_ids: list[str] = field(default_factory=list)
    coverage: str = "none"   # strong | partial | none
    gap_note: str | None = None


@dataclass
class BidPack:
    tender: Tender
    requirements: list[Requirement]
    sections: dict[str, str]
    gaps: list[str]
    clarifications: list[str]
    go_no_go: str


# ---------------------------------------------------------------------------
# 1. EXTRACT
# ---------------------------------------------------------------------------

EXTRACT_SYSTEM = """You extract procurement requirements from tender notices.

Output every distinct thing the supplier must do, prove, or hold. Split \
compound sentences into separate requirements. Do not summarise, do not \
editorialise, do not add requirements that are not in the text.

Classify each as:
  technical     — what must be built or delivered
  commercial    — pricing, contract terms, value, duration
  compliance    — certifications, insurance, accreditation, legal standing
  social_value  — social value, environmental, employment commitments
  process       — submission format, deadlines, clarification windows

Return ONLY JSON:
{"requirements":[{"id":"R1","text":"...","category":"technical","mandatory":true,"weighting":"30%"}],
 "award_criteria":"...","clarifications":["question the buyer has not answered"]}"""


def fetch_documents(t: Tender, max_docs: int = 5, max_chars: int = 40000) -> str:
    """Best-effort pull of attached tender documents. Many buyers put the real
    requirements in a PDF and leave the notice description near-empty."""
    chunks: list[str] = []
    for doc in t.documents[:max_docs]:
        url = doc.get("url")
        if not url:
            continue
        try:
            resp = httpx.get(url, timeout=30.0, follow_redirects=True)
            resp.raise_for_status()
            ctype = resp.headers.get("content-type", "")
            if "pdf" in ctype:
                text = _pdf_text(resp.content)
            elif "text" in ctype or "html" in ctype:
                text = re.sub(r"<[^>]+>", " ", resp.text)
            else:
                continue
            chunks.append(f"--- {doc.get('title') or url} ---\n{text}")
        except Exception as exc:  # noqa: BLE001
            log.warning("could not fetch %s: %s", url, exc)
    return "\n\n".join(chunks)[:max_chars]


def _pdf_text(data: bytes) -> str:
    try:
        import io

        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        return "\n".join((p.extract_text() or "") for p in reader.pages[:40])
    except Exception:  # noqa: BLE001
        return ""


class BidDrafter:
    def __init__(self, api_key: str | None = None):
        key = api_key or os.getenv("ANTHROPIC_API_KEY")
        if not key:
            raise RuntimeError("ANTHROPIC_API_KEY not set")
        self.client = Anthropic(api_key=key)
        self.model = settings()["drafting"]["model"]
        self.profile = profile()
        self.evidence = evidence_by_id()

    def _ask(self, system: str, user: str, max_tokens: int = 3000) -> str:
        resp = self.client.messages.create(
            model=self.model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        return "".join(b.text for b in resp.content if b.type == "text")

    # -- pass 1 -------------------------------------------------------------
    def extract(self, t: Tender, doc_text: str = "") -> tuple[list[Requirement], list[str]]:
        body = f"""TITLE: {t.title}
BUYER: {t.buyer_name} ({t.buyer_country})
VALUE: {t.value_amount} {t.value_currency}
DEADLINE: {t.deadline}
PROCEDURE: {t.procedure_type}

NOTICE DESCRIPTION
{t.description}

ATTACHED DOCUMENTS
{doc_text or '(none retrieved — requirements may be incomplete)'}"""

        data = _parse_json(self._ask(EXTRACT_SYSTEM, body, max_tokens=4000))
        reqs = [
            Requirement(
                id=r.get("id") or f"R{i+1}",
                text=r["text"],
                category=r.get("category", "technical"),
                mandatory=bool(r.get("mandatory", False)),
                weighting=r.get("weighting"),
            )
            for i, r in enumerate(data.get("requirements", []))
        ]
        return reqs, data.get("clarifications", []) or []

    # -- pass 2 -------------------------------------------------------------
    def map_evidence(self, reqs: list[Requirement]) -> list[Requirement]:
        ev_summary = "\n".join(
            f"{e['id']}: {e['title']} | themes: {', '.join(e.get('themes', []))} | "
            f"problem: {e.get('problem', '')[:200]} | outcomes: {'; '.join(e.get('outcomes', []))}"
            for e in self.profile.get("evidence", [])
        )
        certs = "\n".join(
            f"{c['name']}: {c.get('status')}" for c in self.profile["eligibility"]["certifications"]
        )
        policies = "\n".join(
            f"{k}: {v.get('status', 'HELD') if isinstance(v, dict) else 'HELD'}"
            for k, v in self.profile.get("policies", {}).items()
        )

        system = """For each requirement, decide honestly whether the company can \
evidence a response.

coverage = "strong"  only if a specific evidence entry or a held certification \
directly addresses it.
coverage = "partial" if adjacent experience exists but not a direct match.
coverage = "none"    if nothing supports it. Say plainly what is missing.

Do not stretch. A firm that has never done X should show coverage "none" for X. \
Return ONLY JSON: {"mapped":[{"id":"R1","evidence_ids":["EV-001"],"coverage":"strong","gap_note":null}]}"""

        user = f"""EVIDENCE LIBRARY
{ev_summary}

CERTIFICATIONS
{certs}

POLICY POSITIONS
{policies}

REQUIREMENTS
{json.dumps([{'id': r.id, 'text': r.text, 'category': r.category, 'mandatory': r.mandatory} for r in reqs], indent=1)}"""

        data = _parse_json(self._ask(system, user, max_tokens=3000))
        by_id = {m["id"]: m for m in data.get("mapped", [])}
        for r in reqs:
            m = by_id.get(r.id, {})
            r.evidence_ids = m.get("evidence_ids", []) or []
            r.coverage = m.get("coverage", "none")
            r.gap_note = m.get("gap_note")
        return reqs

    # -- pass 3 -------------------------------------------------------------
    def draft_section(self, section: str, t: Tender, reqs: list[Requirement]) -> str:
        relevant = [r for r in reqs if _section_matches(section, r)] or reqs
        ev_full = {
            eid: self.evidence[eid]
            for r in relevant
            for eid in r.evidence_ids
            if eid in self.evidence
        }

        ev_text = "\n\n".join(
            f"""{e['id']} — {e['title']}
Client: {'[ANONYMISE: ' + e.get('client_type', 'client') + ']' if not e.get('publishable') else e.get('client')}
Role: {e.get('role')}
Problem: {e.get('problem')}
Solution: {e.get('solution')}
Outcomes: {'; '.join(e.get('outcomes', []))}
Tech: {', '.join(e.get('tech', []))}"""
            for e in ev_full.values()
        )

        policies = self.profile.get("policies", {})
        policy_text = "\n".join(
            f"{k}: {v.get('text') or '[NOT HELD: ' + str(v.get('note', '')) + ']'}"
            for k, v in policies.items() if isinstance(v, dict)
        )

        system = f"""Draft the "{section.replace('_', ' ')}" section of a public sector \
tender response for a 10-person software company.

HARD RULES
1. Every factual claim about past work must trace to a supplied evidence entry. \
If it does not, write [GAP: what evidence is needed] inline instead.
2. Never claim a certification, accreditation, insurance level, headcount, \
turnover or clearance that is not supplied. Write [GAP: ...] instead.
3. Where an evidence entry is marked ANONYMISE, describe the client by type \
("a UK NHS provider") and never name them.
4. Answer the buyer's requirement directly in the first sentence of each \
paragraph. Evaluators score against the question, not against your narrative.
5. British English. No marketing adjectives ("cutting-edge", "world-class", \
"seamless", "robust"). Concrete nouns and verbs.
6. 350–600 words. Prose with sub-headings where it helps. No bullet-point soup.

Write the section body only. No preamble, no title, no commentary."""

        user = f"""BUYER: {t.buyer_name}
REQUIREMENT: {t.title}
CONTEXT: {t.description[:2000]}

REQUIREMENTS THIS SECTION MUST ADDRESS
{chr(10).join(f'- [{r.id}] ({r.coverage}) {r.text}' + (f'  << GAP: {r.gap_note}' if r.gap_note else '') for r in relevant)}

EVIDENCE AVAILABLE
{ev_text or '(no evidence entries mapped — this section will be mostly gaps)'}

POLICY POSITIONS
{policy_text}

CAPABILITIES
{chr(10).join('- ' + c for c in self.profile['capabilities']['primary'])}

DIFFERENTIATORS
{chr(10).join('- ' + c for c in self.profile['capabilities']['differentiators'])}"""

        return self._ask(system, user, max_tokens=2500).strip()

    # -- orchestration ------------------------------------------------------
    def build(self, t: Tender, with_documents: bool = True) -> BidPack:
        doc_text = fetch_documents(t) if with_documents else ""
        reqs, clarifications = self.extract(t, doc_text)
        reqs = self.map_evidence(reqs)

        sections: dict[str, str] = {}
        for name in settings()["drafting"]["sections"]:
            log.info("drafting %s", name)
            sections[name] = self.draft_section(name, t, reqs)

        gaps = [
            f"[{r.id}] {r.text} — {r.gap_note or 'no supporting evidence'}"
            for r in reqs
            if r.coverage == "none"
        ]
        mandatory_gaps = [r for r in reqs if r.coverage == "none" and r.mandatory]

        if mandatory_gaps:
            go = (
                f"NO-GO (conditional). {len(mandatory_gaps)} mandatory requirement(s) "
                "have no supporting evidence. Close these or do not submit."
            )
        elif any(r.coverage == "partial" and r.mandatory for r in reqs):
            go = "GO WITH RISK. All mandatory requirements are addressable but some rest on partial evidence."
        else:
            go = "GO. All mandatory requirements map to held evidence."

        return BidPack(
            tender=t,
            requirements=reqs,
            sections=sections,
            gaps=gaps,
            clarifications=clarifications,
            go_no_go=go,
        )


SECTION_CATEGORY = {
    "understanding_of_requirement": {"technical", "commercial", "process"},
    "technical_approach": {"technical"},
    "relevant_experience": {"technical"},
    "team_and_capability": {"technical", "compliance"},
    "delivery_plan_and_risk": {"technical", "process", "commercial"},
    "data_protection_and_security": {"compliance"},
    "ai_assurance": {"technical", "compliance"},
    "social_value": {"social_value"},
    "assumptions_and_clarifications": {"commercial", "process"},
}


def _section_matches(section: str, r: Requirement) -> bool:
    return r.category in SECTION_CATEGORY.get(section, set())
