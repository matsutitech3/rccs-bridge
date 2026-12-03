"""FastAPI app: REST + single-page UI + MCP over HTTP (POST /mcp)."""
import json
import time
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from . import (__version__, activity, aiproviders, archetypes, config, db, discovery, jobs, llm, matcher, matchmaker, mcp_core, netpolicy, org, scheduler, search, settings, store,
               teamintel, universe)

STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(app):
    db.init()
    store.seed()
    settings.apply()
    try:
        activity.reset_stale("api")
        activity.prune()
    except Exception:
        pass
    yield


app = FastAPI(title="R-CCS Bridge (strawman)", version=__version__, lifespan=lifespan)


app.mount("/static", StaticFiles(directory=STATIC), name="static")
MANUAL = Path(__file__).resolve().parent.parent / "docs" / "MANUAL.md"


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/manual")
def manual():
    if not MANUAL.exists():
        raise HTTPException(404, "manual not found")
    return PlainTextResponse(MANUAL.read_text(encoding="utf-8"), media_type="text/markdown; charset=utf-8")


@app.get("/api/archetypes")
def archetype_list():
    return [{"id": a["id"], "name_en": a.get("name_en", a["id"]), "name_ja": a.get("name_ja", "")} for a in archetypes.load().values()]


# ---- settings (keys and options editable in the UI) -------------------------------------------------
@app.get("/api/settings")
def get_settings():
    return settings.view()


@app.post("/api/settings")
def save_settings(body: dict = Body(...)):
    try:
        return settings.save(body.get("values") or {})
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/settings/test")
def test_setting(body: dict = Body(...)):
    return settings.test(body.get("key", ""), value=body.get("value"))


# ---- external AI providers ----------------------------------------------------------------------------
@app.get("/api/ai/providers")
def ai_providers():
    return {"providers": aiproviders.list_public(), "presets": aiproviders.PRESETS, **aiproviders.routing()}


@app.post("/api/ai/providers")
def ai_provider_save(body: dict = Body(...)):
    try:
        p = aiproviders.upsert(body)
        if not p["model"] and body.get("autofill", True):  # no model given: take it from the provider's own list when it offers one
            p = aiproviders.autofill_model(p["id"])
        return p
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/ai/providers/{pid}")
def ai_provider_delete(pid: str):
    if not aiproviders.delete(pid):
        raise HTTPException(404, "provider not found")
    return {"ok": True}


@app.post("/api/ai/providers/{pid}/test")
def ai_provider_test(pid: str):
    return aiproviders.test(pid)


@app.get("/api/ai/providers/{pid}/models")
def ai_provider_models(pid: str, refresh: bool = False):
    return aiproviders.models(pid, refresh=refresh)


@app.post("/api/ai/models")
def ai_models_draft(body: dict = Body(...)):
    return aiproviders.models_draft(body)


@app.post("/api/ai/routing")
def ai_route(body: dict = Body(...)):
    try:
        aiproviders.set_route(body.get("task", ""), body.get("provider_id") or None)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return aiproviders.routing()


@app.post("/api/ai/ask")
def ai_ask(body: dict = Body(...)):
    prompt = (body.get("prompt") or "").strip()
    ids = body.get("providers") or []
    if not prompt or not ids:
        raise HTTPException(400, "prompt and at least one provider are required")
    return {"results": aiproviders.ask(prompt, ids, system=body.get("system", ""), max_tokens=body.get("max_tokens"),
                                         models=body.get("models") or {})}


@app.get("/api/health")
def health():
    with db.db() as con:
        n = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("teams", "capabilities", "needs", "evidence", "matches")}
        approved = con.execute("SELECT COUNT(*) FROM capabilities WHERE status='approved'").fetchone()[0]
    return {"ok": True, "version": __version__, "counts": n, "approved_capabilities": approved,
            "llm": {"provider": config.LLM_PROVIDER, "available": llm.available(), "model": llm.effective_model() or None, "base_url": llm.base_url() or None,
                    "env": llm.describe(None), "tasks": {t: llm.describe(t) for t in aiproviders.TASKS}, "match": llm.describe("match_plan"),
                    "any_available": any(llm.available(t) for t in aiproviders.TASKS)},
            "edinet_key_set": bool(config.EDINET_API_KEY), "openalex_key_set": bool(config.OPENALEX_API_KEY),
            "ai_providers": len([p for p in aiproviders.list_public() if p["enabled"]])}


@app.get("/api/teams")
def teams():
    return teamintel.teams_summary()


@app.get("/api/capabilities")
def capabilities(q: str = "", status: str | None = None, k: int = 50, team: str = "", archetype: str = ""):
    if q:
        res = matcher.search_capabilities(q, k)
        return [r for r in res if not team or r.get("team_id") == team]
    with db.db() as con:
        caps = store.load_capabilities(con, status)
    if team:
        caps = [c for c in caps if c["team_id"] == team]
    if archetype:
        caps = [c for c in caps if archetype in c["archetypes"]]
    return [{"id": c["id"], "team_id": c["team_id"], "team": c["team_name"], "pi": c["pi"], "title": c["title"], "title_ja": c["title_ja"], "summary": c["summary"],
             "summary_ja": c["summary_ja"], "trl": c["trl"], "status": c["status"], "approved_by": c["approved_by"], "last_verified": c["last_verified"],
             "archetypes": c["archetypes"], "scale": c["demonstrated_scale"], "constraints": c["constraints"], "evidence": c["evidence"],
             "needs_pi_input": c["needs_pi_input"]} for c in caps[:k]]


@app.get("/api/capabilities/{cap_id}")
def capability(cap_id: str):
    with db.db() as con:
        caps = [c for c in store.load_capabilities(con) if c["id"] == cap_id]
    if not caps:
        raise HTTPException(404, "not found")
    return caps[0]


@app.post("/api/capabilities/{cap_id}/approve")
def approve(cap_id: str, body: dict = Body(...)):
    by = (body.get("by") or "").strip()
    if not by:
        raise HTTPException(400, "'by' (approver name) is required")
    if not store.approve(cap_id, by):
        raise HTTPException(404, "not found")
    return {"ok": True}


@app.put("/api/capabilities/{cap_id}")
def edit_capability(cap_id: str, body: dict = Body(...)):
    allowed = {"title", "title_ja", "summary", "summary_ja", "demonstrated_scale", "trl", "constraints"}
    sets = {k: v for k, v in body.items() if k in allowed}
    if not sets:
        raise HTTPException(400, "no editable fields supplied")
    with db.db() as con:
        cols = ", ".join(f"{k}=?" for k in sets)
        cur = con.execute(f"UPDATE capabilities SET {cols}, status='draft', approved_by=NULL, updated_at=? WHERE id=?",
                          (*sets.values(), db.now(), cap_id))
        if not cur.rowcount:
            raise HTTPException(404, "not found")
    return {"ok": True, "note": "edited cards return to draft until re-approved"}


@app.get("/api/needs")
def needs(q: str = "", k: int = 50, include_synthetic: bool = True):
    if q:
        return matcher.search_needs(q, k)
    with db.db() as con:
        ns = store.load_needs(con, k, None if include_synthetic else False)
    return [{"id": n["id"], "company": n["company"], "sector": n["sector"], "title": n["title"], "grade": n["grade"], "source": n["source"],
             "synthetic": bool(n["synthetic"]), "published": n["published"], "archetypes": list(n["archetypes"])} for n in ns]


@app.get("/api/needs/{nid}")
def need(nid: int):
    with db.db() as con:
        r = con.execute("SELECT * FROM needs WHERE id=?", (nid,)).fetchone()
    if not r:
        raise HTTPException(404, "not found")
    return dict(r)


@app.post("/api/needs")
def add_need(body: dict = Body(...)):
    try:
        with db.db() as con:
            nid = store.add_need(con, source=body.get("source", "manual"), company=body.get("company", ""), sector=body.get("sector", ""),
                                 title=body.get("title", ""), text=body.get("text", ""), url=body.get("url", ""),
                                 rd_spend_jpy_m=body.get("rd_spend_jpy_m"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"need_id": nid, "duplicate": nid is None}


@app.post("/api/match")
def match(body: dict = Body(...)):
    if body.get("need_id") is None and not (body.get("text") or "").strip():
        raise HTTPException(400, "provide need_id or text")
    try:
        return matcher.run_match(need_text=body.get("text", ""), need_id=body.get("need_id"), k=int(body.get("k", 10)),
                                 use_llm=body.get("use_llm"), max_teams=int(body.get("max_teams", 3)))
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.get("/api/matches/{mid}")
def get_match(mid: int):
    with db.db() as con:
        r = con.execute("SELECT result_json FROM matches WHERE id=?", (mid,)).fetchone()
    if not r:
        raise HTTPException(404, "not found")
    return json.loads(r["result_json"])


@app.post("/api/feedback")
def feedback(body: dict = Body(...)):
    with db.db() as con:
        con.execute("INSERT INTO feedback(match_id,team_id,rating,rater,note,created_at) VALUES(?,?,?,?,?,?)",
                    (body.get("match_id"), body.get("team_id"), int(body["rating"]), body.get("rater", ""), body.get("note", ""), db.now()))
    return {"ok": True}


@app.get("/api/runs")
def runs():
    with db.db() as con:
        return db.rows(con, "SELECT * FROM runs ORDER BY id DESC LIMIT 30")


@app.post("/api/llm/test")
def llm_test():
    return llm.ping()


@app.post("/api/ingest/arxiv")
def ingest_arxiv():
    from .collectors import arxiv
    return arxiv.ingest()


@app.post("/api/ingest/edinet")
def ingest_edinet(body: dict = Body(default={})):
    from .collectors import edinet
    end = date.fromisoformat(body["to"]) if body.get("to") else date.today()
    start = date.fromisoformat(body["from"]) if body.get("from") else end - timedelta(days=1)
    try:
        return edinet.ingest(start, end)
    except RuntimeError as e:
        raise HTTPException(400, str(e))


# ---- company universe & discovery -------------------------------------------------------------
@app.get("/api/universe/status")
def universe_status():
    return discovery.universe_status()


@app.post("/api/universe/refresh")
def universe_refresh():
    """Download JPX + EDINET code list into data/universe/, load them and re-apply tracking rules."""
    res = universe.refresh()
    res["tracking"] = universe.apply_tracking()
    return res


@app.post("/api/universe/load")
def universe_load():
    res = {"loaded": universe.load_local()}
    res["tracking"] = universe.apply_tracking()
    return res


@app.post("/api/universe/track")
def universe_track():
    return universe.apply_tracking()


@app.get("/api/companies")
def companies(q: str = "", tracked: bool | None = None, industry: str = "", size: str = "", signals: str = "", sort: str = "code", k: int = 100, offset: int = 0):
    """signals: '' any | real (has real signals) | none (no signals yet). sort: code | name | signals | revenue."""
    sql = ("SELECT c.id,c.name_ja,c.name_en,c.sec_code,c.market,c.industry33,c.size_class,c.tracked,c.edinet_code,c.capital_jpy,c.fiscal_year_end,c.website,"
           "COALESCE(n.n_real,0) n_real, COALESCE(n.n_syn,0) n_syn, n.best_grade, n.last_signal,"
           "(SELECT value_num FROM company_facts f WHERE f.company_id=c.id AND f.key='revenue' ORDER BY period DESC LIMIT 1) revenue,"
           "(SELECT period FROM company_facts f WHERE f.company_id=c.id AND f.key='revenue' ORDER BY period DESC LIMIT 1) revenue_year,"
           "(SELECT value_num FROM company_facts f WHERE f.company_id=c.id AND f.key='employees' AND value_num IS NOT NULL ORDER BY period DESC LIMIT 1) employees,"
           "(SELECT COUNT(*) FROM company_links l WHERE l.company_id=c.id AND l.hidden=0 AND l.source<>'generated') n_links,"
           "(SELECT substr(value_text,1,150) FROM company_facts f WHERE f.company_id=c.id AND f.key='description' ORDER BY source='wikipedia' DESC, source='site' DESC LIMIT 1) blurb,"
           "(SELECT MAX(last_checked) FROM company_checks k WHERE k.company_id=c.id) last_update "
           "FROM companies c LEFT JOIN ("
           "SELECT company_id, SUM(synthetic=0) n_real, SUM(synthetic=1) n_syn, MIN(CASE WHEN synthetic=0 THEN grade END) best_grade, "
           "MAX(COALESCE(published, signal_date)) last_signal FROM needs WHERE company_id IS NOT NULL GROUP BY company_id) n ON n.company_id=c.id WHERE 1=1")
    args: list = []
    if q:
        sql += " AND (c.name_ja LIKE ? OR c.name_en LIKE ? OR c.sec_code=?)"
        args += [f"%{q}%", f"%{q}%", q]
    if tracked is not None:
        sql += " AND c.tracked=?"
        args.append(int(tracked))
    if industry:
        sql += " AND c.industry33=?"
        args.append(industry)
    if size:
        sql += " AND c.size_class=?"
        args.append(size)
    if signals == "real":
        sql += " AND COALESCE(n.n_real,0)>0"
    elif signals == "none":
        sql += " AND COALESCE(n.n_real,0)+COALESCE(n.n_syn,0)=0"
    sql += {"name": " ORDER BY c.name_ja", "signals": " ORDER BY COALESCE(n.n_real,0) DESC, c.sec_code", "revenue": " ORDER BY revenue IS NULL, revenue DESC, c.sec_code"}.get(sort, " ORDER BY c.sec_code") + " LIMIT ? OFFSET ?"
    args += [min(k, 1000), max(offset, 0)]
    with db.db() as con:
        return db.rows(con, sql, tuple(args))


@app.get("/api/companies/facets")
def company_facets():
    with db.db() as con:
        ind = db.rows(con, "SELECT industry33 name, COUNT(*) n, SUM(tracked) tracked FROM companies WHERE industry33<>'' GROUP BY industry33 ORDER BY n DESC")
        size = db.rows(con, "SELECT size_class name, COUNT(*) n FROM companies WHERE size_class<>'' GROUP BY size_class ORDER BY n DESC")
        total = con.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
    return {"industries": ind, "sizes": size, "total": total}


@app.get("/api/companies/{cid}")
def company(cid: str):
    d = discovery.company_detail(cid)
    if not d:
        raise HTTPException(404, "company not found")
    return d


@app.post("/api/companies/{cid}/enrich")
def company_enrich(cid: str, body: dict = Body(default={})):
    """Refresh links, profile, financial reference data and news for one company now (a few seconds to ~30 s). sources: subset of companyintel.SOURCES."""
    from .collectors import companyintel
    with db.db() as con:
        c = db.rows(con, "SELECT * FROM companies WHERE id=?", (cid,))
    if not c:
        raise HTTPException(404, "company not found")
    srcs = body.get("sources") or list(companyintel.SOURCES)
    bad = [x for x in srcs if x not in companyintel.SOURCES]
    if bad:
        raise HTTPException(400, "unknown source: " + ", ".join(bad))
    return {"result": companyintel.enrich(c[0], srcs), "profile": companyintel.profile(cid)}


@app.post("/api/companies/{cid}/links")
def company_link_add(cid: str, body: dict = Body(...)):
    from .collectors import companyintel
    try:
        return companyintel.add_manual_link(cid, body.get("url", ""), body.get("label", ""), body.get("kind", "other"))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/companies/{cid}/links/{lid}")
def company_link_del(cid: str, lid: int):
    from .collectors import companyintel
    if not companyintel.remove_link(cid, lid):
        raise HTTPException(404, "link not found")
    return {"ok": True}


@app.get("/api/enrich/status")
def enrich_status():
    from . import jobs
    from .collectors import companyintel
    return {**companyintel.status(), "jobs": jobs.status()}


@app.post("/api/enrich/run")
def enrich_run(body: dict = Body(default={})):
    """Start the daily enrichment cycle now in the background (per_day companies)."""
    from . import jobs
    from .collectors import companyintel
    return jobs.start("enrich", companyintel.run_cycle, int(body["per_day"]) if body.get("per_day") else None)


@app.post("/api/enrich/edinet-backfill")
def enrich_edinet_backfill(body: dict = Body(default={})):
    """Scan EDINET daily lists for the last N months (default 12) to store annual reports' financials and R&D text for tracked companies."""
    from . import jobs
    from .collectors import edinet
    if not config.EDINET_API_KEY:
        raise HTTPException(400, "EDINET_API_KEY is not set (Settings > Company sources)")
    months = max(1, min(int(body.get("months", 12)), 60))
    end = date.today()
    return jobs.start("edinet-backfill", edinet.ingest, end - timedelta(days=int(months * 30.5)), end)


@app.post("/api/companies/{cid}/track")
def company_track(cid: str, body: dict = Body(default={})):
    with db.db() as con:
        n = con.execute("UPDATE companies SET tracked=? WHERE id=?", (int(body.get("tracked", True)), cid)).rowcount
    if not n:
        raise HTTPException(404, "company not found")
    return {"id": cid, "tracked": bool(body.get("tracked", True))}


@app.get("/api/prospects")
def prospects(limit: int = 30, hypotheses: bool = False):
    return discovery.prospects(limit=limit, include_hypothesis_only=hypotheses)


@app.post("/api/discovery/run")
def discovery_run(body: dict = Body(default={})):
    return discovery.run_cycle(sources=body.get("sources"), per_day=body.get("per_day"))


@app.post("/api/discovery/hypotheses")
def discovery_hypotheses(body: dict = Body(default={})):
    return discovery.llm_hypotheses(limit=int(body.get("limit", 10)))


# ---- team intelligence --------------------------------------------------------------------------
@app.get("/api/teams/{tid}/overview")
def team_overview(tid: str):
    d = teamintel.team_overview(tid)
    if not d:
        raise HTTPException(404, "team not found")
    return d


@app.post("/api/teams/refresh")
def teams_refresh(body: dict = Body(default={})):
    return teamintel.run(sources=body.get("sources"), team_ids=body.get("teams"), force=bool(body.get("force", True)), with_llm=bool(body.get("with_llm", False)))


@app.post("/api/teams/{tid}/sources")
def team_add_source(tid: str, body: dict = Body(...)):
    kind, ref = body.get("kind"), (body.get("ref") or "").strip()
    if kind not in ("page", "alias", "openalex_author", "s2_author", "orcid", "dblp_pid", "scholar_user") or not ref:
        raise HTTPException(400, "kind (page|alias|openalex_author|s2_author|orcid|dblp_pid|scholar_user) and ref are required")
    with db.db() as con:
        con.execute("INSERT OR REPLACE INTO team_sources(team_id,kind,ref,verified,note,created_at) VALUES(?,?,?,?,?,?)",
                    (tid, kind, ref, int(bool(body.get("verified", False))), body.get("note", "added via API"), db.now()))
    return {"ok": True}


@app.post("/api/teams/{tid}/sources/verify")
def team_verify_source(tid: str, body: dict = Body(...)):
    with db.db() as con:
        n = con.execute("UPDATE team_sources SET verified=? WHERE team_id=? AND kind=? AND ref=?",
                        (int(bool(body.get("verified", True))), tid, body.get("kind"), body.get("ref"))).rowcount
    if not n:
        raise HTTPException(404, "source not found")
    return {"ok": True}


@app.post("/api/teams/{tid}/import-scholar")
def team_import_scholar(tid: str, body: dict = Body(...)):
    """body: {"csv": "<Scholar export text>"} or {"bibtex": "<text>"} - exported by the researcher from their own profile."""
    from .collectors import scholarly
    text = body.get("csv") or body.get("bibtex") or ""
    items = scholarly.parse_bibtex(text) if body.get("bibtex") else scholarly.parse_scholar_csv(text)
    n = 0
    with db.db() as con:
        for it in items:
            n += teamintel.add_evidence(con, tid, source="scholar", kind="paper", title=it["title"], date_=it["year"], authors=it["authors"], venue=it["venue"], confidence="high")
    return {"parsed": len(items), "new": n}


@app.get("/api/proposals")
def proposals(team: str | None = None, status: str = "pending"):
    return teamintel.list_proposals(team, status)


@app.post("/api/proposals/{pid}/decide")
def proposal_decide(pid: int, body: dict = Body(...)):
    try:
        return teamintel.decide(pid, bool(body.get("accept")), body.get("by", ""))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.get("/api/labs/discover")
def labs_discover():
    from .collectors import teampages
    try:
        return teampages.discover_labs()
    except Exception as e:
        raise HTTPException(502, f"could not fetch the R-CCS labs index: {e}")


# ------------------------------------------------------------------------------------------------ organisation, search, schedule, matchmaking
@app.get("/api/org")
def org_tree():
    """Divisions with their research teams and units (data/org.yaml)."""
    return org.tree()


@app.get("/api/media/index")
def media_index():
    """Which pictures exist: {team|company|site: {id: {role: {v: version}}}}. The UI asks once and falls back to initials for the rest."""
    from . import media
    return media.index()


@app.get("/api/media/status")
def media_status():
    from . import media
    return media.status()


@app.get("/api/media/{kind}/{oid}/{role}")
def media_get(kind: str, oid: str, role: str):
    from fastapi import Response

    from . import media
    if kind not in media.KINDS:
        raise HTTPException(404, "no such picture")
    got = media.get(kind, oid, role)
    if not got:
        raise HTTPException(404, "no such picture")
    data, ctype, _ = got
    # sandbox + nosniff: even an SVG opened directly cannot run anything
    return Response(content=data, media_type=ctype, headers={"Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff",
                                                             "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'"})


@app.get("/api/search")
def search_all(q: str = "", kinds: str = "", k: int = 40, per_kind: int = 8):
    """Full-text search over teams/units, capability cards, research items, companies, needs and news. English and Japanese; adjacent-word AND, relaxed to OR if empty."""
    if not q.strip():
        return {"q": q, "groups": [], "total": 0, "terms": [], "relaxed": False, "took_ms": 0}
    return search.search(q, [x for x in kinds.split(",") if x] or None, limit=min(k, 200), per_kind=min(per_kind, 50))


@app.post("/api/search/reindex")
def search_reindex():
    return {"rebuilt": search.ensure_fresh(force=True), "state": search.status()}


@app.get("/api/schedule")
def schedule_status():
    """Every periodic job with when it last ran and when it is next due, per-host usage of external services, search index state."""
    return {"jobs": scheduler.status(), "hosts": netpolicy.status(), "search": search.status(), "running": jobs.status(), "policy_on": config.NET_POLICY,
            "matchmaking": matchmaker.status()}


@app.post("/api/schedule/{job}/run")
def schedule_run(job: str):
    if job not in scheduler.JOBS:
        raise HTTPException(404, "unknown job")
    return jobs.start("job:" + job, scheduler.run_job, job)


@app.post("/api/schedule/{job}")
def schedule_configure(job: str, body: dict = Body(...)):
    try:
        return scheduler.configure(job, body.get("enabled"), body.get("interval_hours"))
    except KeyError:
        raise HTTPException(404, "unknown job")
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/matchmaking")
def matchmaking_status():
    return matchmaker.status()


@app.get("/api/matchmaking/pairs")
def matchmaking_pairs(team: str = "", company: str = "", promising: bool = False, review: str = "", k: int = 100, min_score: float = 0.0):
    return matchmaker.pairs(team, company, promising, review, min(k, 500), min_score)


@app.post("/api/matchmaking/run")
def matchmaking_run(body: dict = Body(default={})):
    """stage: light | deep | both (default). Runs in the background; poll /api/schedule."""
    stage = body.get("stage", "both")
    if stage == "light":
        return jobs.start("job:match_light", scheduler.run_job, "match_light")
    if stage == "deep":
        return jobs.start("job:match_deep", scheduler.run_job, "match_deep")
    return jobs.start("matchmaking", matchmaker.run_cycle)


@app.post("/api/matchmaking/pair/ai")
def matchmaking_pair_ai(body: dict = Body(...)):
    """The 'AI match' button: run the full (AI where available) match for ONE pair right now; ignores the redundancy skip and the hourly budget.
    Default: starts a tracked background job and returns at once with its id (poll /api/activity/{id} for the live progress bar). `sync: true` waits."""
    cid, tid = body.get("company_id", ""), body.get("team_id", "")
    use_llm = body.get("use_llm", True)
    if body.get("sync"):
        try:
            return matchmaker.deep_pair(cid, tid, use_llm=use_llm)
        except KeyError as e:
            raise HTTPException(404, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))
    with db.db() as con:  # fail fast, with a clear message, before a job is started
        r = con.execute("SELECT best_need_id FROM pair_scores WHERE company_id=? AND team_id=?", (cid, tid)).fetchone()
    if r is None:
        raise HTTPException(404, f"pair {cid} / {tid} not found; re-score the company first")
    d = llm.describe("match_plan")
    job = jobs.start(f"pair:{cid}/{tid}", matchmaker.deep_pair, cid, tid, use_llm, label=f"AI match {cid} × {tid}")
    activity.update(f"pair:{cid}/{tid}", model=d["name"]) if not job.get("already_running") else None
    return {"id": f"pair:{cid}/{tid}", "already_running": bool(job.get("already_running")), "model": d["name"], "external": d["external"]}


@app.get("/api/activity")
def activity_list(recent: float = 90):
    """Everything running in the API or the worker right now, plus what finished in the last `recent` seconds (the progress panel polls this)."""
    return {"items": activity.listing(recent), "now": time.time()}


@app.get("/api/activity/{aid:path}")
def activity_one(aid: str):
    a = activity.get(aid)
    if not a:
        raise HTTPException(404, "no such activity")
    return a


@app.post("/api/matchmaking/for")
def matchmaking_for(body: dict = Body(...)):
    """On-demand matchmaking for one company or one team. stage light (instant) | deep (background: AI match of its best pairs) | both."""
    cid, tid, stage = body.get("company_id", ""), body.get("team_id", ""), body.get("stage", "light")
    if not cid and not tid:
        raise HTTPException(400, "give company_id or team_id")
    if stage == "light":
        try:
            return matchmaker.run_for(cid, tid, "light")
        except ValueError as e:
            raise HTTPException(400, str(e))
    d = llm.describe("match_plan")
    job = jobs.start(f"matchfor:{cid or tid}", matchmaker.run_for, cid, tid, stage, int(body.get("limit", 5)), label=f"AI match best pairs of {cid or tid}")
    if not job.get("already_running"):
        activity.update(f"matchfor:{cid or tid}", model=d["name"])
    return {**job, "id": f"matchfor:{cid or tid}", "model": d["name"]}


@app.get("/api/links")
def links_global():
    from . import links
    return links.GLOBAL


@app.get("/api/links/team/{tid}")
def links_team(tid: str):
    from . import links
    with db.db() as con:
        r = con.execute("SELECT * FROM teams WHERE id=?", (tid,)).fetchone()
    if not r:
        raise HTTPException(404, "team not found")
    return links.team_links(dict(r))


@app.get("/api/links/company/{cid}")
def links_company(cid: str):
    from . import links
    with db.db() as con:
        r = con.execute("SELECT * FROM companies WHERE id=?", (cid,)).fetchone()
    if not r:
        raise HTTPException(404, "company not found")
    return links.company_links(dict(r))


@app.get("/api/newsroom")
def newsroom_items(team: str = "", q: str = "", source: str = "", k: int = 60):
    from . import newsroom
    return {"items": newsroom.items(team, q, source, k), "status": newsroom.status()}


@app.post("/api/newsroom/run")
def newsroom_run():
    return jobs.start("job:news", scheduler.run_job, "news")


@app.post("/api/matchmaking/review")
def matchmaking_review(body: dict = Body(...)):
    try:
        ok = matchmaker.set_review(body["company_id"], body["team_id"], body["review"])
    except (KeyError, ValueError) as e:
        raise HTTPException(400, str(e))
    if not ok:
        raise HTTPException(404, "pair not found")
    return {"ok": True}


@app.post("/mcp")
def mcp_http(msg: dict = Body(...)):
    resp = mcp_core.handle(msg)
    return JSONResponse(resp) if resp is not None else JSONResponse(None, status_code=202)
