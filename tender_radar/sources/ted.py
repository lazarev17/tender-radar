"""TED (Tenders Electronic Daily) — the EU-wide source.

POST https://api.ted.europa.eu/v3/notices/search, no authentication for reads.
The `query` field uses TED expert-search syntax, which is strict: build the
query narrow and test it on https://ted.europa.eu/en/expert-search first if a
run returns nothing.

Caveat worth knowing: TED only carries ABOVE-threshold notices. Below-threshold
EU work (including most Portuguese SME-sized software contracts) never reaches
TED and needs the national portals — acinGov, VortalGOV, Saphety, Anogov for PT.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Iterable

import httpx

from ..config import profile
from ..models import Tender
from .base import Source, _dt

log = logging.getLogger(__name__)

FIELDS = [
    "publication-number",
    "notice-title",
    "description-lot",
    "buyer-name",
    "buyer-country",
    "classification-cpv",
    "publication-date",
    "deadline-receipt-tender",
    "total-value",
    "total-value-cur",
    "procedure-type",
    "contract-nature",
    "links",
]


class Ted(Source):
    name = "TED"

    def _query(self, start: datetime, end: datetime) -> str:
        prof = profile()
        cpvs = [c["code"] for c in prof["cpv"]["core"]]
        countries = prof["targeting"]["countries"]

        cpv_clause = " OR ".join(f"classification-cpv={c}" for c in cpvs)
        country_clause = " OR ".join(countries)

        return (
            f"({cpv_clause})"
            f" AND buyer-country IN ({country_clause})"
            f" AND PD>={start.strftime('%Y%m%d')}"
            f" AND PD<={end.strftime('%Y%m%d')}"
            " SORT BY publication-date DESC"
        )

    def fetch(self, since: datetime | None = None) -> Iterable[Tender]:
        start, end = self._window(since)
        body = {
            "query": self.cfg.get("query") or self._query(start, end),
            "fields": FIELDS,
            "limit": int(self.cfg.get("page_limit", 100)),
            "scope": self.cfg.get("scope", "ACTIVE"),
            "paginationMode": "ITERATION",
            "checkQuerySyntax": False,
        }

        token: str | None = None
        pages = 0
        with self._client() as client:
            while pages < 50:
                payload = dict(body)
                if token:
                    payload["iterationNextToken"] = token
                try:
                    resp = client.post(
                        self.cfg["base_url"],
                        json=payload,
                        headers={"Content-Type": "application/json"},
                    )
                    resp.raise_for_status()
                    data = resp.json()
                except (httpx.HTTPError, ValueError) as exc:
                    log.error("TED fetch failed: %s — check expert-query syntax", exc)
                    return

                notices = data.get("notices") or data.get("results") or []
                for n in notices:
                    tender = self._parse(n)
                    if tender:
                        yield tender

                token = data.get("iterationNextToken")
                pages += 1
                if not token or not notices:
                    break

    # -- TED returns multilingual dicts for most text fields ----------------
    @staticmethod
    def _text(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            return " ".join(Ted._text(v) for v in value if v)
        if isinstance(value, dict):
            for lang in ("eng", "en", "por", "pt"):
                if lang in value:
                    return Ted._text(value[lang])
            return Ted._text(next(iter(value.values()), ""))
        return str(value)

    def _parse(self, n: dict[str, Any]) -> Tender | None:
        pub_no = self._text(n.get("publication-number"))
        if not pub_no:
            return None

        cpvs = n.get("classification-cpv") or []
        if isinstance(cpvs, str):
            cpvs = [cpvs]

        value = n.get("total-value")
        if isinstance(value, list):
            value = value[0] if value else None
        try:
            value = float(value) if value is not None else None
        except (TypeError, ValueError):
            value = None

        return Tender(
            source=self.name,
            source_id=pub_no,
            ocid=f"ted-{pub_no}",
            url=f"https://ted.europa.eu/en/notice/-/detail/{pub_no}",
            title=self._text(n.get("notice-title")),
            description=self._text(n.get("description-lot")),
            buyer_name=self._text(n.get("buyer-name")),
            buyer_country=self._text(n.get("buyer-country")),
            cpv_codes=[str(c) for c in cpvs],
            value_amount=value,
            value_currency=self._text(n.get("total-value-cur")) or None,
            published=_dt(self._text(n.get("publication-date"))),
            deadline=_dt(self._text(n.get("deadline-receipt-tender"))),
            procedure_type=self._text(n.get("procedure-type")),
            stage="tender",
            raw=n,
        )
