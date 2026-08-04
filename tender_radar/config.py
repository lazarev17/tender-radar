"""Load and lightly validate the two YAML config files."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = Path(os.getenv("TENDER_RADAR_CONFIG", ROOT / "config"))


def _load(name: str) -> dict[str, Any]:
    path = CONFIG_DIR / name
    if not path.exists():
        raise FileNotFoundError(f"Missing config file: {path}")
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


@lru_cache(maxsize=1)
def settings() -> dict[str, Any]:
    return _load("settings.yaml")


@lru_cache(maxsize=1)
def profile() -> dict[str, Any]:
    p = _load("company_profile.yaml")
    for required in ("identity", "eligibility", "capabilities", "cpv", "targeting", "evidence"):
        if required not in p:
            raise ValueError(f"company_profile.yaml is missing required block: {required}")
    return p


def blocking_gaps() -> list[dict[str, Any]]:
    """Certifications flagged MISSING *and* blocking. These are the reason most
    UK public sector bids die, so the pipeline reports them explicitly."""
    certs = profile()["eligibility"].get("certifications", [])
    return [c for c in certs if c.get("status") == "MISSING" and c.get("blocking")]


def cpv_prefixes(kind: str = "core") -> list[str]:
    """CPV is hierarchical: '72230000' lives under '72'. We match on the
    significant (non-zero-padded) prefix so a notice tagged 72212000 matches
    our 72000000 interest."""
    codes = [c["code"] for c in profile()["cpv"].get(kind, [])]
    return [c.rstrip("0") or c[:2] for c in codes]


def evidence_by_id() -> dict[str, dict[str, Any]]:
    return {e["id"]: e for e in profile().get("evidence", [])}
