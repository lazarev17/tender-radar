"""Stage 1: deterministic qualification. No LLM, no cost.

Two outputs per tender:
  * signals  — reasons this looks like our kind of work (drives whether we pay
               for a Claude score at all)
  * blockers — reasons we cannot or should not bid

A tender with blockers is never scored and never drafted. That is the whole
point: bid/no-bid discipline is what makes a small team's tender pipeline
survivable. Chasing everything is how 10-person firms burn a month writing
losing bids.
"""

from __future__ import annotations

import re
from typing import Any

from .config import cpv_prefixes, profile
from .models import Tender

# Rough FX for the value gate only. Not for anything that matters.
FX_TO_GBP = {"GBP": 1.0, "EUR": 0.85, "USD": 0.79, "SEK": 0.075, "DKK": 0.11, "NOK": 0.072}

CAPABILITY_KEYWORDS = [
    "software development", "bespoke software", "custom software", "application development",
    "web application", "digital service", "saas", "platform development", "system integration",
    "api", "data platform", "database", "legacy replacement", "replatform", "migration",
    "artificial intelligence", "machine learning", "llm", "large language model",
    "natural language", "automation", "clinical audit", "electronic patient record",
    "case management", "workflow", "dashboard", "management information", "reporting",
    "user research", "discovery", "prototype", "agile delivery", "digital outcomes",
]

EXCLUSION_PATTERNS = [
    (r"\b(security clearance|sc cleared|dv cleared|developed vetting|bpss)\b", "Requires security clearance"),
    (r"\b(defence|military|weapons|munitions|armed forces)\b", "Defence sector — excluded"),
    (r"\b(nuclear|decommissioning of reactor)\b", "Nuclear sector — excluded"),
    (r"\b(gambling|betting|casino)\b", "Gambling sector — excluded"),
    (r"\b(facial recognition|biometric surveillance|covert surveillance)\b", "Surveillance — excluded"),
    (r"\b(supply of (laptops|hardware|servers|devices)|hardware reseller|equipment supply)\b", "Hardware supply — excluded"),
    (r"\b(body ?shop|staff augmentation|temporary staffing|recruitment agency)\b", "Staff augmentation — excluded"),
]

# Requirements that appear in notices and map to profile gaps.
REQUIREMENT_PATTERNS = [
    (r"\bcyber essentials plus\b", "cyber_essentials_plus"),
    (r"\bcyber essentials\b", "cyber_essentials"),
    (r"\biso ?/?iec ?27001\b", "iso_27001"),
    (r"\biso ?9001\b", "iso_9001"),
    (r"\b(dspt|data security and protection toolkit)\b", "nhs_dspt"),
    (r"\bdcb ?0129\b", "dcb0129"),
]

FRAMEWORK_PATTERNS = [
    (r"\bg-?cloud\b", "g_cloud"),
    (r"\bdigital outcomes( and specialists)?\b|\bdos ?[456]\b", "dos"),
]


def _cert_status() -> dict[str, str]:
    return {c["id"]: c.get("status", "MISSING") for c in profile()["eligibility"].get("certifications", [])}


def _cert_names() -> dict[str, str]:
    return {c["id"]: c.get("name", c["id"]) for c in profile()["eligibility"].get("certifications", [])}


def _framework_names() -> dict[str, str]:
    return {f["id"]: f.get("name", f["id"]) for f in profile()["eligibility"].get("frameworks", [])}


def _framework_status() -> dict[str, str]:
    return {f["id"]: f.get("status", "MISSING") for f in profile()["eligibility"].get("frameworks", [])}


def _value_in_gbp(t: Tender) -> float | None:
    if t.value_amount is None:
        return None
    rate = FX_TO_GBP.get((t.value_currency or "GBP").upper())
    return t.value_amount * rate if rate else None


def qualify(t: Tender) -> Tender:
    prof = profile()
    tgt = prof["targeting"]
    text = t.searchable_text
    signals: list[str] = []
    blockers: list[str] = []

    # --- CPV match ---------------------------------------------------------
    core = cpv_prefixes("core")
    adjacent = cpv_prefixes("adjacent")
    excluded = cpv_prefixes("excluded")

    for code in t.cpv_codes:
        stripped = code.rstrip("0") or code[:2]
        if any(stripped.startswith(p) or p.startswith(stripped) for p in core):
            signals.append(f"cpv:core:{code}")
        elif any(stripped.startswith(p) or p.startswith(stripped) for p in adjacent):
            signals.append(f"cpv:adjacent:{code}")
        elif any(stripped.startswith(p) for p in excluded):
            blockers.append(f"Excluded CPV {code}")

    # --- keyword match -----------------------------------------------------
    for kw in CAPABILITY_KEYWORDS:
        if kw in text:
            signals.append(f"kw:{kw}")

    # --- hard exclusions ---------------------------------------------------
    for pattern, reason in EXCLUSION_PATTERNS:
        if re.search(pattern, text):
            blockers.append(reason)

    # --- timing ------------------------------------------------------------
    days = t.days_to_deadline
    if days is not None:
        if days < 0:
            blockers.append("Deadline passed")
        elif days < int(tgt.get("min_days_to_deadline", 10)):
            blockers.append(f"Only {days} days to deadline — too tight for a quality bid")

    # --- value -------------------------------------------------------------
    gbp = _value_in_gbp(t)
    if gbp is not None:
        if gbp < float(tgt.get("min_value", 0)):
            blockers.append(f"Value ~£{gbp:,.0f} below our floor")
        elif gbp > float(tgt.get("max_value", 1e12)):
            blockers.append(f"Value ~£{gbp:,.0f} above our financial standing ceiling")

    # --- geography ---------------------------------------------------------
    if t.buyer_country:
        code = _country_code(t.buyer_country)
        if code and code not in tgt.get("countries", []):
            blockers.append(f"Buyer country {code} outside target list")

    # --- certification gates ----------------------------------------------
    certs = _cert_status()
    for pattern, cert_id in REQUIREMENT_PATTERNS:
        if re.search(pattern, text):
            status = certs.get(cert_id, "MISSING")
            if status == "MISSING":
                blockers.append(f"Requires {_cert_names().get(cert_id, cert_id)} — not held")
            elif status == "IN_PROGRESS":
                signals.append(f"gate-risk:{cert_id}:in-progress")

    # --- framework-only routes --------------------------------------------
    fws = _framework_status()
    for pattern, fw_id in FRAMEWORK_PATTERNS:
        if re.search(pattern, text) and fws.get(fw_id) != "HELD":
            blockers.append(f"Call-off under {_framework_names().get(fw_id, fw_id)} — not on that framework")

    t.gate_signals = sorted(set(signals))
    t.blockers = sorted(set(blockers))
    return t


def _country_code(value: str) -> str | None:
    v = value.strip().upper()
    if len(v) == 2:
        return v
    names = {
        "UNITED KINGDOM": "GB", "UK": "GB", "ENGLAND": "GB", "SCOTLAND": "GB",
        "WALES": "GB", "NORTHERN IRELAND": "GB", "PORTUGAL": "PT", "IRELAND": "IE",
        "NETHERLANDS": "NL", "SPAIN": "ES", "BELGIUM": "BE", "GERMANY": "DE",
        "FRANCE": "FR", "SWEDEN": "SE", "DENMARK": "DK", "FINLAND": "FI",
        "LUXEMBOURG": "LU", "ESTONIA": "EE", "LITHUANIA": "LT", "LATVIA": "LV",
        "POLAND": "PL", "ITALY": "IT", "AUSTRIA": "AT",
    }
    return names.get(v)


def passes_gate(t: Tender, min_signals: int = 1) -> bool:
    return not t.blockers and len(t.gate_signals) >= min_signals


def gate_summary(tenders: list[Tender]) -> dict[str, Any]:
    """Aggregate why things were rejected. This report is the roadmap for what
    to fix in the company profile — it tells you which missing certification is
    costing the most opportunities."""
    counts: dict[str, int] = {}
    for t in tenders:
        for b in t.blockers:
            key = re.sub(r"~£[\d,]+", "~£X", b)
            key = re.sub(r"only \d+ days", "only N days", key)
            counts[key] = counts.get(key, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))
