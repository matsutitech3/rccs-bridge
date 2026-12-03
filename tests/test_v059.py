"""v0.5.9: the Prospects page was 14-50 s on a real database (archetype tagging redone for every card, for every company); progress bars stop when done."""
import time

from bridge import archetypes, discovery, matcher
from test_v05 import _seed_company_with_need

T = "Cloud-resolving weather and climate simulation on supercomputers for disaster prediction and heavy rainfall forecasting"


def test_cap_weights_are_cached_and_unchanged():
    c = {"title": "Cloud-resolving weather simulation", "summary": "heavy rainfall forecasting on supercomputers", "title_ja": "", "summary_ja": "", "archetypes": ["x_declared"]}
    a, b = matcher._cap_weights(c), matcher._cap_weights(c)
    assert a == b and a["x_declared"] == 1.0 and a is not b          # callers get their own dict
    a["zzz"] = 9.0
    assert "zzz" not in matcher._cap_weights(c)
    assert matcher._cap_weights_cached.cache_info().hits >= 1


def test_archetype_keyword_patterns_are_compiled_once():
    archetypes.tag("weather simulation of heavy rainfall"); before = archetypes._compiled.cache_info().misses
    archetypes.tag("weather simulation of heavy rainfall")
    assert archetypes._compiled.cache_info().misses == before
    assert archetypes._hit("heavy rainfall", "forecast of heavy rainfall today") and not archetypes._hit("rain", "training")


def test_prospects_with_many_companies_is_fast():
    for i in range(120):
        _seed_company_with_need(f"JP-95{i:03d}", f"95{i:04d}", f"速度株式会社{i}", T + f" variant {i} molecular dynamics drug discovery")
    t = time.time()
    out = discovery.prospects(limit=60, include_hypothesis_only=True)
    assert len(out) == 60 and time.time() - t < 5          # was ~0.3 s per company before the cache


def test_progress_bar_stops_animating_when_the_run_ends():
    from pathlib import Path
    g = (Path(__file__).resolve().parent.parent / "bridge" / "static" / "views-g.js").read_text()
    assert "classList.toggle('indet',indet)" in g and "indet=a.state==='running'" in g      # the sliding animation is tied to the running state
    assert "x.state==='failed'?25:4" in g                                                 # finished items leave the floating panel after seconds
