"""Stage 2: Claude relevance scoring.

Only tenders that cleared the deterministic gate get here, and results are
cached against notice content — so a daily run typically scores 5–30 notices,
not thousands.

The scorer is told to be sceptical on purpose. A scorer that returns 80 for
everything is worse than no scorer, because it destroys the trust that makes
you open the digest at all.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

from anthropic import Anthropic

from .config import profile, settings
from .models import Tender

log = logging.getLogger(__name__)

SYSTEM = """You are a bid qualification analyst for a small software company. \
You decide whether a public sector tender is worth the company spending 20–60 \
hours writing a response.

You are deliberately hard to please. Most tenders are a poor fit and should \
score below 50. Reserve 80+ for tenders where the company's documented past \
work maps almost directly onto what the buyer is asking for.

Score bands:
  85-100  Direct hit. Named evidence maps to the requirement. Bid.
  65-84   Credible. Real overlap but some stretch or an unproven area.
  40-64   Peripheral. Would need partnering or a capability we cannot evidence.
  0-39    Not our work.

Penalise, do not reward:
  - Buyer wants an incumbent-scale supplier (framework panels, multi-year MSA,
    turnover thresholds, large delivery teams).
  - The deliverable is staff supply, hardware, or licence resale.
  - The domain requires accreditation the company does not hold.
  - The scope is vague enough that the buyer probably has a preferred supplier.

Cite evidence IDs only from the evidence library given to you. If no evidence \
entry genuinely supports a claim of relevant experience, say so and cap the \
score at 64.

Return ONLY a JSON object, no prose, no markdown fences:
{"score": int, "reason": "<=45 words, specific, names the deciding factor",
 "matched_evidence": ["EV-001"], "risks": ["..."], "bid_type": "direct|partner|framework_only|skip"}"""


def _profile_brief() -> str:
    p = profile()
    caps = p["capabilities"]
    ev_lines = []
    for e in p.get("evidence", []):
        ev_lines.append(
            f"- {e['id']} | {e['title']} | client type: {e.get('client_type')} | "
            f"themes: {', '.join(e.get('themes', []))} | "
            f"outcomes: {'; '.join(e.get('outcomes', [])[:2])}"
        )

    gaps = [
        c["name"] for c in p["eligibility"].get("certifications", [])
        if c.get("status") == "MISSING"
    ]
    frameworks = [
        f["name"] for f in p["eligibility"].get("frameworks", []) if f.get("status") == "HELD"
    ]

    return f"""COMPANY
{p['identity']['legal_name']} — {p['identity']['headcount']} people, {p['identity']['registered_office']['country']}.
SME status: {p['identity'].get('sme_status')}. UK entity: {p['identity']['uk_presence']['has_uk_entity']}.

PRIMARY CAPABILITIES
{chr(10).join('- ' + c for c in caps['primary'])}

DIFFERENTIATORS
{chr(10).join('- ' + c for c in caps['differentiators'])}

TECH
{', '.join(caps['tech_stack']['languages'] + caps['tech_stack']['frontend'] + caps['tech_stack']['backend'] + caps['tech_stack']['ai'])}

EVIDENCE LIBRARY (the only past performance that can be claimed)
{chr(10).join(ev_lines)}

ACCREDITATIONS NOT HELD: {', '.join(gaps) or 'none'}
FRAMEWORKS HELD: {', '.join(frameworks) or 'none'}
COMMERCIAL WINDOW: £{p['targeting']['min_value']:,}–£{p['targeting']['max_value']:,}
WILL NOT BID: {', '.join(p['targeting']['hard_exclusions'])}"""


def _tender_brief(t: Tender) -> str:
    return f"""TENDER
Source: {t.source}
Title: {t.title}
Buyer: {t.buyer_name} ({t.buyer_country})
CPV: {', '.join(t.cpv_codes) or 'not stated'}
Value: {t.value_amount or 'not stated'} {t.value_currency or ''}
Deadline: {t.deadline} ({t.days_to_deadline} days away)
Procedure: {t.procedure_type or 'not stated'}
Gate signals already detected: {', '.join(t.gate_signals[:12]) or 'none'}

DESCRIPTION
{(t.description or '(no description published)')[:6000]}"""


class Scorer:
    def __init__(self, api_key: str | None = None):
        key = api_key or os.getenv("ANTHROPIC_API_KEY")
        if not key:
            raise RuntimeError("ANTHROPIC_API_KEY not set")
        self.client = Anthropic(api_key=key)
        self.model = settings()["scoring"]["model"]
        self._brief = _profile_brief()

    def score(self, t: Tender) -> Tender:
        try:
            resp = self.client.messages.create(
                model=self.model,
                max_tokens=600,
                system=SYSTEM,
                messages=[{
                    "role": "user",
                    "content": f"{self._brief}\n\n---\n\n{_tender_brief(t)}",
                }],
            )
            raw = "".join(b.text for b in resp.content if b.type == "text")
            data = _parse_json(raw)
        except Exception as exc:  # noqa: BLE001 - never let one bad notice kill the run
            log.error("scoring failed for %s: %s", t.source_id, exc)
            t.score, t.score_reason = 0, f"scoring error: {exc}"
            return t

        t.score = int(data.get("score", 0))
        t.score_reason = str(data.get("reason", ""))[:400]
        t.matched_evidence = list(data.get("matched_evidence", []) or [])
        for r in data.get("risks", []) or []:
            t.blockers.append(f"risk: {r}")
        t.raw["bid_type"] = data.get("bid_type")
        return t


def _parse_json(raw: str) -> dict[str, Any]:
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.MULTILINE).strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if match:
            return json.loads(match.group(0))
        raise
