"""Company enrichment (links, profile, financials, news): every source on fixtures, no network."""
import io
import json
import socket
import zipfile

import httpx
import pytest
from fastapi.testclient import TestClient

from bridge import config, db, jobs
from bridge.api import app
from bridge.collectors import companyintel as ci
from bridge.collectors import edinet

REAL_CLIENT = httpx.Client
PUBLIC = [(socket.AF_INET, 1, 6, "", ("93.184.216.34", 443))]
PRIVATE = [(socket.AF_INET, 1, 6, "", ("10.0.0.5", 443))]
LOOP = [(socket.AF_INET, 1, 6, "", ("127.0.0.1", 443))]


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    monkeypatch.setattr(ci, "_resolve", lambda host, port: LOOP if host in ("localhost", "intranet.test") else (PRIVATE if host.startswith("10.") else PUBLIC))
    monkeypatch.setattr(config, "GBIZINFO_TOKEN", "")
    monkeypatch.setattr(config, "SEARCH_PROVIDER", "none")


def make_company(cid="JP-9999", code="99990", name="テスト工業株式会社", **kw) -> dict:
    row = dict(id=cid, name_ja=name, name_en="TEST KOGYO", name_norm="テスト工業", sec_code=code, corp_number="1234567890123", industry33="機械", tracked=1, website=kw.get("website"))
    with db.db() as con:
        con.execute("DELETE FROM companies WHERE id=?", (cid,))
        for t in ("company_links", "company_facts", "company_news", "company_checks"):
            con.execute(f"DELETE FROM {t} WHERE company_id=?", (cid,))
        con.execute("INSERT INTO companies(id,name_ja,name_en,name_norm,sec_code,corp_number,industry33,tracked,website) VALUES(?,?,?,?,?,?,?,?,?)",
                    (row["id"], row["name_ja"], row["name_en"], row["name_norm"], row["sec_code"], row["corp_number"], row["industry33"], 1, row["website"]))
        return db.rows(con, "SELECT * FROM companies WHERE id=?", (cid,))[0]


HOME = """<html><head><meta charset="utf-8"><meta name="description" content="テスト工業は産業用ロボットと精密部品を製造し、シミュレーション技術を研究開発に活用しています。">
<meta property="og:site_name" content="Test Kogyo"></head><body>
<a href="/company/">企業情報</a><a href="/ir/">投資家情報</a><a href="https://ir.testkogyo.co.jp/library">IRライブラリ</a>
<a href="/sustainability/">サステナビリティ</a><a href="/rd/">研究開発</a><a href="/news/">ニュース</a><a href="/recruit/"><img alt="採用情報"></a>
<a href="javascript:alert(1)">IR</a><a href="mailto:a@b.c">お問い合わせ</a><a href="https://evil.example.org/news/">ニュース</a></body></html>"""

WD = {"results": {"bindings": [
    {"item": {"value": "http://www.wikidata.org/entity/Q123"}, "website": {"value": "https://www.testkogyo.co.jp/"}, "inception": {"value": "1950-04-01T00:00:00Z"},
     "employees": {"value": "5200"}, "hqLabel": {"value": "名古屋市"}, "ja": {"value": "https://ja.wikipedia.org/wiki/%E3%83%86%E3%82%B9%E3%83%88%E5%B7%A5%E6%A5%AD"}},
    {"item": {"value": "http://www.wikidata.org/entity/Q123"}, "employees": {"value": "5300"}, "en": {"value": "https://en.wikipedia.org/wiki/Test_Kogyo"}}]}}

RSS = """<?xml version="1.0"?><rss><channel>
<item><title>テスト工業、スパコン活用で新素材開発 - 日経</title><link>https://news.google.com/rss/articles/AAA</link><pubDate>Tue, 24 Nov 2026 03:00:00 GMT</pubDate><source url="https://nikkei.com">日経</source></item>
<item><title>別会社の決算 - 毎日</title><link>https://news.google.com/rss/articles/BBB</link><pubDate>Mon, 23 Nov 2026 03:00:00 GMT</pubDate><source url="https://mainichi.jp">毎日</source></item>
<item><title>Test Kogyo raises guidance</title><link>javascript:alert(1)</link><pubDate>Mon, 23 Nov 2026 03:00:00 GMT</pubDate></item>
</channel></rss>"""


def router(extra=None):
    seen = []

    def h(req: httpx.Request):
        u = str(req.url)
        seen.append(u)
        if extra and (r := extra(req)) is not None:
            return r
        host, path = req.url.host, req.url.path
        if path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private/\n")
        if host == "query.wikidata.org":
            return httpx.Response(200, json=WD)
        if host == "ja.wikipedia.org" and "/page/summary/" in path:
            return httpx.Response(200, json={"type": "standard", "title": "テスト工業", "extract": "テスト工業株式会社は、愛知県に本社を置く機械メーカー。産業用ロボットを主力とする。",
                                             "content_urls": {"desktop": {"page": "https://ja.wikipedia.org/wiki/テスト工業"}}})
        if host == "www.testkogyo.co.jp":
            return httpx.Response(200, text=HOME, headers={"content-type": "text/html; charset=utf-8"})
        if host == "news.google.com":
            return httpx.Response(200, text=RSS)
        return httpx.Response(404)
    return REAL_CLIENT(transport=httpx.MockTransport(h)), seen


def test_ssrf_guard():
    assert ci.public_http_url("https://www.example.com/")
    assert not ci.public_http_url("http://localhost/admin")
    assert not ci.public_http_url("http://intranet.test/")
    assert not ci.public_http_url("http://10.1.2.3/")
    assert not ci.public_http_url("file:///etc/passwd")
    assert not ci.public_http_url("javascript:alert(1)")
    assert ci.clean_url("javascript:alert(1)") is None and ci.clean_url("ftp://x.y/") is None and ci.clean_url("https://a.b/c")


def test_safe_get_respects_robots_redirects_and_size():
    def extra(req):
        if req.url.path == "/private/x":
            return httpx.Response(200, text="<html>secret</html>", headers={"content-type": "text/html"})
        if req.url.path == "/hop":
            return httpx.Response(302, headers={"location": "http://10.0.0.9/inside"})
        if req.url.path == "/big":
            return httpx.Response(200, content=b"<html>" + b"a" * 3_000_000, headers={"content-type": "text/html"})
        if req.url.path == "/pdf":
            return httpx.Response(200, content=b"%PDF", headers={"content-type": "application/pdf"})
    cl, _ = router(extra)
    assert ci.safe_get("https://www.testkogyo.co.jp/private/x", cl) is None        # robots.txt
    assert ci.safe_get("https://www.testkogyo.co.jp/hop", cl) is None              # redirect into the private network
    assert ci.safe_get("https://www.testkogyo.co.jp/pdf", cl) is None              # not HTML
    got = ci.safe_get("https://www.testkogyo.co.jp/big", cl, max_bytes=100_000)
    assert got and len(got[1]) <= 100_000
    assert ci.safe_get("https://www.testkogyo.co.jp/", cl)[0] == "https://www.testkogyo.co.jp/"


def test_parse_site_classifies_and_ignores_unsafe_links():
    d = ci.parse_site(HOME, "https://www.testkogyo.co.jp/")
    L = {k: v[0] for k, v in d["links"].items()}
    assert L["ir"] == "https://www.testkogyo.co.jp/ir/"                      # same-site IR preferred over the third-party host
    assert L["sustainability"].endswith("/sustainability/") and L["research"].endswith("/rd/") and L["careers"].endswith("/recruit/")
    assert L["newsroom"] == "https://www.testkogyo.co.jp/news/"              # evil.example.org is off-site: ignored for non-IR kinds
    assert L["about"].endswith("/company/")
    assert all(u.startswith("https://") for u in L.values())
    assert "シミュレーション" in d["description"]
    assert ci.registrable("www.a.co.jp") == "a.co.jp" and ci.registrable("ir.testkogyo.co.jp") == "testkogyo.co.jp" and ci.registrable("x.example.com") == "example.com"


def test_parse_wikidata_and_wikipedia_flow():
    d = ci.parse_wikidata(WD)
    assert d["qid"] == "Q123" and d["website"] == "https://www.testkogyo.co.jp/" and d["founded"] == "1950" and d["employees"] == 5300 and d["ja"] and d["en"]
    assert ci.parse_wikidata({"results": {"bindings": []}}) is None
    c = make_company()
    cl, _ = router()
    res = ci.enrich(c, ["wikidata", "wikipedia"], client=cl, pause=0)
    assert res["wikidata"]["status"] == "ok" and res["wikipedia"]["status"] == "ok"
    p = ci.profile(c["id"])
    kinds = {l["kind"] for l in p["links"]}
    assert {"official", "wikidata", "wikipedia", "market", "registry"} <= kinds
    assert p["attrs"]["founded"]["value"] == "1950" and p["attrs"]["employees"]["value"] == 5300 and p["attrs"]["hq"]["value"] == "名古屋市"
    assert p["description"][0]["source"] == "wikipedia" and "機械メーカー" in p["description"][0]["text"]
    with db.db() as con:
        assert con.execute("SELECT website FROM companies WHERE id=?", (c["id"],)).fetchone()[0] == "https://www.testkogyo.co.jp/"
    assert ci.wiki_title("https://ja.wikipedia.org/wiki/%E3%83%86%E3%82%B9%E3%83%88") == ("ja", "テスト")
    assert ci.wiki_title("https://evil.org/wiki/x") is None


def test_wikipedia_search_fallback_by_securities_code():
    def extra(req):
        if req.url.host == "query.wikidata.org":
            return httpx.Response(200, json={"results": {"bindings": []}})
        if req.url.host == "ja.wikipedia.org" and req.url.path == "/w/api.php":
            q = dict(req.url.params)
            if q.get("list") == "search":
                return httpx.Response(200, json={"query": {"search": [{"title": "別の会社", "snippet": "…"}, {"title": "テスト工業", "snippet": '<span>証券コード</span> 9999 テスト工業'}]}})
            return httpx.Response(200, json={"query": {"pages": [{"extlinks": [{"url": "https://www.jpx.co.jp/x"}, {"url": "https://www.testkogyo.co.jp/"}]}]}})
    c = make_company()
    cl, _ = router(extra)
    res = ci.enrich(c, ["wikidata", "wikipedia"], client=cl, pause=0)
    assert res["wikidata"]["status"] == "none" and res["wikipedia"]["status"] == "ok"
    p = ci.profile(c["id"])
    off = [l for l in p["links"] if l["kind"] == "official"][0]
    assert off["url"] == "https://www.testkogyo.co.jp/" and off["verified"] == 0         # unverified: from a Wikipedia external link
    assert any(l["kind"] == "wikipedia" for l in p["links"])


def test_site_source_end_to_end_and_robots_block():
    c = make_company(website="https://www.testkogyo.co.jp/")
    cl, seen = router()
    res = ci.enrich(c, ["site"], client=cl, pause=0)
    assert res["site"]["status"] == "ok"
    p = ci.profile(c["id"])
    got = {l["kind"]: l for l in p["links"]}
    assert got["ir"]["verified"] == 1 and got["research"]["url"].endswith("/rd/")
    assert p["description"][0]["source"] == "site"
    # unknown site -> skipped, never fetched
    c2 = make_company("JP-9998", "99980", "未知株式会社")
    assert ci.enrich(c2, ["site"], client=cl, pause=0)["site"]["status"] == "skipped"
    # robots disallow everything -> none
    cl2, _ = router(lambda req: httpx.Response(200, text="User-agent: *\nDisallow: /\n") if req.url.path == "/robots.txt" else None)
    assert ci.enrich(c, ["site"], client=cl2, pause=0)["site"]["status"] == "none"


def test_search_source_adds_only_same_site_links_and_logs_budget():
    c = make_company(website="https://www.testkogyo.co.jp/")
    qs = []

    def fake(q):
        qs.append(q)
        return [{"title": "x", "url": "https://wikipedia.org/zzz", "snippet": ""}, {"title": "テスト工業 IR", "url": "https://other.example.net/ir", "snippet": "テスト工業"},
                {"title": "テスト工業 研究開発", "url": "https://www.testkogyo.co.jp/rd/ai.html", "snippet": "テスト工業"}]
    cl, _ = router()
    res = ci.enrich(c, ["search"], client=cl, search_fn=fake, pause=0)
    assert res["search"]["status"] == "ok" and len(qs) == 2          # site known: only ir + research intents
    urls = [l["url"] for l in ci.profile(c["id"])["links"]]
    assert "https://www.testkogyo.co.jp/rd/ai.html" in urls and not any("other.example.net" in u for u in urls)
    c2 = make_company("JP-9997", "99970", "探索株式会社")
    res = ci.enrich(c2, ["search"], client=cl, search_fn=lambda q: [{"title": "探索 公式", "url": "https://www.tansaku.example.jp/about", "snippet": "探索株式会社"}] if "公式" in q else [], pause=0)
    off = [l for l in ci.profile(c2["id"])["links"] if l["kind"] == "official"]
    assert off and off[0]["url"] == "https://www.tansaku.example.jp/" and off[0]["verified"] == 0
    assert ci.enrich(c, ["search"], client=cl, pause=0)["search"]["status"] == "skipped"       # no provider configured


def test_news_filters_by_company_name_and_unsafe_links():
    items = ci.parse_news(RSS, ["テスト工業", "TEST KOGYO"])
    assert [i["title"] for i in items] == ["テスト工業、スパコン活用で新素材開発"] and items[0]["outlet"] == "日経" and items[0]["published"] == "2026-11-24"
    c = make_company()
    cl, _ = router()
    r = ci.enrich(c, ["news"], client=cl, pause=0)
    assert r["news"]["status"] == "ok" and r["news"]["news"] == 1
    assert ci.enrich(c, ["news"], client=cl, pause=0)["news"]["news"] == 0         # idempotent
    with db.db() as con:
        assert con.execute("SELECT 1 FROM company_checks WHERE company_id=? AND source='news'", (c["id"],)).fetchone()
        assert not con.execute("SELECT 1 FROM company_checks WHERE company_id=? AND source='intel'", (c["id"],)).fetchone()   # news run does not mark the profile as fresh


BING = """<?xml version="1.0"?><rss xmlns:News="https://www.bing.com/news"><channel>
<item><title>テスト工業が新工場</title><link>http://www.bing.com/news/apiclick.aspx?ref=FexRss&amp;url=https%3a%2f%2fwww.example.jp%2fnews%2f1&amp;c=1</link><pubDate>Mon, 30 Nov 2026 10:20:00 GMT</pubDate><News:Source>Example News</News:Source></item>
<item><title>無関係</title><link>http://www.bing.com/news/apiclick.aspx?url=https%3a%2f%2fx.example.jp%2f</link><pubDate>Mon, 30 Nov 2026 10:20:00 GMT</pubDate></item></channel></rss>"""


def test_news_falls_back_to_bing_and_unwraps_links():
    c = make_company()

    def extra(req):
        if req.url.host == "news.google.com":
            return httpx.Response(429)
        if req.url.host == "www.bing.com":
            return httpx.Response(200, text=BING)
    cl, _ = router(extra)
    r = ci.enrich(c, ["news"], client=cl, pause=0)["news"]
    assert r["status"] == "ok" and r["news"] == 1 and "bing-news" in r["detail"] and "429" in r["detail"]
    with db.db() as con:
        row = con.execute("SELECT url,outlet,source FROM company_news WHERE company_id=?", (c["id"],)).fetchone()
    assert tuple(row) == ("https://www.example.jp/news/1", "Example News", "bing-news")
    cl2, _ = router(lambda req: httpx.Response(500) if req.url.host in ("news.google.com", "www.bing.com") else None)
    r = ci.enrich(c, ["news"], client=cl2, pause=0)["news"]
    assert r["status"] == "error" and "HTTP 500" in r["detail"]


def test_site_probes_guess_missing_sections_but_not_soft_404s():
    def extra(req):
        if req.url.host == "www.testkogyo.co.jp" and req.url.path in ("/", ""):
            return httpx.Response(200, text="<html><body><nav>menu in javascript</nav></body></html>", headers={"content-type": "text/html"})
        if req.url.host == "www.testkogyo.co.jp" and req.url.path == "/ir/":
            return httpx.Response(200, text="<html>IR</html>", headers={"content-type": "text/html"})
        if req.url.host == "www.testkogyo.co.jp" and req.url.path == "/company/":
            return httpx.Response(302, headers={"location": "https://www.testkogyo.co.jp/"})           # soft 404: back to the home page
        if req.url.host == "www.testkogyo.co.jp" and req.url.path != "/robots.txt":
            return httpx.Response(404)
    c = make_company(website="https://www.testkogyo.co.jp/")
    cl, seen = router(extra)
    r = ci.enrich(c, ["site"], client=cl, pause=0)["site"]
    got = {l["kind"]: l for l in ci.profile(c["id"])["links"]}
    assert r["status"] == "ok" and got["ir"]["url"] == "https://www.testkogyo.co.jp/ir/" and got["ir"]["verified"] == 0
    assert "about" not in got and "careers" not in got
    assert sum(1 for u in seen if u.endswith("/robots.txt")) == 1          # robots.txt is fetched once per host, not once per probe
    assert len(seen) <= 14


def test_long_anchor_text_is_not_a_navigation_label():
    d = ci.parse_site('<a href="/jp/sustainability/?x=1">「トピックス」（東富士研究所が新たに自然共生サイトに認定）を更新しました</a><a href="/news/">お知らせ</a>', "https://a.example.co.jp/")
    assert "sustainability" in d["links"] and d["links"]["newsroom"][1] == "お知らせ"
    assert "研究" not in d["links"].get("research", ("", ""))[1]                    # the ticker text must not be classified as R&D by its words



def test_gbizinfo_requires_token_and_parses(monkeypatch):
    c = make_company()
    cl, _ = router()
    assert ci.enrich(c, ["gbizinfo"], client=cl, pause=0)["gbizinfo"]["status"] == "skipped"
    monkeypatch.setattr(config, "GBIZINFO_TOKEN", "tok")
    seen = {}

    def extra(req):
        if req.url.host != "info.gbiz.go.jp":
            return None
        seen["tok"] = req.headers.get("x-hojininfo-api-token")
        if req.url.path.endswith("/patent"):
            return httpx.Response(200, json={"hojin-infos": [{"patent": [{"title": "冷却構造", "application_date": "2024-05-01"}, {"title": "制御方法", "application_date": "2022-01-01"}]}]})
        if req.url.path.endswith("/subsidy"):
            return httpx.Response(200, json={"hojin-infos": [{"subsidy": [{"title": "GX技術開発補助", "amount": "120,000,000", "date_of_approval": "2025-06-01", "government_departments": "経済産業省"}]}]})
        return httpx.Response(200, json={"hojin-infos": [{"company_url": "https://www.testkogyo.co.jp/", "employee_number": 5100, "capital_stock": 100000000,
                                                          "date_of_establishment": "1950-04-01", "business_summary": "産業機械の製造販売。", "representative_name": "山田 太郎", "location": "愛知県"}]})
    cl, _ = router(extra)
    r = ci.enrich(c, ["gbizinfo"], client=cl, pause=0)["gbizinfo"]
    assert r["status"] == "ok" and seen["tok"] == "tok"
    p = ci.profile(c["id"])
    assert p["attrs"]["capital"]["value"] == 100000000 and p["attrs"]["patents_count"]["value"] == 2 and p["attrs"]["representative"]["value"] == "山田 太郎"
    assert p["patents"][0]["title"] == "冷却構造" and p["subsidies"][0]["amount"] == 120000000 and "経済産業省" in p["subsidies"][0]["title"]
    assert any(l["kind"] == "official" and l["verified"] for l in p["links"]) and p["description"][0]["source"] == "gbizinfo"
    bad, _ = router(lambda req: httpx.Response(401) if req.url.host == "info.gbiz.go.jp" else None)
    r = ci.enrich(c, ["gbizinfo"], client=bad, pause=0)["gbizinfo"]
    assert r["status"] == "error" and "rejected" in r["detail"]


def _fin_zip() -> bytes:
    hdr = ["要素ID", "項目名", "コンテキストID", "相対年度", "連結・個別", "期間・時点", "ユニットID", "単位", "値"]
    rows = [["jpcrp_cor:NetSalesSummaryOfBusinessResults", "売上高", "CurrentYearDuration", "当期", "連結", "期間", "JPY", "円", "1,200,000,000"],
            ["jpcrp_cor:NetSalesSummaryOfBusinessResults", "売上高", "Prior1YearDuration", "前期", "連結", "期間", "JPY", "円", "1100000000"],
            ["jpcrp_cor:NetSalesSummaryOfBusinessResults", "売上高", "CurrentYearDuration_NonConsolidatedMember", "当期", "個別", "期間", "JPY", "円", "999"],
            ["jppfs_cor:OperatingIncome", "営業利益", "CurrentYearDuration", "当期", "連結", "期間", "JPY", "円", "90000000"],
            ["jpcrp_cor:ProfitLossAttributableToOwnersOfParentSummaryOfBusinessResults", "純利益", "CurrentYearDuration", "当期", "連結", "期間", "JPY", "円", "△5000000"],
            ["jpcrp_cor:NumberOfEmployees", "従業員数", "CurrentYearInstant", "当期末", "連結", "時点", "pure", "人", "5,100"],
            ["jpcrp_cor:TotalAssetsSummaryOfBusinessResults", "総資産", "Prior4YearInstant", "", "連結", "時点", "JPY", "円", "800000000"]]
    txt = "\t".join(f'"{h}"' for h in hdr) + "\n" + "\n".join("\t".join(f'"{x}"' for x in r) for r in rows)
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("XBRL_TO_CSV/jpcrp030000-asr-001.csv", txt.encode("utf-16"))
    return b.getvalue()


def test_edinet_financials_extraction_and_storage():
    f = edinet.extract_financials(_fin_zip(), 2026)
    assert f["revenue"] == {"2026": 1.2e9, "2025": 1.1e9}              # consolidated only; non-consolidated context ignored
    assert f["operating_income"]["2026"] == 9e7 and f["net_income"]["2026"] == -5e6 and f["employees"]["2026"] == 5100 and f["total_assets"]["2022"] == 8e8
    c = make_company()
    assert edinet.store_financials(c["id"], f, "S100TEST") == sum(len(v) for v in f.values())
    p = ci.profile(c["id"])
    assert p["financials"]["revenue"]["2026"] == 1.2e9 and p["financials"]["employees"]["2026"] == 5100
    edinet.store_financials(c["id"], f, "S100TEST")                    # idempotent
    with db.db() as con:
        assert con.execute("SELECT COUNT(*) FROM company_facts WHERE company_id=? AND key='revenue'", (c["id"],)).fetchone()[0] == 2


def test_enrich_survives_a_failing_source_and_records_result():
    c = make_company()

    def extra(req):
        if req.url.host == "query.wikidata.org":
            raise httpx.ConnectError("boom")
    cl, _ = router(extra)
    res = ci.enrich(c, ["wikidata", "news", "stooq"], client=cl, pause=0)
    assert res["wikidata"]["status"] == "error" and "ConnectError" in res["wikidata"]["detail"] and res["news"]["status"] == "ok"
    assert ci.profile(c["id"])["last_refresh"]["wikidata"]["status"] == "error"


def test_manual_links_tombstones_and_validation():
    c = make_company()
    cl, _ = router()
    ci.enrich(c, ["wikidata"], client=cl, pause=0)
    with pytest.raises(ValueError):
        ci.add_manual_link(c["id"], "javascript:alert(1)")
    ci.add_manual_link(c["id"], "https://www.testkogyo.co.jp/ir/", "Our IR", "ir")
    p = ci.profile(c["id"])
    mine = [l for l in p["links"] if l["source"] == "manual"][0]
    assert mine["kind"] == "ir" and mine["verified"] == 1
    auto = [l for l in p["links"] if l["kind"] == "wikidata"][0]
    assert ci.remove_link(c["id"], auto["id"]) and not any(l["kind"] == "wikidata" for l in ci.profile(c["id"])["links"])
    ci.enrich(c, ["wikidata"], client=cl, pause=0)                      # refresh does not resurrect the removed link
    assert not any(l["kind"] == "wikidata" for l in ci.profile(c["id"])["links"])
    assert ci.remove_link(c["id"], mine["id"]) and not ci.remove_link(c["id"], 99999)
    assert not any(l["source"] == "manual" for l in ci.profile(c["id"])["links"])


def test_run_cycle_budget_and_recheck(monkeypatch):
    for i in range(3):
        make_company(f"JP-88{i}", f"88{i}00", f"サイクル{i}株式会社")
    with db.db() as con:
        con.execute("UPDATE companies SET tracked=0 WHERE id NOT LIKE 'JP-88_'")
    monkeypatch.setattr(config, "ENRICH_SOURCES", ["wikidata", "news"])
    cl, _ = router()
    r = ci.run_cycle(per_day=2, client=cl, pause=0)
    assert r["profiles"] == 2 and r["news"] == 3
    r2 = ci.run_cycle(per_day=2, client=cl, pause=0)
    assert r2["profiles"] == 1 and r2["news"] == 0                      # third company still due; the others are fresh
    with db.db() as con:
        con.execute("UPDATE companies SET tracked=1")


def test_api_company_card_enrich_links_and_list(monkeypatch):
    c = make_company("JP-7777", "77770", "エーピーアイ株式会社")
    with TestClient(app) as cl:
        monkeypatch.setattr(ci.netpolicy, "Client", lambda *a, **k: router()[0])
        r = cl.post("/api/companies/JP-7777/enrich", json={"sources": ["wikidata", "news"]})
        assert r.status_code == 200 and r.json()["result"]["wikidata"]["status"] == "ok"
        assert cl.post("/api/companies/JP-7777/enrich", json={"sources": ["nope"]}).status_code == 400
        assert cl.post("/api/companies/NOPE/enrich", json={}).status_code == 404
        d = cl.get("/api/companies/JP-7777").json()
        assert d["profile"]["links"] and d["company"]["website"] == "https://www.testkogyo.co.jp/"
        assert cl.post("/api/companies/JP-7777/links", json={"url": "javascript:alert(1)"}).status_code == 400
        assert cl.post("/api/companies/JP-7777/links", json={"url": "https://example.com/x", "label": "x", "kind": "research"}).status_code == 200
        lid = [l["id"] for l in cl.get("/api/companies/JP-7777").json()["profile"]["links"] if l["source"] == "manual"][0]
        assert cl.delete(f"/api/companies/JP-7777/links/{lid}").status_code == 200 and cl.delete(f"/api/companies/JP-7777/links/{lid}").status_code == 404
        edinet.store_financials("JP-7777", {"revenue": {"2026": 2e9}, "employees": {"2026": 777}}, "S100X")
        row = [x for x in cl.get("/api/companies?q=エーピーアイ").json() if x["id"] == "JP-7777"][0]
        assert row["revenue"] == 2e9 and row["revenue_year"] == "2026" and row["employees"] == 777 and row["n_links"] >= 1 and row["website"]
        st = cl.get("/api/enrich/status").json()
        assert st["companies_with_site"] >= 1 and st["companies_with_financials"] >= 1 and "jobs" in st
        monkeypatch.setattr(config, "EDINET_API_KEY", "")
        assert cl.post("/api/enrich/edinet-backfill", json={}).status_code == 400


def test_jobs_run_once_at_a_time():
    import threading
    gate = threading.Event()
    j = jobs.start("t-job", gate.wait, 5)
    assert j["state"] == "running" and jobs.start("t-job", lambda: 1).get("already_running")
    gate.set()
    for _ in range(50):
        if jobs.status()["t-job"]["state"] != "running":
            break
        import time
        time.sleep(0.05)
    assert jobs.status()["t-job"]["state"] == "done"


def test_refresh_drops_links_a_source_no_longer_reports_but_keeps_manual_and_hidden():
    c = make_company()
    ci.save_links(c["id"], "wikidata", [{"kind": "social", "url": "https://x.com/old", "label": "X", "verified": True},
                                        {"kind": "official", "url": "https://www.testkogyo.co.jp/", "label": "o", "verified": True}])
    ci.add_manual_link(c["id"], "https://example.com/mine", "mine", "other")
    gone = [l for l in ci.profile(c["id"])["links"] if l["url"] == "https://x.com/old"][0]
    ci.remove_link(c["id"], [l for l in ci.profile(c["id"])["links"] if l["kind"] == "official"][0]["id"])       # tombstone
    cl, _ = router()
    ci.enrich(c, ["wikidata"], client=cl, pause=0)                       # fixture reports a different set (no 'old' X account)
    urls = [l["url"] for l in ci.profile(c["id"])["links"]]
    assert "https://x.com/old" not in urls and "https://example.com/mine" in urls
    assert not any(l["kind"] == "official" for l in ci.profile(c["id"])["links"])    # removed by the user: stays removed
    assert gone["id"]
