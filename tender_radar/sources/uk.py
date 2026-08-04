"""UK sources.

Find a Tender (FTS) is the one that matters. Since the Procurement Act 2023
switch-on (24 Feb 2025) FTS is the central digital platform and carries both
above- and below-threshold notices for England, Wales and NI. NHS opportunities
that are *run* on Atamis are *advertised* here — the Atamis link arrives in the
notice as the submission URL.

Contracts Finder is kept on for history and for below-threshold notices that
never migrated. Overlap with FTS is expected and handled by OCID dedupe.

Neither OCDS read endpoint requires an API key. (The CDP-Api-Key documented on
find-tender.service.gov.uk is for eSenders *publishing* notices, not reading.)
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Iterable

import httpx

from ..models import Tender
from .base import Source, parse_ocds_release

log = logging.getLogger(__name__)


class _OcdsPortal(Source):
    url_template = ""
    date_from_param = "updatedFrom"
    date_to_param = "updatedTo"

    def _params(self, start: datetime, end: datetime) -> dict[str, Any]:
        return {
            self.date_from_param: start.strftime("%Y-%m-%dT%H:%M:%S"),
            self.date_to_param: end.strftime("%Y-%m-%dT%H:%M:%S"),
            "stages": ",".join(self.cfg.get("stages", ["tender"])),
            "limit": int(self.cfg.get("page_limit", 100)),
        }

    def fetch(self, since: datetime | None = None) -> Iterable[Tender]:
        start, end = self._window(since)
        url = self.cfg["base_url"]
        params: dict[str, Any] | None = self._params(start, end)
        seen_pages = 0

        with self._client() as client:
            while url and seen_pages < 50:
                try:
                    resp = client.get(url, params=params)
                    if resp.status_code == 429:
                        log.warning("%s rate limited; stopping this run", self.name)
                        return
                    resp.raise_for_status()
                    payload = resp.json()
                except (httpx.HTTPError, ValueError) as exc:
                    log.error("%s fetch failed: %s", self.name, exc)
                    return

                releases = payload.get("releases") or []
                for release in releases:
                    tender = parse_ocds_release(release, self.name, self.url_template)
                    if tender:
                        yield tender

                # OCDS pagination: follow links.next, which already carries params
                url = (payload.get("links") or {}).get("next")
                params = None
                seen_pages += 1
                if not releases:
                    break


class FindATender(_OcdsPortal):
    name = "FTS"
    url_template = "https://www.find-tender.service.gov.uk/Notice/{id}"


class ContractsFinder(_OcdsPortal):
    name = "CONTRACTS_FINDER"
    url_template = "https://www.contractsfinder.service.gov.uk/Notice/{id}"
    date_from_param = "publishedFrom"
    date_to_param = "publishedTo"
