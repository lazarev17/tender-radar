from ..config import settings
from .base import Source
from .ted import Ted
from .uk import ContractsFinder, FindATender

REGISTRY = {
    "find_a_tender": FindATender,
    "contracts_finder": ContractsFinder,
    "ted": Ted,
}


def active_sources() -> list[Source]:
    out = []
    for key, cfg in settings().get("sources", {}).items():
        if not isinstance(cfg, dict) or not cfg.get("enabled"):
            continue
        cls = REGISTRY.get(key)
        if cls:
            out.append(cls(cfg))
    return out


__all__ = ["Source", "FindATender", "ContractsFinder", "Ted", "active_sources", "REGISTRY"]
