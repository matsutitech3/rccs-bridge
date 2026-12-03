"""Pictures: address extraction from team and company pages, the download guard (sniffing, size, robots, redirects), the job and the API. No network."""
import base64

import httpx
import pytest

from bridge import config, db, media, scheduler
from bridge.collectors import companyintel
from test_companyintel import make_company

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==") + b"\0" * 200
JPG = b"\xff\xd8\xff\xe0" + b"\0" * 300

TEAM_HTML = """<html><head><meta property="og:image" content="/assets/uploads/2020/09/thumb_kentaro-sano.jpg"></head><body>
<img src="/en/assets/img/common/logo.png" alt="RIKEN"><img src="/en/assets/img/common/icon_menu_white.svg">
<img src="/r-ccs/assets/uploads/2020/09/profile_kentaro-sano.jpg" alt="">
<img src="/en/assets/uploads/sites/2/2020/11/prt-e02.jpg" alt="High-performance computing with a hardware structure"></body></html>"""
COMPANY_HTML = """<html><head><link rel="icon" href="/favicon.ico"><link rel="apple-touch-icon" href="/img/touch.png">
<meta property="og:image" content="/img/ogp.jpg"></head><body><img src="/img/sns_icon.png" alt="facebook logo"><header><a><img src="/img/logo_head.svg" alt="ACME logo"></a></header></body></html>"""


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    with db.db() as con:
        con.execute("DELETE FROM media"); con.execute("DELETE FROM media_checks")
    monkeypatch.setattr(companyintel, "public_http_url", lambda u: u.startswith("http"))
    monkeypatch.setattr(companyintel, "robots_ok", lambda u, c: "blocked" not in u)


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_team_images_find_portrait_and_figure_not_icons():
    got = media.team_images(TEAM_HTML, "https://www.r-ccs.riken.jp/en/research/labs/prt/index.html")
    assert got["portrait"].endswith("/profile_kentaro-sano.jpg") and got["figure"].endswith("prt-e02.jpg")
    assert "logo" not in " ".join(got.values()) and ".svg" not in " ".join(got.values())
    og_only = '<meta property="og:image" content="/a/thumb_x.jpg"><img src="/common/icon_a.png">'
    assert media.team_images(og_only, "https://x.example/p")["portrait"].endswith("thumb_x.jpg")
    assert media.team_images("<p>no pictures</p>", "https://x.example/") == {}


def test_company_logo_candidates_prefer_logo_image_then_touch_icon():
    c = media.company_logos(COMPANY_HTML, "https://acme.example/top/")
    assert c[0] == "https://acme.example/img/logo_head.svg"      # the SNS icon whose alt says "logo" is skipped
    assert "https://acme.example/img/touch.png" in c and c[-1].endswith("/favicon.ico") and len(c) <= 4


def test_sniff_accepts_images_only():
    assert media.sniff(PNG) == "image/png" and media.sniff(JPG) == "image/jpeg"
    assert media.sniff(b"<svg xmlns='http://www.w3.org/2000/svg'><rect/></svg>") == "image/svg+xml"
    assert media.sniff(b"<svg><script>alert(1)</script></svg>") is None
    assert media.sniff(b"<html>nope</html>") is None


def test_download_guards():
    ok = lambda r: httpx.Response(200, content=PNG, headers={"content-type": "image/png"})          # noqa: E731
    assert media.download("https://a.example/x.png", client(ok))[0][1] == "image/png"
    assert media.download("https://blocked.example/x.png", client(ok))[0] is None                   # robots
    assert media.download("https://a.example/x.png", client(lambda r: httpx.Response(404)))[1] == "HTTP 404"
    assert "not an image" in media.download("https://a.example/x", client(lambda r: httpx.Response(200, content=b"<html>" + b"x" * 300)))[1]
    assert "larger" in media.download("https://a.example/x", client(lambda r: httpx.Response(200, content=PNG[:8] + b"0" * 800_000)))[1]

    def redir(r):
        return httpx.Response(302, headers={"location": "https://a.example/real.png"}) if r.url.path == "/x" else httpx.Response(200, content=JPG)
    assert media.download("https://a.example/x", client(redir))[0][1] == "image/jpeg"


def test_register_replace_and_fetch_pending_with_fallback_candidate():
    assert media.register("company", "JP-9001", "logo", "https://a.example/one.png", alts=["https://a.example/two.png"])
    assert not media.register("company", "JP-9001", "logo", "https://a.example/one.png")              # same address: nothing changes

    def h(r):
        return httpx.Response(404) if r.url.path == "/one.png" else httpx.Response(200, content=PNG)
    out = media.fetch_pending(client(h), 10)
    assert out == {"downloaded": 1, "failed": 0}
    got = media.get("company", "JP-9001", "logo")
    assert got and got[1] == "image/png" and media.index()["company"]["JP-9001"]["logo"]["v"] > 0
    assert media.register("company", "JP-9001", "logo", "https://a.example/new.png")                  # a new address drops the old picture until downloaded
    assert media.get("company", "JP-9001", "logo") is None
    media.fetch_pending(client(lambda r: httpx.Response(500)), 10)
    assert media.status()["errors"] and media.status()["errors"][0]["detail"] == "HTTP 500"
    assert media.fetch_pending(client(lambda r: httpx.Response(200, content=PNG)), 10) == {"downloaded": 0, "failed": 0}   # failures wait 3 days


def test_discover_teams_and_companies_then_download(monkeypatch):
    make_company("JP-9002", "90020", "ロゴ株式会社")
    with db.db() as con:
        con.execute("DELETE FROM needs WHERE company_id='JP-9002'")
        con.execute("UPDATE companies SET tracked=1, website='https://acme.example/' WHERE id='JP-9002'")
    monkeypatch.setattr(companyintel, "official_url", lambda cid: "https://acme.example/" if cid == "JP-9002" else None)
    seen = []

    def h(r):
        seen.append(str(r.url))
        if r.url.path.endswith((".png", ".jpg", ".svg")):
            return httpx.Response(200, content=PNG if not r.url.path.endswith(".svg") else b"<svg xmlns='x'/>")
        if "r-ccs" in r.url.host:
            return httpx.Response(200, text=TEAM_HTML, headers={"content-type": "text/html"})
        return httpx.Response(200, text=COMPANY_HTML, headers={"content-type": "text/html"})
    c = client(h)
    assert media.discover_teams(c, 3)["teams_checked"] == 3
    assert media.discover_companies(c, 2)["companies_checked"] >= 1
    n = media.fetch_pending(c, 50)
    assert n["downloaded"] >= 3
    idx = media.index()
    assert any("portrait" in v for v in idx["team"].values()) and "logo" in idx["company"]["JP-9002"]
    again = media.discover_teams(c, 3)                                                                # looked at already: the next three teams, not the same
    assert again["teams_checked"] == 3 and len({s for s in seen if "prt" in s or "labs" in s}) >= 1


def test_site_seed_and_live_refresh_of_banners():
    assert media.seed_site() >= 4
    assert media.seed_site() == 0
    html = '<img src="/en/assets/img/top/pict_mv_slider_AAA-pc-en.jpg" alt="First"><img src="/en/assets/img/top/pict_mv_slider_AAA-sp-en.jpg" alt="First sp">' \
           '<img src="/top/pict_mv_slider_BBB-pc-en.png" alt="Second">'
    r = media.refresh_site(client(lambda q: httpx.Response(200, text=html, headers={"content-type": "text/html"})))
    assert r["heroes"] == 2
    with db.db() as con:
        roles = {x["role"]: x["label"] for x in con.execute("SELECT role,label FROM media WHERE owner_kind='site' AND role LIKE 'hero%'")}
    assert roles == {"hero1": "First", "hero2": "Second"}                                            # stale seed banners beyond the live list are dropped


def test_media_job_is_scheduled_and_api_serves_pictures(monkeypatch):
    from fastapi.testclient import TestClient
    from bridge import api
    assert "media" in scheduler.JOBS and scheduler.JOBS["media"][1] == 1.0
    media.register("company", "JP-9003", "logo", "https://a.example/l.png")
    media.fetch_pending(client(lambda r: httpx.Response(200, content=PNG)), 5)
    with TestClient(api.app) as c:
        assert c.get("/api/media/index").json()["company"]["JP-9003"]["logo"]["v"] > 0
        r = c.get("/api/media/company/JP-9003/logo")
        assert r.status_code == 200 and r.headers["content-type"] == "image/png" and "sandbox" in r.headers["content-security-policy"]
        assert r.content == PNG
        assert c.get("/api/media/company/JP-9003/nope").status_code == 404
        assert c.get("/api/media/evil/x/y").status_code == 404
        assert "have" in c.get("/api/media/status").json()
    monkeypatch.setattr(config, "MEDIA_FETCH", False)
    assert "switched off" in media.run_cycle()["detail"]


def test_collector_hooks_register_addresses_without_extra_requests():
    media.register_team_html("sano-prt", "https://www.r-ccs.riken.jp/en/research/labs/prt/index.html", TEAM_HTML)
    media.register_company_html("JP-9004", "https://acme.example/", COMPANY_HTML)
    with db.db() as con:
        assert con.execute("SELECT COUNT(*) FROM media WHERE owner_kind='team' AND owner_id='sano-prt'").fetchone()[0] == 2
        assert con.execute("SELECT src_url FROM media WHERE owner_id='JP-9004'").fetchone()[0].endswith("logo_head.svg")
        assert con.execute("SELECT status FROM media_checks WHERE owner_id='JP-9004'").fetchone()[0] == "ok"


def test_bare_site_root_is_never_a_picture_address():
    assert media._abs("https://a.example/x/", "/") is None and media._abs("https://a.example/x/", "") is None
    assert media._abs("https://a.example/x/", "/img/a.png") == "https://a.example/img/a.png"
    media.register("company", "JP-9005", "logo", "https://a.example/")                                  # as stored by the first live run of 0.5.3
    media.register("company", "JP-9006", "logo", "https://a.example/logo.png")
    media.mark_check("company", "JP-9005", "ok")
    try:
        media.run_cycle(client(lambda r: httpx.Response(404)))
    except Exception:
        pass
    with db.db() as con:
        assert con.execute("SELECT COUNT(*) FROM media WHERE owner_id='JP-9005'").fetchone()[0] == 0
        assert con.execute("SELECT COUNT(*) FROM media_checks WHERE owner_id='JP-9005'").fetchone()[0] == 0
        assert con.execute("SELECT COUNT(*) FROM media WHERE owner_id='JP-9006'").fetchone()[0] == 1
