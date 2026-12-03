"""v0.5.4: AI match for one pair on demand, per-company/team runs, shortcut links, the R-CCS newsroom. No network."""
import json

import httpx
import pytest

from bridge import config, db, links, matchmaker, newsroom, scheduler
from bridge.collectors import companyintel
from test_v05 import _seed_company_with_need

TEXT = "Cloud-resolving weather and climate simulation on supercomputers for disaster prediction and heavy rainfall forecasting"

LIST_HTML = """<html><body><select><option value="/en/outreach/topics/index.html?year=2025">2025</option></select>
<a href="/en/outreach/topics/index.html?year=2025">2025</a><a href="/en/outreach/topics/index.html">self</a>
<h2>November, 2026</h2>
<a href="https://www.r-ccs.riken.jp/en/outreach/topics/20261113-1/index.html">RIKYU AI for Science supercomputer enters production operation</a>
<a href="/en/outreach/topics/20261008-1/index.html">Best Paper Award at QCE 2026 for Jan Erik Reinhard Wichman and colleagues</a>
<a href="/en/outreach/topics/20261008-1/index.html">more</a><a href="/en/about/index.html">About</a></body></html>"""
ENTRY_HTML = """<html><head><title>Best Paper | R-CCS</title><meta property="og:title" content="Best Paper Award"><meta property="og:image" content="/en/assets/uploads/sites/2/2026/10/award.jpg">
<meta property="og:description" content="Award news"></head><body><header><p>navigation text that is long enough to be a paragraph here ok</p></header>
<h1>Best Paper Award at QCE 2026</h1><p>Researchers of the Tomita Climate Modeling team and Jan Erik Reinhard Wichman received the award for work on quantum-HPC.</p></body></html>"""


@pytest.fixture(autouse=True)
def _clean():
    with db.db() as con:
        con.execute("DELETE FROM rccs_news"); con.execute("DELETE FROM rccs_news_teams"); con.execute("DELETE FROM media WHERE owner_kind='news'")


def test_deep_pair_runs_now_ignoring_redundancy_and_budget(monkeypatch):
    with db.db() as con:
        con.execute("DELETE FROM pair_scores"); con.execute("DELETE FROM match_runs")
    _seed_company_with_need("JP-8201", "82010", "即時株式会社", TEXT)
    monkeypatch.setattr(config, "MATCH_PROMISING", 0.0)
    monkeypatch.setattr(config, "MATCH_DEEP_PER_HOUR", 1)
    matchmaker.light(["JP-8201"])
    p = matchmaker.pairs(company="JP-8201")[0]
    r1 = matchmaker.deep_pair("JP-8201", p["team_id"])
    assert r1["match_id"] and r1["quadrant"] and r1["mode"]
    r2 = matchmaker.deep_pair("JP-8201", p["team_id"])        # dug and unchanged, hourly budget 1 already used: still runs
    assert r2["match_id"] != r1["match_id"]
    after = matchmaker.pairs(company="JP-8201")[0]
    assert after["deep"]["priority"] == r2["priority"] and after["deep_match_id"] == r2["match_id"]
    assert matchmaker.used_last_hour() >= 2                   # manual runs are counted in the hour
    with pytest.raises(KeyError):
        matchmaker.deep_pair("JP-8201", "no-such-team")


def test_deep_pair_without_signals_is_a_clear_error():
    with db.db() as con:
        con.execute("DELETE FROM needs WHERE company_id='JP-8202'")
    from test_companyintel import make_company
    make_company("JP-8202", "82020", "無信号株式会社")
    with db.db() as con:
        con.execute("INSERT OR REPLACE INTO pair_scores(company_id,team_id,light_score,light_at) VALUES('JP-8202','tomita-ccs',0.1,?)", (db.now(),))
    with pytest.raises(ValueError):
        matchmaker.deep_pair("JP-8202", "tomita-ccs")


def test_run_for_company_light_and_deep(monkeypatch):
    with db.db() as con:
        con.execute("DELETE FROM pair_scores"); con.execute("DELETE FROM match_runs")
    _seed_company_with_need("JP-8203", "82030", "個別株式会社", TEXT)
    monkeypatch.setattr(config, "MATCH_PROMISING", 0.0)
    out = matchmaker.run_for(company_id="JP-8203", stage="light")
    assert out["light"]["pairs"] > 0
    out = matchmaker.run_for(company_id="JP-8203", stage="deep", limit=2)
    assert out["deep"]["deep_done"] == 2 and not out["deep"]["errors"]
    with pytest.raises(ValueError):
        matchmaker.run_for()


def test_api_pair_ai_and_for_and_links():
    from fastapi.testclient import TestClient

    from bridge import api
    _seed_company_with_need("JP-8204", "82040", "画面株式会社", TEXT)
    matchmaker.light(["JP-8204"])
    tid = matchmaker.pairs(company="JP-8204")[0]["team_id"]
    with TestClient(api.app) as c:
        r = c.post("/api/matchmaking/pair/ai", json={"company_id": "JP-8204", "team_id": tid, "sync": True})
        assert r.status_code == 200 and r.json()["match_id"]
        assert c.post("/api/matchmaking/pair/ai", json={"company_id": "JP-8204", "team_id": "nope"}).status_code == 404
        assert c.post("/api/matchmaking/for", json={}).status_code == 400
        assert c.post("/api/matchmaking/for", json={"company_id": "JP-8204", "stage": "light"}).json()["light"]["pairs"] > 0
        tl = c.get(f"/api/links/team/{tid}").json()
        assert any("Report Navigator" in l["label"] or "navigator" in l["label"].lower() for l in tl["links"]) and tl["query"]
        cl = c.get("/api/links/company/JP-8204").json()
        assert any("kabutan" in l["url"] for l in cl["links"])
        assert c.get("/api/links/team/none").status_code == 404
        assert {l["id"] for l in c.get("/api/links").json()} >= {"navigator", "achievements", "highlights", "hpci", "photos"}
        assert c.get("/api/newsroom").json()["items"] == []


def test_links_are_plain_urls_and_result_site_is_the_report_navigator():
    g = {l["id"]: l for l in links.GLOBAL}
    assert g["navigator"]["url"] == "https://fugaku2nd.zendesk.com/hc/en-us/p/report_viewer_top"
    t = links.team_links({"name_en": "Climate Team", "pi": "Hirofumi Tomita", "url": "https://www.r-ccs.riken.jp/x/"})
    assert t["query"] == "Climate Team Hirofumi Tomita" and all(l["url"].startswith("https://") for l in t["links"])


def test_parse_list_finds_entries_years_and_ignores_other_links():
    ents, years = newsroom.parse_list(LIST_HTML, "https://www.r-ccs.riken.jp/en/outreach/topics/", "News")
    ids = {e["id"]: e for e in ents}
    assert set(ids) == {"20261113-1", "20261008-1"}
    assert ids["20261008-1"]["title"].startswith("Best Paper Award") and ids["20261008-1"]["date"] == "2026-10-08"
    assert years == ["https://www.r-ccs.riken.jp/en/outreach/topics/index.html?year=2025"]


def test_parse_entry_takes_own_picture_not_generic_one():
    d = newsroom.parse_entry(ENTRY_HTML, "https://www.r-ccs.riken.jp/en/outreach/topics/20261008-1/index.html")
    assert d["image_url"].endswith("/2026/10/award.jpg") and d["title"] == "Best Paper Award at QCE 2026"
    gen = ENTRY_HTML.replace("/2026/10/award.jpg", "/2021/03/outreach-10.jpg")
    assert newsroom.parse_entry(gen, "https://www.r-ccs.riken.jp/x/")["image_url"] == ""


def test_newsroom_cycle_links_teams_by_name_and_member_and_registers_picture(monkeypatch):
    monkeypatch.setattr(companyintel, "public_http_url", lambda u: True)
    monkeypatch.setattr(companyintel, "robots_ok", lambda u, c: True)
    monkeypatch.setattr(config, "NEWS_ARCHIVE_YEARS", 0)
    with db.db() as con:
        con.execute("UPDATE teams SET members_json=? WHERE id='tomita-ccs'", (json.dumps(["Jan Erik Reinhard Wichman"]),))
        con.execute("UPDATE teams SET members_json='[]' WHERE id='miyoshi-da'")

    def handler(req: httpx.Request):
        u = str(req.url)
        if u.endswith("/robots.txt"):
            return httpx.Response(404)
        if "20261008-1" in u:
            return httpx.Response(200, text=ENTRY_HTML, headers={"content-type": "text/html"})
        if "20261113-1" in u:
            return httpx.Response(200, text="<html><h1>RIKYU enters operation</h1><p>The RIKYU system is open to users of the AI for Science platform now.</p></html>", headers={"content-type": "text/html"})
        if "/outreach/topics/" in u or "/research/press/" in u:
            return httpx.Response(200, text=LIST_HTML, headers={"content-type": "text/html"})
        return httpx.Response(404)
    out = newsroom.run_cycle(httpx.Client(transport=httpx.MockTransport(handler)))
    assert out["entries_new"] == 2 and out["entries_read"] == 2, out
    items = newsroom.items()
    assert [i["id"] for i in items] == ["20261113-1", "20261008-1"]                # newest first
    award = next(i for i in items if i["id"] == "20261008-1")
    assert any(t["id"] == "tomita-ccs" for t in award["teams"])
    assert newsroom.items(team="tomita-ccs")[0]["id"] == "20261008-1"
    assert newsroom.items(q="RIKYU")[0]["id"] == "20261113-1"
    with db.db() as con:
        assert con.execute("SELECT src_url FROM media WHERE owner_kind='news' AND owner_id='20261008-1'").fetchone()
    again = newsroom.run_cycle(httpx.Client(transport=httpx.MockTransport(handler)))
    assert again["entries_new"] == 0 and again["entries_read"] == 0               # nothing is read twice
    assert newsroom.status()["entries"] == 2


def test_newsroom_search_kind_and_job_registered():
    from bridge import search
    with db.db() as con:
        con.execute("INSERT INTO rccs_news(id,url,date,title,summary,status,found_at) VALUES('20261001-1','https://www.r-ccs.riken.jp/en/outreach/topics/20261001-1/','2026-10-01','Venus atmosphere data assimilation','LETKF study','ok',?)", (db.now(),))
    search.ensure_fresh(("press",), force=True)
    assert [g["kind"] for g in search.search("venus")["groups"]] == ["press"]
    assert "news" in scheduler.JOBS and scheduler.JOBS["news"][1] == 6.0


def test_gallery_images_keep_photographs_only():
    from bridge import media
    html = ('<img src="/en/assets/uploads/sites/2/2020/12/fugaku-photo1.jpg" alt="Fugaku"><img src="/en/assets/uploads/sites/2/2021/03/logo.png">'
            '<img src="/en/assets/img/common/icon.svg"><img src="/en/assets/uploads/sites/2/2020/12/fugaku-photo1.jpg"><img src="/en/assets/uploads/sites/2/2021/01/ibm_kobe.jpg" alt="Kobe"><img src="/en/outreach/thumb_rikyu-photo1-en.png" alt="RIKYU">')
    got = media.gallery_images(html, "https://www.r-ccs.riken.jp/en/outreach/photos/")
    assert [u.rsplit("/", 1)[1] for u, _ in got] == ["thumb_rikyu-photo1-en.png", "fugaku-photo1.jpg", "ibm_kobe.jpg"] and got[1][1] == "Fugaku"


def test_ui_keeps_tab_and_dark_mode_chips_use_theme_colours():
    from pathlib import Path
    st = Path(__file__).resolve().parent.parent / "bridge" / "static"
    core, css, d = (st / "core.js").read_text(encoding="utf-8"), (st / "app.css").read_text(encoding="utf-8"), (st / "views-d.js").read_text(encoding="utf-8")
    assert "KEEP_TAB" in core and "LAST_TAB" in core and "card.replaceWith(pairRow" in d
    assert "#f3f6ff" not in css and ".lkc.int{background:var(--acc2)}" in css and "button{color:var(--ink)}" in css
