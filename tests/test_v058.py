"""v0.5.8: live progress for background work, the AI match as a tracked job, honest model names, robust AI answers. No network."""
import json
import time

import pytest

from bridge import activity, aiproviders, config, db, jobs, llm, matcher, matchmaker
from test_v05 import _seed_company_with_need

TEXT = "Cloud-resolving weather and climate simulation on supercomputers for disaster prediction and heavy rainfall forecasting"


def _pair(cid, code, name):
    _seed_company_with_need(cid, code, name, TEXT)
    matchmaker.light([cid])
    return matchmaker.pairs(company=cid)[0]["team_id"]


def test_activity_track_report_and_listing():
    with activity.track("t:one", "Demo job", total=4):
        activity.report("First step", done=1, total=4, expected_s=2)
        a = activity.get("t:one")
        assert a["state"] == "running" and a["step"] == "First step" and a["done"] == 1 and a["pct"] == 25.0 and a["pct_to"] == 50.0 and a["expected_s"] == 2
        activity.finish({"ok": 1})
    a = activity.get("t:one")
    assert a["state"] == "done" and a["pct"] == 100 and a["done"] == a["total"] == 4 and a["result"] == {"ok": 1}
    assert any(x["id"] == "t:one" for x in activity.listing(60))
    activity.report("outside a job is a silent no-op")


def test_activity_failure_is_recorded_and_slot_scales_percentages():
    with pytest.raises(RuntimeError):
        with activity.track("t:bad", "Bad job"):
            raise RuntimeError("boom")
    assert activity.get("t:bad")["state"] == "failed" and "boom" in activity.get("t:bad")["error"]
    with activity.track("t:slot", "Slots"):
        with activity.slot(40, 60, "Pair 3/5"):
            activity.report("Scoring", pct=50, pct_to=100)
        a = activity.get("t:slot")
        assert a["pct"] == 50.0 and a["pct_to"] == 60.0 and a["step"].startswith("Pair 3/5 · Scoring")


def test_reset_stale_only_clears_its_own_role():
    activity.begin("t:w", "worker thing"); activity.begin("t:a", "api thing")
    with db.db() as con:
        con.execute("UPDATE activity SET pid='worker' WHERE id='t:w'"); con.execute("UPDATE activity SET pid='api' WHERE id='t:a'")
    assert activity.reset_stale("worker") >= 1
    assert activity.get("t:w")["state"] == "failed" and activity.get("t:a")["state"] == "running"
    activity.end("t:a")


def test_step_durations_are_learnt():
    activity.learn("t:key", 10); activity.learn("t:key", 20)
    assert 10 < activity.expected("t:key", 99) < 20 and activity.expected("t:none", 7) == 7


def test_jobs_start_is_tracked_and_reports_result():
    def work():
        activity.report("Doing it", pct=10, pct_to=90, expected_s=1)
        return {"n": 3}
    j = jobs.start("t:job", work, label="Tracked work")
    for _ in range(50):
        if activity.get("t:job") and activity.get("t:job")["state"] != "running":
            break
        time.sleep(0.05)
    a = activity.get("t:job")
    assert a["label"] == "Tracked work" and a["state"] == "done" and a["result"] == {"n": 3}


def test_run_match_with_llm_reports_each_step_and_records_models(monkeypatch):
    seen = []
    monkeypatch.setattr(config, "LLM_PROVIDER", "openai"); monkeypatch.setattr(config, "LLM_BASE_URL", "http://127.0.0.1:9/v1"); monkeypatch.setattr(config, "LLM_MODEL", "fake")

    def fake(system, user, model=None, max_tokens=None, task=None):
        seen.append((task, activity.get("t:match")["step"]))
        return {"topic": "T", "plan": {"phases": []}, "S": 70, "I": 60, "F": 50, "St": 40, "justification": "j"}
    monkeypatch.setattr(llm, "chat_json", fake)
    with activity.track("t:match", "match"):
        r = matcher.run_match(need_text=TEXT, k=3, use_llm=True)
    assert r["mode"] == "llm" and r["llm_used"]["plan"].endswith("fake")
    assert [t for t, _ in seen] == ["match_plan", "match_judge"]
    assert "R&D topic" in seen[0][1] and "scoring" in seen[1][1]


@pytest.mark.parametrize("bad", [{"topic": "x"}, {"S": "high"}, {"S": 1}])
def test_wrong_json_shape_degrades_to_heuristic_instead_of_failing(monkeypatch, bad):
    monkeypatch.setattr(config, "LLM_PROVIDER", "openai"); monkeypatch.setattr(config, "LLM_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setattr(llm, "chat_json", lambda *a, **k: bad)
    r = matcher.run_match(need_text=TEXT, k=3, use_llm=True)
    assert r["match_id"] and r["scores"] and r["warnings"]


def test_describe_names_the_routed_provider_not_the_env_model(monkeypatch):
    monkeypatch.setattr(config, "LLM_PROVIDER", "openai"); monkeypatch.setattr(config, "LLM_BASE_URL", "http://host.docker.internal:8082/v1"); monkeypatch.setattr(config, "LLM_MODEL", "local")
    assert llm.describe("match_plan")["source"] == ".env" and "local model" in llm.describe("match_plan")["name"] and llm.describe()["external"] is False
    p = aiproviders.upsert({"label": "Anthropic Claude", "kind": "anthropic", "base_url": "https://api.anthropic.com", "model": "claude-sonnet-5-5", "api_key": "sk-test"})
    try:
        aiproviders.set_route("match_plan", p["id"])
        d = llm.describe("match_plan")
        assert d["source"] == "routed" and d["external"] is True and d["name"] == "Anthropic Claude · claude-sonnet-5-5"
        assert llm.describe("match_judge")["source"] == ".env"
    finally:
        aiproviders.set_route("match_plan", None); aiproviders.delete(p["id"])


def test_api_pair_ai_is_async_and_progress_is_pollable(monkeypatch):
    from fastapi.testclient import TestClient

    from bridge import api
    tid = _pair("JP-8301", "83010", "進捗株式会社")
    with TestClient(api.app) as c:
        r = c.post("/api/matchmaking/pair/ai", json={"company_id": "JP-8301", "team_id": tid, "use_llm": False})
        assert r.status_code == 200 and r.json()["id"] == f"pair:JP-8301/{tid}" and "model" in r.json()
        a = None
        for _ in range(400):
            a = c.get("/api/activity/" + r.json()["id"]).json()
            if a["state"] != "running":
                break
            time.sleep(0.05)
        assert a["state"] == "done" and a["result"]["match_id"] and a["result"]["mode"] == "heuristic" and a["now"]
        assert any(x["id"] == r.json()["id"] for x in c.get("/api/activity").json()["items"])
        assert c.get("/api/activity/nope").status_code == 404
        assert c.post("/api/matchmaking/pair/ai", json={"company_id": "JP-8301", "team_id": "nope"}).status_code == 404


def test_api_for_deep_job_reports_pairs_and_health_names_models():
    from fastapi.testclient import TestClient

    from bridge import api
    _pair("JP-8302", "83020", "複数株式会社")
    with TestClient(api.app) as c:
        j = c.post("/api/matchmaking/for", json={"company_id": "JP-8302", "stage": "deep", "limit": 2}).json()
        assert j["id"] == "matchfor:JP-8302"
        for _ in range(400):
            a = c.get("/api/activity/matchfor:JP-8302").json()
            if a["state"] != "running":
                break
            time.sleep(0.05)
        assert a["state"] == "done" and a["result"]["deep"]["deep_done"] >= 1 and a["total"] >= 1
        h = c.get("/api/health").json()["llm"]
        assert set(h["tasks"]) >= {"match_plan", "match_judge"} and "name" in h["match"] and "env" in h


def test_scheduler_job_is_tracked_under_job_name(monkeypatch):
    from bridge import scheduler
    monkeypatch.setitem(scheduler.JOBS, "t_demo", ("Demo scheduled job", 1.0, lambda: (activity.report("Working", pct=5, pct_to=50, expected_s=1) or {"x": 1}), True))
    r = scheduler.run_job("t_demo")
    assert r["status"] == "ok" and activity.get("job:t_demo")["state"] == "done" and activity.get("job:t_demo")["label"] == "Demo scheduled job"


def test_matchmaker_deep_cycle_reports_pair_progress(monkeypatch):
    with db.db() as con:
        con.execute("DELETE FROM pair_scores"); con.execute("DELETE FROM match_runs")
    _pair("JP-8303", "83030", "周期株式会社")
    monkeypatch.setattr(config, "MATCH_PROMISING", 0.0); monkeypatch.setattr(config, "MATCH_DEEP_PER_HOUR", 5)
    with activity.track("t:deep", "deep cycle"):
        out = matchmaker.deep(limit=2, use_llm=False)
        a = activity.get("t:deep")
    assert out["deep_done"] >= 1 and a["total"] == out["deep_done"] + out["errors"] and a["step"].startswith("Pair ")


def test_ui_ships_progress_panel_and_no_stale_label():
    from pathlib import Path
    st = Path(__file__).resolve().parent.parent / "bridge" / "static"
    g, idx, core, f, css = [(st / n).read_text() for n in ("views-g.js", "index.html", "core.js", "views-f.js", "app.css")]
    assert "views-g.js" in idx and "watchActivity" in g and "/api/activity" in g and "#activity" in css and ".pbar" in css
    assert "llmChip" in core and "health.llm.available?('LLM: '" not in core and "AbortController" in core
    assert "watchActivity" in f and "up to a minute" not in f


# ---- v0.5.10: a company without real signals, and one poller for all bars -------------------------------------------------------------------------
def test_ai_match_on_company_without_data_fetches_scores_and_says_what_is_missing(monkeypatch):
    from bridge import discovery
    from bridge.collectors import companyintel
    from test_v05 import make_company
    make_company("JP-8401", "84010", "東亜道路工業テスト")
    with db.db() as con:
        con.execute("UPDATE companies SET industry33='化学' WHERE id='JP-8401'")
        con.execute("DELETE FROM needs WHERE company_id='JP-8401'"); con.execute("DELETE FROM pair_scores WHERE company_id='JP-8401'")
    monkeypatch.setattr(companyintel, "enrich", lambda c, srcs=None, **k: {"wikipedia": {"status": "ok"}})
    monkeypatch.setattr(config, "OPENALEX_API_KEY", ""); monkeypatch.setattr(config, "SEARCH_PROVIDER", "none")
    monkeypatch.setattr(config, "MATCH_PROMISING", 0.0)
    with activity.track("t:nodata", "AI match best pairs"):
        out = matchmaker.run_for("JP-8401", stage="deep", limit=2)
        a = activity.get("t:nodata")
    assert out["fetch"]["real_signals"] == 0 and out["fetch"]["hypotheses"] >= 1 and any("OpenAlex" in n for n in out["fetch"]["notes"])
    assert out["deep"]["pairs"] >= 1 and out["deep"]["deep_done"] >= 1
    assert out["notes"] and "hypothesis" in out["notes"][0]
    p = matchmaker.pairs(company="JP-8401")[0]
    assert p["deep"]["hypothesis_only"] is True and a["pct"] >= 40
    assert len(matchmaker.pairs(company="JP-8401")) >= 1
    assert discovery.fetch_company("JP-8401")["company"]


def test_company_with_no_signal_at_all_explains_instead_of_finishing_silently(monkeypatch):
    from bridge.collectors import companyintel
    from test_v05 import make_company
    make_company("JP-8402", "84020", "無信号株式会社")
    with db.db() as con:
        con.execute("UPDATE companies SET industry33='存在しない業種' WHERE id='JP-8402'")
        con.execute("DELETE FROM needs WHERE company_id='JP-8402'"); con.execute("DELETE FROM pair_scores WHERE company_id='JP-8402'")
    monkeypatch.setattr(companyintel, "enrich", lambda c, srcs=None, **k: {})
    out = matchmaker.run_for("JP-8402", stage="deep", limit=2)
    assert out["deep"]["pairs"] == 0 and any("No pair could be built" in n for n in out["notes"])


def test_ui_has_a_single_shared_poller():
    from pathlib import Path
    st = Path(__file__).resolve().parent.parent / "bridge" / "static"
    g = (st / "views-g.js").read_text()
    assert "ACT.busy" in g and "ACT.watchers" in g and "setTimeout(poll," not in g       # one chain, no per-bar polling loops
    assert g.count("api('/api/activity?recent=120')") == 1 and "ACT.again" in g
