"""v0.5: whole-centre org, page-derived draft cards, rate limits, full-text search, scheduler, matchmaking."""
import json
import time

import httpx
import pytest

from bridge import config, db, matchmaker, netpolicy, org, scheduler, search, store, teamintel
from bridge.collectors import teampages

from test_companyintel import make_company


# ------------------------------------------------------------------------------------------------------------------------------ org
def test_org_seed_counts_and_curated_rows_untouched():
    d = org.load()
    assert len(d["entries"]) == 43 and len(d["divisions"]) == 7
    with db.db() as con:
        n = con.execute("SELECT COUNT(*) FROM teams").fetchone()[0]
        sano = db.rows(con, "SELECT * FROM teams WHERE id='sano-prt'")[0]
        al = con.execute("SELECT team_id FROM team_sources WHERE kind='alias' AND ref LIKE 'Kentaro Sano%'").fetchall()
    assert n >= 43
    assert sano["name_en"] and sano["division_id"] == "sci-computing" or sano["division_id"]  # organisation fields filled
    assert len(al) == 1, "a leader who leads several entries gets the literature alias on the first entry only"
    tree = org.tree()
    assert sum(len(x["teams"]) for x in tree) >= 43


# ------------------------------------------------------------------------------------------------------------------------ page cards
PAGE = """<html><body><h1>Test Unit</h1><p>Keywords: Quantum chemistry, Tensor networks, GPU acceleration</p>
<h2>Research Summary</h2><p>We develop scalable tensor network algorithms for quantum many-body simulation on supercomputers and accelerators, and apply them to molecules and materials.
The group also studies mixed precision linear algebra and performance portability of numerical kernels across CPUs and GPUs for large scale simulations. """ + "x " * 200 + "</p></body></html>"


def test_extract_profile_and_draft_card_rules():
    pr = teampages.extract_profile(teampages.page_text(PAGE))
    assert "Quantum chemistry" in pr["keywords"] and pr["summary"]
    with db.db() as con:
        con.execute("DELETE FROM capabilities WHERE team_id='yokota-asfmrt'")
    assert teampages.draft_card("yokota-asfmrt", "https://example.org/x", PAGE) == "created"
    with db.db() as con:
        c = db.rows(con, "SELECT * FROM capabilities WHERE team_id='yokota-asfmrt'")[0]
    assert c["status"] == "draft" and c["origin"] == "page_auto" and c["trl"] == 3 and c["needs_pi_input"]
    assert teampages.draft_card("yokota-asfmrt", "https://example.org/x", PAGE) is None  # same page hash: nothing to do
    with db.db() as con:  # PI approves: never touched again
        con.execute("UPDATE capabilities SET status='approved' WHERE team_id='yokota-asfmrt'")
    assert teampages.draft_card("yokota-asfmrt", "https://example.org/x", PAGE.replace("Quantum", "Classical")) is None
    with db.db() as con:
        assert con.execute("SELECT status FROM capabilities WHERE team_id='yokota-asfmrt'").fetchone()[0] == "approved"
    # curated team: no page card at all
    assert teampages.draft_card("tomita-ccs", "https://example.org/y", PAGE) is None
    with db.db() as con:
        assert con.execute("SELECT COUNT(*) FROM capabilities WHERE team_id='tomita-ccs' AND origin='page_auto'").fetchone()[0] == 0


# -------------------------------------------------------------------------------------------------------------------- rate limits
@pytest.fixture
def policy_on(monkeypatch):
    monkeypatch.setattr(config, "NET_POLICY", True)
    with db.db() as con:
        con.execute("DELETE FROM host_limits")
    yield
    with db.db() as con:
        con.execute("DELETE FROM host_limits")


def test_netpolicy_spacing_cap_and_persistence(policy_on, monkeypatch):
    monkeypatch.setitem(netpolicy.DEFAULTS, "t.example", (0.2, 3))
    t0 = time.time()
    netpolicy.acquire("t.example"); netpolicy.acquire("t.example")
    assert time.time() - t0 >= 0.18, "second request waits for the spacing"
    netpolicy.acquire("t.example")
    with pytest.raises(netpolicy.RateLimited):  # 4th of 3 per day, even from a "new process": the counter is in SQLite
        netpolicy.acquire("t.example")
    st = {x["host"]: x for x in netpolicy.status()}["t.example"]
    assert st["today"] == 3 and st["daily_cap"] == 3


def test_netpolicy_429_backoff_and_is_wait(policy_on, monkeypatch):
    monkeypatch.setitem(netpolicy.DEFAULTS, "b.example", (0.0, 100))
    transport = httpx.MockTransport(lambda r: httpx.Response(429, headers={"Retry-After": "600"}))
    with netpolicy.Client(transport=transport) as c:
        assert c.get("https://b.example/x").status_code == 429
        with pytest.raises(netpolicy.RateLimited) as e:  # now backing off: the next call is refused without touching the network
            c.get("https://b.example/y")
    assert netpolicy.is_wait(type(e.value).__name__ + str(e.value)) and "backing off" in str(e.value)
    st = {x["host"]: x for x in netpolicy.status()}["b.example"]
    assert st["backoff_until"] and st["backoff_until"] - time.time() > 500


def test_netpolicy_off_does_not_limit(monkeypatch):
    monkeypatch.setattr(config, "NET_POLICY", False)
    for _ in range(5):
        assert netpolicy.acquire("x.example") == 0.0


def test_rate_limited_team_retried_soon_and_run_stops(monkeypatch):
    from bridge.collectors import arxiv
    with db.db() as con:
        con.execute("DELETE FROM team_checks")
    seen = []

    def limited(tid):
        seen.append(tid)
        return {"new": 0, "errors": [f"{tid}: RateLimited: export.arxiv.org: daily limit of 400 requests reached"]}
    monkeypatch.setattr(arxiv, "ingest_team", limited)
    out = teamintel.run(sources=["arxiv"], limit=5)
    assert len(seen) == 1, "after the first rate-limit the source loop stops instead of hitting the host again"
    assert any("waiting" in n for n in out["arxiv"]["notes"])
    with db.db() as con:
        k = con.execute("SELECT status,last_checked FROM team_checks WHERE source='arxiv'").fetchone()
    assert k["status"] == "waiting"
    assert time.time() - k["last_checked"] > (teamintel.recheck_days("arxiv") - 1) * 86400, "stamped so it is due again within hours, not after the full re-check period"


# ------------------------------------------------------------------------------------------------------------------------ search
def test_search_english_japanese_prefix_and_timestamps():
    search.ensure_fresh(force=True)
    r = search.search("climate")
    assert any(g["kind"] == "team" for g in r["groups"]) and r["total"] >= 1
    hit = next(g for g in r["groups"] if g["kind"] == "team")["items"][0]
    assert hit["updated"] is None or isinstance(hit["updated"], (int, float))
    assert any(any(x[1] for x in it["snippet"]) for g in r["groups"] for it in g["items"]), "snippets carry highlighted parts"
    assert search.search("気候")["total"] >= 1                       # Japanese bigrams
    assert search.search("climat")["total"] >= 1                     # prefix
    rel = search.search("climate zzzzqqq")
    assert rel["relaxed"] and rel["total"] >= 1                      # AND fails, OR fallback
    assert search.search("zzzzqqq")["total"] == 0
    assert search.search("climate", kinds=["company"])["total"] == 0


def test_search_reindexes_changed_kind_and_finds_companies():
    make_company("JP-7777", "77770", "検索試験株式会社")
    search.ensure_fresh()
    assert search.search("検索試験")["total"] >= 1
    with db.db() as con:
        con.execute("UPDATE companies SET name_ja='再索引工業株式会社', updated_at=? WHERE id='JP-7777'", (time.time() + 5,))
    search.ensure_fresh()
    assert search.search("再索引")["total"] >= 1 and search.search("検索試験")["total"] == 0


# ---------------------------------------------------------------------------------------------------------------------- scheduler
def test_scheduler_due_run_configure_and_waiting(monkeypatch):
    with db.db() as con:
        con.execute("DELETE FROM schedule")
    assert set(scheduler.due_jobs()) == set(scheduler.JOBS)
    calls = []
    monkeypatch.setitem(scheduler.JOBS, "reindex", ("Search index", 1.0, lambda: calls.append(1) or {"ok": 1}, True))
    r = scheduler.run_job("reindex")
    assert r["status"] == "ok" and calls and "reindex" not in scheduler.due_jobs()
    st = {j["job"]: j for j in scheduler.status()}["reindex"]
    assert st["last_start"] and st["last_status"] == "ok" and st["next_due"] > time.time()
    assert "reindex" in scheduler.due_jobs(time.time() + 3601)            # due again after its interval
    scheduler.configure("reindex", interval_hours=4)
    assert "reindex" not in scheduler.due_jobs(time.time() + 3601)
    with pytest.raises(ValueError):
        scheduler.configure("reindex", interval_hours=0.01)
    scheduler.configure("reindex", enabled=False)
    assert "reindex" not in scheduler.due_jobs(time.time() + 99999)

    def limited():
        raise netpolicy.RateLimited("host: daily limit")
    monkeypatch.setitem(scheduler.JOBS, "edinet", ("EDINET", 24.0, limited, True))
    assert scheduler.run_job("edinet")["status"] == "waiting"
    def boom():
        raise RuntimeError("x")
    monkeypatch.setitem(scheduler.JOBS, "edinet", ("EDINET", 24.0, boom, True))
    assert scheduler.run_job("edinet")["status"] == "error"
    with db.db() as con:
        con.execute("DELETE FROM schedule")


def test_reset_stale_marks_interrupted_and_makes_due():
    with db.db() as con:
        con.execute("DELETE FROM schedule")
        con.execute("INSERT INTO schedule(job,last_start,last_status) VALUES('teams',?, 'running')", (time.time() - 60,))
    assert "teams" not in scheduler.due_jobs()
    assert scheduler.reset_stale() == 1
    assert "teams" in scheduler.due_jobs()
    st = {j["job"]: j for j in scheduler.status()}["teams"]
    assert st["last_status"] == "interrupted"
    with db.db() as con:
        con.execute("DELETE FROM schedule")


def test_run_job_records_non_exception_failures(monkeypatch):
    def bad():
        raise GeneratorExit("boom")
    monkeypatch.setitem(scheduler.JOBS, "reindex", ("Search index", 1.0, bad, True))
    assert scheduler.run_job("reindex")["status"] == "error"
    with db.db() as con:
        assert con.execute("SELECT last_status FROM schedule WHERE job='reindex'").fetchone()[0] == "error"
        con.execute("DELETE FROM schedule")


# -------------------------------------------------------------------------------------------------------------------- matchmaking
def _seed_company_with_need(cid, code, name, text, grade="B"):
    make_company(cid, code, name)
    with db.db() as con:
        con.execute("DELETE FROM needs WHERE company_id=?", (cid,))
        store.add_need(con, source="ir", company=name, title=text[:60], text=text, company_id=cid, grade=grade, kind="ir", published="2026-11-01")


def test_matchmaking_light_deep_review_and_budget(monkeypatch):
    with db.db() as con:
        con.execute("DELETE FROM pair_scores"); con.execute("DELETE FROM match_runs")
    _seed_company_with_need("JP-8101", "81010", "気象情報株式会社", "Cloud-resolving weather and climate simulation on supercomputers for disaster prediction and heavy rainfall forecasting")
    out = matchmaker.light()
    assert out["pairs"] > 0 and out["companies"] >= 1
    prs = matchmaker.pairs(company="JP-8101")
    assert prs and prs[0]["light_at"] and prs[0]["team_id"] in ("tomita-ccs", "miyoshi-da", "tsubokura-cpus") or prs[0]["shared"]
    assert all(p["light_score"] <= 1 for p in prs) and len(prs) <= config.MATCH_TOP_TEAMS
    assert prs[0]["light_score"] >= prs[-1]["light_score"]
    # promising escalates to deep automatically, bounded by the daily budget
    monkeypatch.setattr(config, "MATCH_PROMISING", 0.0)
    matchmaker.light()
    assert matchmaker.pairs(company="JP-8101", promising=True)
    monkeypatch.setattr(config, "MATCH_DEEP_PER_HOUR", 1)
    d = matchmaker.deep()
    assert d["deep_done"] + d["errors"] <= 1
    done = matchmaker.pairs(company="JP-8101", promising=True)
    assert any(p["deep"] and p["deep_at"] for p in done)
    d2 = matchmaker.deep()                                                # the hourly budget is used up
    assert d2["deep_done"] == 0 and d2["errors"] == 0
    p = done[0]
    assert matchmaker.set_review(p["company_id"], p["team_id"], "starred")
    assert matchmaker.pairs(review="starred")[0]["company_id"] == "JP-8101"
    with pytest.raises(ValueError):
        matchmaker.set_review(p["company_id"], p["team_id"], "bogus")
    st = matchmaker.status()
    assert st["last_light"] and st["last_deep"] and st["deep_budget"] == 1 and st["deep_hour"] >= 1 and st["pairs"] > 0


def test_deep_redundancy_skip_and_significant_change(monkeypatch):
    with db.db() as con:
        con.execute("DELETE FROM pair_scores"); con.execute("DELETE FROM match_runs")
    _seed_company_with_need("JP-8103", "81030", "再掘株式会社", "Cloud-resolving weather and climate simulation on supercomputers for disaster prediction and heavy rainfall forecasting")
    monkeypatch.setattr(config, "MATCH_PROMISING", 0.0)
    monkeypatch.setattr(config, "MATCH_DEEP_PER_HOUR", 50)
    matchmaker.light(["JP-8103"])
    first = matchmaker.deep()
    assert first["deep_done"] >= 1, first
    n_first = first["deep_done"]
    with db.db() as con:
        con.execute("DELETE FROM match_runs")                                # pretend an hour has passed: budget is not what stops the second run
    again = matchmaker.deep()
    assert again["deep_done"] == 0 and again["redundant"] >= n_first      # redundant: dug, inputs unchanged
    assert matchmaker.status()["deep_queue"]["redundant"] >= n_first
    # a harmless re-write of timestamps is not a significant change
    with db.db() as con:
        con.execute("UPDATE capabilities SET updated_at=updated_at+1 WHERE 1=1") if "updated_at" in [r[1] for r in con.execute("PRAGMA table_info(capabilities)")] else None
        con.execute("UPDATE pair_scores SET deep_at=deep_at-7*3600")        # old enough that a change would be acted on
    assert matchmaker.deep()["deep_done"] == 0
    # a significant change to the company (a new strong signal) re-opens its pairs at once
    with db.db() as con:
        store.add_need(con, source="ir", company="再掘株式会社", title="New large simulation programme", text="Cloud-resolving weather and climate simulation capacity expansion for heavy rainfall forecasting",
                       company_id="JP-8103", grade="A", kind="ir", published="2026-12-01")
    with db.db() as con:
        con.execute("DELETE FROM match_runs")
    third = matchmaker.deep()
    assert third["deep_done"] >= 1
    # ... and unchanged pairs are refreshed after the refresh interval
    with db.db() as con:
        con.execute("DELETE FROM match_runs")
        con.execute("UPDATE pair_scores SET deep_at=? WHERE company_id='JP-8103'", (db.now() - 15 * 86400,))
    monkeypatch.setattr(config, "MATCH_DEEP_RECHECK_DAYS", 14)
    assert matchmaker.deep()["deep_done"] >= 1
    # a legacy dug pair without a fingerprint is baselined, not re-dug
    with db.db() as con:
        con.execute("DELETE FROM match_runs"); con.execute("UPDATE pair_scores SET deep_fp=NULL WHERE company_id='JP-8103'")
    assert matchmaker.deep()["deep_done"] == 0


def test_deep_team_change_and_per_wakeup(monkeypatch):
    monkeypatch.setattr(config, "MATCH_DEEP_PER_HOUR", 8)
    monkeypatch.setattr(config, "MATCH_DEEP_INTERVAL", "15 min")
    assert matchmaker.per_wakeup() == 2
    monkeypatch.setattr(config, "MATCH_DEEP_INTERVAL", "1 h")
    assert matchmaker.per_wakeup() == 8
    monkeypatch.setattr(config, "MATCH_DEEP_PER_HOUR", 0)
    assert matchmaker.per_wakeup() == 0
    with db.db() as con:
        m1 = matchmaker._team_models(con)
        tid = next(iter(m1))
        con.execute("UPDATE capabilities SET summary=summary||' Extended with a new accelerator backend.' WHERE team_id=?", (tid,))
        m2 = matchmaker._team_models(con)
    assert m1[tid]["fp"] != m2[tid]["fp"]
    assert all(m1[t]["fp"] == m2[t]["fp"] for t in m1 if t != tid)


def test_deep_interval_selectable_in_settings(monkeypatch):
    from bridge import settings
    f = settings.BY_KEY["MATCH_DEEP_INTERVAL"]
    assert f["kind"] == "choice" and "15 min" in f["choices"] and "24 h" in f["choices"]
    settings.save({"MATCH_DEEP_INTERVAL": "30 min"})
    assert config.deep_interval_hours() == 0.5
    row = next(j for j in scheduler.status() if j["job"] == "match_deep")
    assert row["interval_hours"] == 0.5
    with pytest.raises(ValueError):
        settings.save({"MATCH_DEEP_INTERVAL": "7 min"})
    scheduler.configure("match_deep", interval_hours=2.1)                   # the Schedule tab maps to the nearest menu entry
    assert config.MATCH_DEEP_INTERVAL == "2 h"
    settings.save({"MATCH_DEEP_INTERVAL": ""})
    assert config.deep_interval_hours() == 0.25 and scheduler.JOBS["match_deep"][1] == 0.25


def test_deep_numbers_all_in_settings(monkeypatch):
    from bridge import settings
    keys = ["MATCH_DEEP_INTERVAL", "MATCH_DEEP_PER_HOUR", "MATCH_DEEP_RECHECK_DAYS", "MATCH_DEEP_RETRY_HOURS", "MATCH_DEEP_CHANGE_GAP_HOURS", "MATCH_FP_SIGNALS", "MATCH_FP_ARCH_MIN"]
    assert all(k in settings.BY_KEY and settings.BY_KEY[k]["group"] == "Matchmaking" for k in keys)
    settings.save({"MATCH_FP_SIGNALS": "2", "MATCH_DEEP_CHANGE_GAP_HOURS": "48", "MATCH_DEEP_PER_HOUR": "12"})
    try:
        assert config.MATCH_FP_SIGNALS == 2 and config.MATCH_DEEP_CHANGE_GAP_HOURS == 48 and config.MATCH_DEEP_PER_HOUR == 12
        with pytest.raises(ValueError):
            settings.save({"MATCH_DEEP_PER_HOUR": "many"})
        # the change gap is honoured: a changed pair dug an hour ago is left alone when the gap is 48 h
        with db.db() as con:
            con.execute("DELETE FROM pair_scores"); con.execute("DELETE FROM match_runs")
        _seed_company_with_need("JP-8104", "81040", "間隔株式会社", "Cloud-resolving weather and climate simulation on supercomputers for disaster prediction and heavy rainfall forecasting")
        monkeypatch.setattr(config, "MATCH_PROMISING", 0.0)
        matchmaker.light(["JP-8104"])
        assert matchmaker.deep()["deep_done"] >= 1
        with db.db() as con:
            con.execute("UPDATE pair_scores SET deep_fp='stale', deep_at=deep_at-3600"); con.execute("DELETE FROM match_runs")
        assert matchmaker.deep()["deep_done"] == 0
        settings.save({"MATCH_DEEP_CHANGE_GAP_HOURS": "0.5"})
        with db.db() as con:
            con.execute("DELETE FROM match_runs")
        assert matchmaker.deep()["deep_done"] >= 1
    finally:
        settings.save({"MATCH_FP_SIGNALS": "", "MATCH_DEEP_CHANGE_GAP_HOURS": "", "MATCH_DEEP_PER_HOUR": ""})


def test_matchmaking_ignores_synthetic_only_companies():
    make_company("JP-8102", "81020", "合成のみ株式会社")
    with db.db() as con:
        store.add_need(con, source="llm_hypothesis", company="合成のみ", title="hyp", text="weather simulation", company_id="JP-8102", kind="llm_hypothesis")
    matchmaker.light()
    assert matchmaker.pairs(company="JP-8102") == []


# ------------------------------------------------------------------------------------------------------------------------------- API
def test_api_endpoints():
    from fastapi.testclient import TestClient
    from bridge import api
    with TestClient(api.app) as c:
        assert len(c.get("/api/org").json()) == 7
        r = c.get("/api/search", params={"q": "climate"}).json()
        assert r["total"] >= 1
        assert c.get("/api/search", params={"q": ""}).json()["total"] == 0
        s = c.get("/api/schedule").json()
        assert {j["job"] for j in s["jobs"]} == set(scheduler.JOBS) and "hosts" in s
        assert c.post("/api/schedule/teams", json={"interval_hours": 2}).json()["interval_hours"] == 2
        assert c.post("/api/schedule/teams", json={"interval_hours": 0.01}).status_code == 400
        assert c.post("/api/schedule/nope", json={"enabled": False}).status_code == 404
        assert c.post("/api/schedule/nope/run").status_code == 404
        assert c.get("/api/matchmaking").json()["threshold"] == config.MATCH_PROMISING
        assert isinstance(c.get("/api/matchmaking/pairs", params={"promising": True}).json(), list)
        assert c.post("/api/matchmaking/review", json={"company_id": "x", "team_id": "y", "review": "seen"}).status_code == 404
        assert c.post("/api/matchmaking/review", json={"company_id": "x", "team_id": "y", "review": "bad"}).status_code == 400
        t = c.get("/api/teams").json()
        assert len(t) >= 43 and {"kind", "updated", "match"} <= set(t[0])
        assert "matchmaking" in c.get("/api/teams/tomita-ccs/overview").json()
        assert c.get("/api/settings").status_code == 200
        c.post("/api/schedule/teams", json={"interval_hours": 1})
