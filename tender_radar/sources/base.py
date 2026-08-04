"""Source adapters + the OCDS release parser shared by both UK portals."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

import httpx

from ..models import Tender

log = logging.getLogger(__name__)

USER_AGENT = "tender-radar/0.1 (+codex-soft.com)"
TIMEOUT = httpx.Timeout(30.0, connect=10.0)


class Source(ABC):
    name: str = "BASE"

    def __init__(self, cfg: dict[str, Any]):
        self.cfg = cfg

    @abstractmethod
    def fetch(self, since: datetime | None = None) -> Iterable[Tender]:
        ...

    def _window(self, since: datetime | None) -> tuple[datetime, datetime]:
        now = datetime.now(timezone.utc)
        if since is None:
            since = now - timedelta(days=int(self.cfg.get("lookback_days", 7)))
        return since, now

    @staticmethod
    def _client() -> httpx.Client:
        return httpx.Client(
            timeout=TIMEOUT,
            headers={"Accept": "application/json", "User-Agent": USER_AGENT},
            follow_redirects=True,
        )


# ---------------------------------------------------------------------------
# OCDS
# ---------------------------------------------------------------------------

def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def parse_ocds_release(release: dict[str, Any], source: str, url_template: str) -> Tender | None:
    """Map one OCDS 1.1 release to a Tender. Used by FTS and Contracts Finder,
    which publish the same standard with different extensions."""
    tender_block = release.get("tender") or {}
    if not tender_block:
        return None

    parties = {p.get("id"): p for p in release.get("parties", []) or []}
    buyer = release.get("buyer") or {}
    buyer_party = parties.get(buyer.get("id"), {})
    address = (buyer_party.get("address") or {})

    # CPV: main classification plus additional
    cpvs: list[str] = []
    main = tender_block.get("classification") or {}
    if main.get("scheme", "").upper() == "CPV" and main.get("id"):
        cpvs.append(str(main["id"]))
    for extra in tender_block.get("additionalClassifications") or []:
        if extra.get("scheme", "").upper() == "CPV" and extra.get("id"):
            cpvs.append(str(extra["id"]))

    value = tender_block.get("value") or {}
    period = tender_block.get("contractPeriod") or {}
    tender_period = tender_block.get("tenderPeriod") or {}

    docs = [
        {
            "title": d.get("title"),
            "url": d.get("url"),
            "type": d.get("documentType"),
        }
        for d in (tender_block.get("documents") or [])
        if d.get("url")
    ]

    submission_url = None
    for d in tender_block.get("documents") or []:
        if d.get("documentType") in {"submissionDocuments", "procurementPlan", "biddingDocuments"}:
            submission_url = d.get("url")
            break
    submission_url = submission_url or (tender_block.get("submissionMethodDetails") or None)

    notice_id = str(release.get("id") or tender_block.get("id") or "")
    start = _dt((period.get("startDate")))
    end = _dt((period.get("endDate")))

    return Tender(
        source=source,
        source_id=notice_id,
        ocid=release.get("ocid"),
        url=url_template.format(id=notice_id, ocid=release.get("ocid") or ""),
        title=tender_block.get("title") or "",
        description=tender_block.get("description") or release.get("description") or "",
        buyer_name=buyer.get("name") or buyer_party.get("name"),
        buyer_country=address.get("countryName") or address.get("country"),
        cpv_codes=cpvs,
        value_amount=value.get("amount"),
        value_currency=value.get("currency"),
        contract_start=start.date() if start else None,
        contract_end=end.date() if end else None,
        published=_dt(release.get("date")),
        deadline=_dt(tender_period.get("endDate")),
        procedure_type=tender_block.get("procurementMethodDetails") or tender_block.get("procurementMethod"),
        stage=(release.get("tag") or ["tender"])[0],
        submission_url=submission_url,
        documents=docs,
        raw=release,
    )
