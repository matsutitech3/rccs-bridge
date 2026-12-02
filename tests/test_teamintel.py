"""Team intelligence: web pages, arXiv, OpenAlex, DBLP, Scholar exports, merging, proposals - on fixtures (no network)."""
import json

import httpx
import pytest

from bridge import config, db, matcher, store, teamintel
from bridge.collectors import arxiv, scholarly, teampages

T = "tsubokura-cpus"
ATOM = """<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
<entry><id>http://arxiv.org/abs/2601.00001v1</id><published>2026-01-05T00:00:00Z</published><title>Hybrid quantum circuit simulation
 on Fugaku</title><summary>We simulate quantum circuits with tensor networks at scale.</summary>
<author><name>M. Tsubokura</name><arxiv:affiliation>RIKEN Center for Computational Science</arxiv:affiliation></author></entry></feed>"""


def _count(con, where="1=1", args=()):
    return con.execute(f"SELECT COUNT(*) FROM evidence WHERE {where}", args).fetchone()[0]


def test_merge_across_sources_and_confidence():
    with db.db() as con:
        assert teamintel.add_evidence(con, T, source="arxiv", kind="paper", title="Unsteady Aerodynamics of a Full Vehicle: LES on Fugaku", confidence="low")
        # same paper from another source: merged, not duplicated; abstract and higher confidence adopted
        assert not teamintel.add_evidence(con, T, source="openalex", kind="paper", title="Unsteady aerodynamics of a full vehicle - LES on Fugaku!",
                                          abstract="Wind tunnel replacement.", venue="SC", confidence="high")
        r = con.execute("SELECT * FROM evidence WHERE team_id=? AND title_norm=?", (T, teamintel.title_norm("Unsteady aerodynamics of a full vehicle LES on Fugaku"))).fetchone()
    assert json.loads(r["sources_json"]) == ["arxiv", "openalex"] and r["confidence"] == "high" and r["abstract"] and r["venue"] == "SC"


def test_arxiv_team_ingest_with_abstract():
    def h(req):
        assert req.url.params["search_query"].startswith('au:"Makoto Tsubokura"')  # full-name phrase, not the Surname_I key
        return httpx.Response(200, text=ATOM)
    r = arxiv.ingest_team(T, client=httpx.Client(transport=httpx.MockTransport(h)))
    assert r["new"] == 1
    with db.db() as con:
        e = con.execute("SELECT * FROM evidence WHERE url LIKE '%2601.00001%'").fetchone()
    assert e["confidence"] == "medium" and "tensor networks" in e["abstract"] and "quantum_circuit_sim" in json.loads(e["archetypes_json"])


def test_openalex_author_resolution_is_unverified_until_confirmed(monkeypatch):
    monkeypatch.setattr(config, "OPENALEX_API_KEY", "k")
    calls = []

    def h(req):
        calls.append(req.url.path)
        if req.url.path.endswith("/authors"):
            return httpx.Response(200, json={"results": [
                {"id": "https://openalex.org/A1", "display_name": "Other Person", "last_known_institutions": [{"display_name": "Some Univ"}], "works_count": 5},
                {"id": "https://openalex.org/A2", "display_name": "Makoto Tsubokura", "last_known_institutions": [{"display_name": "RIKEN"}], "works_count": 120}]})
        assert "authorships.author.id:A2" in req.url.params["filter"]
        return httpx.Response(200, json={"results": [{"id": "https://openalex.org/W9", "title": "Coupled thermal-flow simulation of EV battery packs", "publication_date": "2025-09-01",
                                                      "doi": "https://doi.org/10.1/ev", "primary_location": {"source": {"display_name": "J. Comput. Phys."}},
                                                      "authorships": [{"author": {"display_name": "Makoto Tsubokura"}}], "abstract_inverted_index": {"Battery": [0], "cooling": [1]}}]})
    c = httpx.Client(transport=httpx.MockTransport(h))
    r = scholarly.ingest_openalex(T, client=c)
    assert r["new"] == 1 and r["author"] == "A2" and r["verified"] is False
    with db.db() as con:
        e = con.execute("SELECT confidence, venue FROM evidence WHERE title LIKE 'Coupled thermal-flow%'").fetchone()
        assert e["confidence"] == "medium" and e["venue"] == "J. Comput. Phys."
        con.execute("UPDATE team_sources SET verified=1 WHERE team_id=? AND kind='openalex_author'", (T,))
    r2 = scholarly.ingest_openalex(T, client=c)  # same paper again: merged, confidence raised by verification
    assert r2["new"] == 0 and r2["verified"] is True
    with db.db() as con:
        assert con.execute("SELECT confidence FROM evidence WHERE title LIKE 'Coupled thermal-flow%'").fetchone()[0] == "high"


def test_dblp_and_scholar_exports(tmp_path):
    xml = """<dblpperson><r><inproceedings key="conf/sc/X25"><author>Makoto Tsubokura</author><title>GPU-free CFD on A64FX.</title><year>2025</year><booktitle>SC</booktitle><ee>https://doi.org/10.1/sc</ee></inproceedings></r></dblpperson>"""
    items = scholarly.parse_dblp_person(xml)
    assert items[0]["title"] == "GPU-free CFD on A64FX" and items[0]["venue"] == "SC"
    csv_text = 'Authors,Title,Publication,Volume,Number,Pages,Year,Publisher\n"M Tsubokura, R Bale",Droplet dispersion in restaurants,Phys Fluids,33,,,2021,AIP\n'
    f = tmp_path / "scholar.csv"
    f.write_text(csv_text, encoding="utf-8")
    assert scholarly.import_scholar_file(T, str(f)) == 1
    bib = '@article{k1,\n  title={Mesh generation for {Cartesian} grids},\n  author={Tsubokura, Makoto and Onishi, Keiji},\n  journal={CAF},\n  year={2019}\n}\n'
    b = tmp_path / "s.bib"
    b.write_text(bib, encoding="utf-8")
    assert scholarly.parse_bibtex(bib)[0]["authors"] == ["Tsubokura, Makoto", "Onishi, Keiji"]
    assert scholarly.import_scholar_file(T, str(b)) == 1
    with db.db() as con:
        assert con.execute("SELECT confidence FROM evidence WHERE title LIKE 'Droplet dispersion%'").fetchone()[0] == "high"


def test_serpapi_requires_key_and_profile():
    assert "SERPAPI_KEY" in scholarly.ingest_serpapi(T).get("note", "") or scholarly.ingest_serpapi(T).get("note")


def test_team_page_snapshots_change_tracked():
    html1 = "<html><body><nav>x</nav><h1>Team</h1><p>Team Principal Makoto TSUBOKURA</p>" + "<p>We develop unified simulation CUBE for coupled phenomena. </p>" * 12 + "</body></html>"
    url = "https://www.r-ccs.riken.jp/en/research/labs/cpusrt/index.html"
    assert teampages.snapshot_page(T, url, html1) is True
    assert teampages.snapshot_page(T, url, html1) is False  # unchanged
    assert teampages.snapshot_page(T, url, html1.replace("CUBE", "CUBE and AI surrogates")) is True
    assert teampages.principal_of(teampages.page_text(html1)) == "Makoto Tsubokura"
    with db.db() as con:
        assert _count(con, "kind='team_page' AND team_id=?", (T,)) == 2


def test_labs_index_discovery():
    html = ('<a href="/en/research/labs/prt/index.html">Processor Research Team</a><a href="/en/research/labs/cpusrt/index.html">Complex Phenomena Unified Simulation Research Team</a>'
            '<a href="/en/research/labs/dmsrt/index.html">Digital Materials Science Research Team</a><a href="/en/research/labs/past/">Past</a>')
    labs = teampages.discover_labs(html=html)
    assert [l["abbr"] for l in labs] == ["prt", "cpusrt", "dmsrt"]
    reg = {l["abbr"]: l["registered"] for l in labs}
    assert reg == {"prt": True, "cpusrt": True, "dmsrt": False}  # dmsrt has no card yet -> flagged NEW


def test_snapshot_proposals_and_pi_decision():
    with db.db() as con:  # two recent medium/high items about an archetype no Tsubokura card lists (quantum circuit simulation) already exist from the arXiv test
        teamintel.add_evidence(con, T, source="openalex", kind="paper", title="Tensor-network quantum circuit simulation for CFD kernels", date_="2025-11-02",
                               abstract="quantum circuit simulation with tensor networks", confidence="high")
    snap = teamintel.snapshot_team(T)
    assert snap["n_recent"] >= 2 and "quantum_circuit_sim" in snap["recent_archetypes"]
    assert teamintel.propose(T) >= 1
    props = teamintel.list_proposals(T)
    add = next(p for p in props if p["kind"] == "add_archetype" and p["payload"]["archetype"] == "quantum_circuit_sim")
    assert add["evidence"] and add["status"] == "pending"
    store.approve("tsubokura-vehicle-aero", "PI")
    assert teamintel.propose(T) == 0  # idempotent: nothing new on a second pass
    with pytest.raises(ValueError):
        teamintel.decide(add["id"], True, "")
    teamintel.decide(add["id"], True, "M. Tsubokura")
    with db.db() as con:
        cap = con.execute("SELECT archetypes_json, status FROM capabilities WHERE id=?", (add["capability_id"],)).fetchone()
    assert "quantum_circuit_sim" in json.loads(cap["archetypes_json"]) and cap["status"] == "draft"  # edit returns the card to draft
    teamintel.propose(T)
    assert not [p for p in teamintel.list_proposals(T) if p["payload"].get("archetype") == "quantum_circuit_sim" and p["kind"] == "add_archetype"]


def test_recent_work_in_match_result():
    r = matcher.run_match(need_text="Full-vehicle unsteady aerodynamics LES wind tunnel replacement with tensor network quantum circuit kernels", k=3)
    lead = r["composition"]["teams"][0]
    assert lead["team_id"] == T and isinstance(lead["recent_work"], list) and lead["recent_work"]


def test_runner_isolates_failures(monkeypatch):
    def boom(tid):
        raise RuntimeError("network down")
    monkeypatch.setattr(teampages, "ingest_team", boom)
    monkeypatch.setattr(config, "OPENALEX_API_KEY", "")
    out = teamintel.run(sources=["pages", "openalex"], team_ids=[T], force=True)
    assert out["pages"]["errors"] and "network down" in out["pages"]["errors"][0]
    assert "OPENALEX_API_KEY" in out["openalex"]["notes"][0]
    with db.db() as con:
        assert con.execute("SELECT status FROM team_checks WHERE team_id=? AND source='pages'", (T,)).fetchone()[0] == "error"


def test_team_api():
    from fastapi.testclient import TestClient
    from bridge.api import app
    with TestClient(app) as c:
        ov = c.get(f"/api/teams/{T}/overview").json()
        assert ov["evidence"] and ov["profiles"] and ov["sources"]
        assert c.post(f"/api/teams/{T}/import-scholar", json={"csv": "Title,Year\nA brand new paper on turbulence LES,2025\n"}).json()["new"] == 1
        assert c.post(f"/api/teams/{T}/sources", json={"kind": "dblp_pid", "ref": "99/9999"}).status_code == 200
        assert c.post(f"/api/teams/{T}/sources", json={"kind": "bogus", "ref": "x"}).status_code == 400
        assert c.get("/api/proposals", params={"team": T}).status_code == 200
        assert c.post("/api/proposals/99999/decide", json={"accept": True, "by": "x"}).status_code == 404


def test_arxiv_query_uses_full_names():
    assert arxiv.author_query("Jens Domke", ["Jens Domke", "坪倉 誠", "J. Domke"]) == 'au:"Jens Domke" OR au:"J. Domke"'


def test_semantic_scholar_resolution_and_papers():
    def h(req):
        if req.url.path.endswith("/author/search"):
            assert req.url.params["query"] == "Jens Domke"
            return httpx.Response(200, json={"data": [{"authorId": "2300557", "name": "Jens Domke", "affiliations": [], "paperCount": 79}]})
        assert "/author/2300557/papers" in req.url.path
        return httpx.Response(200, json={"data": [{"title": "High-performance in-situ ML inference with dalotia", "year": 2026, "venue": "SCA/HPC Asia", "publicationDate": "2026-01-26",
                                                   "abstract": "A tensor loader API for science codes.", "externalIds": {"DOI": "10.1145/3773656.3773664"}}]})
    c = httpx.Client(transport=httpx.MockTransport(h))
    r = scholarly.ingest_s2("domke-sprt", client=c)
    assert r["new"] == 1 and r["basis"] == "only" and "not yet confirmed" in r["note"]
    with db.db() as con:
        e = con.execute("SELECT confidence, doi, url FROM evidence WHERE team_id='domke-sprt' AND title LIKE 'High-performance in-situ%'").fetchone()
        src = con.execute("SELECT verified FROM team_sources WHERE team_id='domke-sprt' AND kind='s2_author'").fetchone()
    assert e["confidence"] == "medium" and e["doi"].startswith("10.1145") and src["verified"] == 0
    assert scholarly.pick_s2_author([{"authorId": "1", "paperCount": 5}, {"authorId": "2", "paperCount": 50}])[1] == "ambiguous"
    assert scholarly.pick_s2_author([{"authorId": "1", "affiliations": ["RIKEN Center"]}, {"authorId": "2", "paperCount": 50}])[0]["authorId"] == "1"
    rl = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(429)))
    assert "429" in scholarly.ingest_s2("sano-prt", client=rl)["errors"][0]


def test_crossref_requires_riken_affiliation():
    items = [{"title": ["Scientific Benchmarking"], "author": [{"given": "Jens", "family": "Domke", "affiliation": [{"name": "RIKEN R-CCS"}]}], "issued": {"date-parts": [[2025, 3, 10]]}, "DOI": "10.1/sb", "container-title": ["ASEAN School"]},
             {"title": ["Another Domke paper"], "author": [{"given": "J", "family": "Domke", "affiliation": [{"name": "Some University"}]}], "issued": {"date-parts": [[2020]]}, "DOI": "10.1/x"}]
    kept = scholarly.parse_crossref(items, "Jens", "Domke")
    assert [k["title"] for k in kept] == ["Scientific Benchmarking"] and kept[0]["date"] == "2025-03-10"
    c = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"message": {"items": items}})))
    r = scholarly.ingest_crossref("domke-sprt", client=c)
    assert r["new"] == 1 and r["kept"] == 1


def test_dblp_bot_check_is_reported_not_silent():
    with db.db() as con:
        con.execute("INSERT OR REPLACE INTO team_sources(team_id,kind,ref,verified,note,created_at) VALUES('imamura-lpnct','dblp_pid','00/0000',0,'t',0)")
    c = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, text="<html><title>Making sure you're not a bot!</title></html>")))
    assert "bot-check" in scholarly.ingest_dblp("imamura-lpnct", client=c)["note"]


def test_backfill_old_v02_rows_and_merge():
    with db.db() as con:  # a v0.2-style arXiv row: no title_norm/sources/archetypes, kind 'arxiv'
        con.execute("INSERT INTO evidence(team_id,kind,title,url,date,authors_json,confidence,created_at) VALUES('sano-prt','arxiv','Streaming dataflow FPGA accelerators for stencil CFD','http://arxiv.org/abs/9999.00001','2024-05-01','[]','low',0)")
    assert teamintel.backfill_evidence() >= 1
    with db.db() as con:
        r = con.execute("SELECT kind, title_norm, sources_json FROM evidence WHERE url='http://arxiv.org/abs/9999.00001'").fetchone()
        assert r["kind"] == "paper" and r["title_norm"] and json.loads(r["sources_json"]) == ["arxiv"]
        assert not teamintel.add_evidence(con, "sano-prt", source="s2", kind="paper", title="Streaming Dataflow FPGA Accelerators for Stencil CFD", abstract="FPGA acceleration of stencil kernels", confidence="medium")
        m = con.execute("SELECT confidence, sources_json, abstract FROM evidence WHERE url='http://arxiv.org/abs/9999.00001'").fetchone()
    assert m["confidence"] == "medium" and json.loads(m["sources_json"]) == ["arxiv", "s2"] and m["abstract"]


def test_add_evidence_survives_concurrent_insert(monkeypatch):
    real = teamintel._insert_evidence
    state = {"n": 0}

    def racing(con, team_id, kind, title, *a, **k):  # another writer inserts the same paper just before ours
        if state["n"] == 0:
            state["n"] = 1
            real(con, team_id, kind, title, "urn:other:1", "", [], "low", "", "", "", "arxiv", [], teamintel.title_norm(title))
        return real(con, team_id, kind, title, *a, **k)
    monkeypatch.setattr(teamintel, "_insert_evidence", racing)
    with db.db() as con:
        assert teamintel.add_evidence(con, "sano-prt", source="s2", kind="paper", title="A Racy Unique Title About Stencil FPGAs", confidence="medium") is False
        r = con.execute("SELECT COUNT(*) c, MAX(sources_json) s FROM evidence WHERE title_norm=?", (teamintel.title_norm("A Racy Unique Title About Stencil FPGAs"),)).fetchone()
    assert r["c"] == 1 and "s2" in r["s"]
