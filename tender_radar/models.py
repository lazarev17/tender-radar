"""Normalised data model. Every source adapter must emit `Tender`."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, asdict
from datetime import datetime, date
from typing import Any


@dataclass
class Tender:
    # --- identity -----------------------------------------------------------
    source: str                       # "FTS" | "CONTRACTS_FINDER" | "TED"
    source_id: str                    # notice id within that source
    ocid: str | None = None           # OCDS procurement id, stable across notices
    url: str | None = None

    # --- content ------------------------------------------------------------
    title: str = ""
    description: str = ""
    buyer_name: str | None = None
    buyer_country: str | None = None   # ISO-3166 alpha-2
    cpv_codes: list[str] = field(default_factory=list)

    # --- commercials --------------------------------------------------------
    value_amount: float | None = None
    value_currency: str | None = None
    contract_start: date | None = None
    contract_end: date | None = None

    # --- process ------------------------------------------------------------
    published: datetime | None = None
    deadline: datetime | None = None
    procedure_type: str | None = None
    stage: str | None = None           # planning | tender | award
    submission_url: str | None = None  # this is where Atamis / Mercell / Jaggaer links land
    documents: list[dict[str, Any]] = field(default_factory=list)

    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    # --- derived (filled by the pipeline) -----------------------------------
    gate_signals: list[str] = field(default_factory=list)
    score: int | None = None
    score_reason: str | None = None
    blockers: list[str] = field(default_factory=list)
    matched_evidence: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        """Stable dedupe key. OCID first — the same procurement is re-noticed
        many times and across both UK portals."""
        basis = self.ocid or f"{self.source}:{self.source_id}"
        return hashlib.sha1(basis.encode()).hexdigest()[:16]

    @property
    def days_to_deadline(self) -> int | None:
        if not self.deadline:
            return None
        ref = self.deadline
        now = datetime.now(ref.tzinfo) if ref.tzinfo else datetime.now()
        return (ref - now).days

    @property
    def searchable_text(self) -> str:
        return " ".join(filter(None, [self.title, self.description, self.buyer_name or ""])).lower()

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("raw", None)
        for k in ("published", "deadline", "contract_start", "contract_end"):
            if d.get(k) is not None:
                d[k] = d[k].isoformat()
        d["key"] = self.key
        d["days_to_deadline"] = self.days_to_deadline
        return d
