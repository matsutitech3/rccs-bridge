import json
import zipfile
import io

import pytest

from bridge import archetypes, db, matcher, replay, store
from bridge.collectors import arxiv, edinet
from bridge.textutil import tokens, BM25

# synthetic need title -> the team that should be in the top 3 (these encode the intent of the demo data)
EXPECT = {
    "Reduce wind-tunnel dependence for full-vehicle aerodynamics": "tsubokura-cpus",
    "Binding free-energy prediction for lead optimisation": "sugita-cb",
    "Localised heavy-rain nowcasting for loss prevention": "miyoshi-da",
    "Hourly wind and solar generation forecast at plant scale": "tomita-ccs",
    "Large electronic-structure calculations bounded by diagonalisation": "imamura-lpnct",
    "Cheaper inference for large language models on CPU infrastructure": "wahib-hpais",
    "Low-latency FPGA processing for signal decoding": "sano-prt",
    "Predict application performance before buying the next HPC cluster": "domke-sprt",
    "Urban flood and earthquake simulation for district-scale risk maps": "tomita-ccs",
    "Real-time decoder for surface-code error correction": "sano-prt",
    "Keep FP64 legacy solver fast on FP64-poor GPU systems": "imamura-lpnct",
}


def test_tokens_bilingual():
    t = tokens("風洞試験 aerodynamic CFD")
    assert "風洞" in t and "洞試" in t and "aerodynamic" in t and "cfd" in t


def test_bm25_prefers_relevant():
    bm = BM25(["unsteady vehicle aerodynamics", "protein folding molecular dynamics"])
    s = bm.scores("vehicle drag aerodynamics")
    assert s[0] > s[1]


def test_archetype_tagging_both_languages():
    a = archetypes.tag("ゲリラ豪雨のナウキャストをレーダデータ同化で")
    assert "weather_nowcast" in a and "data_assimilation" in a
    assert "cfd_external_aero" in archetypes.tag("full vehicle aerodynamics with CFD")
    assert "les_turbulence" not in archetypes.tag("the files are stored")  # 'les' must not match inside words


def test_seed_is_idempotent_and_keeps_approval():
    store.approve("tsubokura-vehicle-aero", "tester")
    r = store.seed()  # not forced -> must not overwrite
    assert r["capabilities"] == 0
    with db.db() as con:
        st = con.execute("SELECT status FROM capabilities WHERE id='tsubokura-vehicle-aero'").fetchone()[0]
    assert st == "approved"
    with db.db() as con:  # restore for other tests
        con.execute("UPDATE capabilities SET status='draft', approved_by=NULL, last_verified=NULL WHERE id='tsubokura-vehicle-aero'")


def test_synthetic_needs_hit_expected_team_in_top3():
    with db.db() as con:
        needs = {n["title"]: n["id"] for n in store.load_needs(con)}
    misses = []
    for title, team in EXPECT.items():
        res = matcher.run_match(need_id=needs[title], k=3)
        if team not in [r["team_id"] for r in res["ranking"]]:
            misses.append((title, team, [r["team_id"] for r in res["ranking"]]))
    assert not misses, misses


def test_composition_adds_partner_for_cross_domain_need():
    res = matcher.run_match(need_text="Vehicle unsteady aerodynamics CFD together with weather data assimilation ensemble forecasting", k=5)
    teams = {t["team_id"] for t in res["composition"]["teams"]}
    assert {"tsubokura-cpus", "miyoshi-da"} <= teams
    assert res["composition"]["coverage"] > 0.9


def test_gate_fails_on_unrelated_need():
    res = matcher.run_match(need_text="We sell artisanal bread and need a better oven schedule.", k=3)
    assert res["priority"] == 0 and "Gate" in res["quadrant"]


def test_scores_in_range_and_deterministic():
    a = matcher.run_match(need_text="High-resolution heavy rain nowcasting with radar data assimilation", k=3)
    b = matcher.run_match(need_text="High-resolution heavy rain nowcasting with radar data assimilation", k=3)
    assert a["scores"] == b["scores"] and a["priority"] == b["priority"]
    for k in ("S", "I", "F", "St"):
        assert 0 <= a["scores"][k] <= 100


def test_approved_fresh_beats_stale():
    c = {"status": "approved", "last_verified": "2020-01-01"}
    assert matcher._freshness(c) < 0.5
    from datetime import date
    c2 = {"status": "approved", "last_verified": date.today().isoformat()}
    assert matcher._freshness(c2) == 1.0


def test_replay_example_runs():
    r = replay.evaluate("data/replay_example.yaml")
    assert r["n"] == 3 and r["system"]["hit@3"] == 1.0


def test_add_need_dedup_and_validation():
    with db.db() as con:
        a = store.add_need(con, title="T", text="plasma etching simulation", company="X")
        b = store.add_need(con, title="T", text="plasma etching simulation", company="X")
    assert a and b is None
    with pytest.raises(ValueError):
        with db.db() as con:
            store.add_need(con)


def test_edinet_parse_utf16_tsv():
    header = ["要素ID", "項目名", "コンテキストID", "相対年度", "連結・個別", "期間・時点", "ユーザー定義", "単位ID", "単位", "値"]
    rows = [header,
            ["jpcrp_cor:NumberOfEmployees", "従業員数", "x", "当期", "", "", "", "", "", "100"],
            ["jpcrp_cor:ResearchAndDevelopmentActivitiesTextBlock", "研究開発活動", "x", "当期", "", "", "", "", "",
             "<p>当社は&nbsp;電動車向けの<b>空力</b>シミュレーションを推進</p>"]]
    tsv = "\n".join("\t".join(r) for r in rows)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("XBRL_TO_CSV/jpcrp030000-asr.csv", tsv.encode("utf-16"))
    assert edinet.extract_rd_text(buf.getvalue()) == "当社は 電動車向けの 空力 シミュレーションを推進"


def test_arxiv_parse_atom():
    xml = """<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
    <entry><id>http://arxiv.org/abs/2601.00001v1</id><published>2026-01-02T00:00:00Z</published><title>  A  study
      of eigensolvers </title><author><name>T. Imamura</name><arxiv:affiliation>RIKEN R-CCS</arxiv:affiliation></author></entry>
    <entry><id>http://arxiv.org/abs/2601.00002v1</id><published>2026-01-03T00:00:00Z</published><title>Other</title><author><name>A. B</name></author></entry></feed>"""
    es = arxiv.parse_atom(xml)
    assert es[0]["title"] == "A study of eigensolvers" and es[0]["confidence"] == "medium" and es[1]["confidence"] == "low"
    assert arxiv.pi_key("Toshiyuki Imamura") == "Imamura_T"
