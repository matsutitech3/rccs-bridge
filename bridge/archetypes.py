"""Problem archetypes: the shared vocabulary between company-language needs and methods-language capabilities."""
import functools
import re

import yaml

from . import config
from .textutil import normalize


@functools.lru_cache(maxsize=1)
def load() -> dict[str, dict]:
    p = config.DATA_DIR / "archetypes.yaml"
    items = yaml.safe_load(p.read_text(encoding="utf-8-sig"))["archetypes"]
    return {a["id"]: a for a in items}


def reload() -> None:
    load.cache_clear()


@functools.lru_cache(maxsize=8192)
def _compiled(kw: str):
    """The normalised keyword and, for an ASCII keyword, its compiled word-boundary pattern (compiled once: v0.5.8, was recompiled per call)."""
    kw = normalize(kw)
    if re.fullmatch(r"[a-z0-9 \-\+\.]+", kw):
        return kw, re.compile(r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])")
    return kw, None


def _hit(kw: str, text: str) -> bool:
    kw, pat = _compiled(kw)
    if pat is not None:  # ASCII keyword: word-boundary match
        return pat.search(text) is not None
    return kw in text  # Japanese keyword: substring


def tag(text: str, min_score: float = 0.5) -> dict[str, float]:
    """Rule-based archetype tagging. score = 1 - 0.5**distinct_keyword_hits."""
    t = normalize(text)
    out = {}
    for aid, a in load().items():
        hits = sum(1 for kw in a.get("keywords", []) if _hit(kw, t))
        if hits:
            s = 1 - 0.5 ** hits
            if s >= min_score:
                out[aid] = round(s, 3)
    return out
