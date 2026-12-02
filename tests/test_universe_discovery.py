"""Company registry, tracking, discovery collectors, snapshots and prospects - all on fixtures (no network)."""
import io
import json
import zipfile

import httpx
import openpyxl
import pytest
import yaml

from bridge import config, db, discovery, store, universe
from bridge.collectors import edinet, openalex, prior, websearch


@pytest.fixture(scope="module")
def registry(tmp_path_factory):
    d = tmp_path_factory.mktemp("uni")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["日付", "コード", "銘柄名", "市場・商品区分", "33業種コード", "33業種区分", "17業種コード", "17業種区分", "規模コード", "規模区分"])
    ws.append([20251031, 7203, "トヨタ自動車", "プライム（内国株式）", 3050, "輸送用機器", 6, "自動車・輸送機", 1, "TOPIX Core30"])
    ws.append([20251031, 4502, "武田薬品工業", "プライム（内国株式）", 3250, "医薬品", 2, "医薬品", 1, "TOPIX Core30"])
    ws.append([20251031, 1111, "テスト小型", "グロース（内国株式）", 3050, "輸送用機器", 6, "自動車・輸送機", 7, "-"])
    ws.append([20251031, 1306, "TOPIX連動型ETF", "ETF・ETN", "-", "-", "-", "-", "-", "-"])
    jpx = d / "data_j.xlsx"
    wb.save(jpx)
    lines = ["ダウンロード実行日,2025年11月14日,件数,3", "ＥＤＩＮＥＴコード,提出者種別,上場区分,連結の有無,資本金,決算日,提出者名,提出者名（英字）,提出者名（ヨミ）,所在地,提出者業種,証券コード,提出者法人番号",
             "E02144,内国法人・組合,上場,有,635401,3月31日,トヨタ自動車株式会社,TOYOTA MOTOR CORPORATION,トヨタジドウシャ,愛知県豊田市,輸送用機器,72030,1180301018771",
             "E00001,内国法人・組合,非上場,無,100,3月31日,非上場社,UNLISTED,ヒジョウジョウ,東京,サービス業,,"]
    zp = d / "Edinetcode.zip"
    with zipfile.ZipFile(zp, "w") as z:
        z.writestr("EdinetcodeDlInfo.csv", "\n".join(lines).encode("cp932"))
    return jpx, zp


def test_norm_name():
    assert universe.norm_name("トヨタ自動車株式会社") == universe.norm_name("トヨタ自動車")
    assert universe.norm_name("TOYOTA MOTOR CORPORATION") == "toyotamotor"


def test_parse_and_load(registry):
    jpx, zp = registry
    rows = universe.parse_jpx(jpx)
    assert {r["sec_code"] for r in rows} == {"7203", "4502", "1111"}  # ETF row dropped
    assert universe.upsert_jpx(rows, "fixture") == 3
    ed = universe.parse_edinet_codelist(zp)
    assert len(ed) == 2 and ed[0]["edinet_code"] == "E02144" and ed[0]["sec_code5"] == "72030"
    res = universe.enrich_edinet(ed, "fixture")
    assert res["matched"] == 1
    with db.db() as con:
        r = con.execute("SELECT name_en, edinet_code, capital_jpy, corp_number FROM companies WHERE id='JP-7203'").fetchone()
    assert r["name_en"].startswith("TOYOTA") and r["edinet_code"] == "E02144" and r["capital_jpy"] == 635401.0e6 and r["corp_number"]


def test_tracking_rules(registry, tmp_path):
    cfg = tmp_path / "u.yaml"
    cfg.write_text(yaml.safe_dump({"track": {"markets": ["プライム"], "industries33": ["輸送用機器", "医薬品"], "size_classes": [], "max_companies": 1, "include": [], "exclude": []}}, allow_unicode=True))
    res = universe.apply_tracking(cfg)
    assert res["tracked"] == 1  # cap=1, Core30 ties broken by securities code
    cfg.write_text(yaml.safe_dump({"track": {"markets": ["プライム"], "industries33": ["輸送用機器", "医薬品"], "max_companies": 0, "include": [], "exclude": ["4502"]}}, allow_unicode=True))
    assert universe.apply_tracking(cfg)["tracked"] == 1  # growth-market 1111 and excluded 4502 stay out
    cfg.write_text(yaml.safe_dump({"track": {"markets": ["プライム"], "industries33": ["輸送用機器", "医薬品"], "max_companies": 0, "include": ["1111"]}}, allow_unicode=True))
    assert universe.apply_tracking(cfg)["tracked"] == 3  # forced include


def test_prior_is_synthesized_and_flagged(registry):
    universe.apply_tracking()  # default rules; Toyota (輸送用機器, プライム) tracked
    comp = _company("JP-7203")
    assert prior.add_prior(comp) == 1 and prior.add_prior(comp) == 0  # idempotent
    with db.db() as con:
        n = con.execute("SELECT * FROM needs WHERE company_id='JP-7203' AND kind='prior'").fetchone()
    assert n["synthetic"] == 1 and n["grade"] == "E" and "仮説" in n["text"]
    assert "cfd_external_aero" in json.loads(n["archetypes_json"])


def _company(cid):
    with db.db() as con:
        return db.rows(con, "SELECT * FROM companies WHERE id=?", (cid,))[0]


def test_web_discovery_filters_and_budget(registry):
    comp = _company("JP-7203")
    hits = [{"title": "トヨタ自動車 空力シミュレーション 大規模 解析 課題", "url": "https://example.co.jp/a", "snippet": "トヨタ自動車は車両空力の大規模非定常CFD解析の高速化を課題としている", "date": "2025-10-01"},
            {"title": "無関係な記事", "url": "https://example.co.jp/b", "snippet": "他社の話", "date": ""},
            {"title": "トヨタ自動車 動画", "url": "https://www.youtube.com/watch?v=1", "snippet": "トヨタ自動車", "date": ""}]
    r = websearch.discover(comp, max_queries=2, search_fn=lambda q: hits)
    assert r["queries"] == 2 and r["new"] == 1  # second query dedups; irrelevant + excluded-domain dropped
    with db.db() as con:
        n = con.execute("SELECT * FROM needs WHERE kind='web' AND company_id='JP-7203'").fetchone()
        assert n["grade"] == "D" and n["synthetic"] == 0 and json.loads(n["provenance_json"])["template"] == "rd_challenge"
        assert con.execute("SELECT COUNT(*) FROM search_log").fetchone()[0] >= 2


def test_openalex_company_publications(registry, monkeypatch):
    monkeypatch.setattr(config, "OPENALEX_API_KEY", "k")

    def handler(req: httpx.Request):
        assert "api_key=k" in str(req.url)
        if req.url.path.endswith("/institutions"):
            return httpx.Response(200, json={"results": [{"id": "https://openalex.org/I999", "country_code": "US", "type": "company"},
                                                         {"id": "https://openalex.org/I123", "country_code": "JP", "type": "company"}]})
        assert "authorships.institutions.id:I123" in req.url.params["filter"]  # by ID, never by name
        return httpx.Response(200, json={"results": [{"id": "https://openalex.org/W1", "title": "Deep surrogate for vehicle aerodynamics", "publication_date": "2025-06-01",
                                                      "doi": "https://doi.org/10.1/x", "type": "article",
                                                      "abstract_inverted_index": {"We": [0], "build": [1], "an": [2], "AI": [3], "surrogate": [4], "model": [5]}}]})
    c = httpx.Client(transport=httpx.MockTransport(handler))
    comp = _company("JP-7203")
    r = openalex.discover(comp, client=c)
    assert r["new"] == 1
    assert _company("JP-7203")["openalex_id"] == "I123"
    with db.db() as con:
        n = con.execute("SELECT text, grade, kind FROM needs WHERE source_key='openalex:W1'").fetchone()
    assert n["text"].startswith("We build an AI surrogate") and n["grade"] == "C" and n["kind"] == "publication"


def _edinet_zip():
    tsv = ("要素ID\t項目名\t相対年度\t値\n"
           "jpcrp_cor:BusinessPolicyBusinessEnvironmentIssuesToAddressEtcTextBlock\t課題\t当期\t<p>電動化に伴う&nbsp;開発期間の短縮が課題</p>\n"
           "jpcrp_cor:ResearchAndDevelopmentActivitiesTextBlock\t研究開発\t当期\t<p>空力・熱の連成シミュレーションを推進</p>\n"
           "jpcrp_cor:ResearchAndDevelopmentExpensesResearchAndDevelopmentActivities\tR&D\t当期\t1,234,000,000,000\n")
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("XBRL_TO_CSV/jpcrp030000-asr.csv", tsv.encode("utf-16"))
    return b.getvalue()


def test_edinet_sections():
    s = edinet.extract_sections(_edinet_zip())
    assert "開発期間の短縮" in s["issues"] and "連成" in s["rd"] and s["rd_expense_yen"] == 1.234e12


def test_snapshots_and_prospects(registry):
    with db.db() as con:
        store.add_need(con, source="edinet", kind="edinet_issues", company="トヨタ自動車", company_id="JP-7203", sector="輸送用機器",
                       title="トヨタ 対処すべき課題", text="車両空力の大規模非定常CFD解析と風洞試験の代替によって開発期間を短縮する", rd_spend_jpy_m=1_234_000,
                       source_key="t:edinet:1", published="2025-06-20")
    s1 = discovery.snapshot("JP-7203", "2025-11-01")
    s2 = discovery.snapshot("JP-7203", "2025-12-01")
    assert s1["n_real"] >= 2 and s1["best_grade"] == "B"
    with db.db() as con:
        assert con.execute("SELECT COUNT(*) FROM company_profiles WHERE company_id='JP-7203'").fetchone()[0] == 2
    pr = discovery.prospects(10)
    top = next(p for p in pr if p["company_id"] == "JP-7203")
    assert top["best_grade"] == "B" and not top["hypothesis_only"] and "Complex Phenomena" in top["top_team"]
    assert top["trend"]["since"] == "2025-11-01"
    d = discovery.company_detail("JP-7203")
    assert d["profiles"] and d["needs"] and d["company"]["name_en"].startswith("TOYOTA")


def test_run_cycle_rechecks_only_when_due(registry):
    universe.apply_tracking()
    r1 = discovery.run_cycle(sources=["prior"], per_day=50)
    assert r1["prior"]["companies"] >= 1
    r2 = discovery.run_cycle(sources=["prior"], per_day=50)
    assert r2["prior"]["companies"] == 0  # all checked within DISCOVERY_RECHECK_DAYS
    r3 = discovery.run_cycle(sources=["web"], per_day=5)
    assert "SEARCH_PROVIDER" in r3["web"]["errors"][0]  # unconfigured provider is reported, not crashed


def test_api_endpoints(registry):
    from fastapi.testclient import TestClient
    from bridge.api import app
    with TestClient(app) as c:
        st = c.get("/api/universe/status").json()
        assert st["registry"] >= 3 and st["tracked"] >= 1
        assert c.get("/api/companies", params={"q": "トヨタ"}).json()[0]["sec_code"] == "7203"
        assert c.get("/api/companies/JP-7203").json()["company"]["name_ja"].startswith("トヨタ")
        assert c.get("/api/prospects").status_code == 200
        assert c.post("/api/discovery/run", json={"sources": ["prior"]}).status_code == 200
        assert c.post("/api/ingest/edinet", json={}).status_code == 400  # no key configured
