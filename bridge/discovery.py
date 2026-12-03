"""Discovery orchestrator: budgeted, round-robin need discovery over the tracked company universe, with time-series profiles.

Each cycle picks the tracked companies least recently checked (never-checked first, larger companies first), runs the enabled per-company
sources (prior, openalex, web), records a company_checks row per (company, source), and writes a dated profile snapshot per company.
EDINET is date-window based and runs separately (collectors.edinet.ingest). Every observation is immutable; profiles give the over-time view.
"""
import json
import math
from datetime import date, timedelta

from . import config, db, matcher, store, universe
from .collectors import openalex, prior, websearch

GRADE_W = matcher.GRADE_W
SOURCES = ("prior", "openalex", "web")


def _due(source: str, n: int, recheck_days: int) -> list[dict]:
    cutoff = db.now() - recheck_days * 86400
    with db.db() as con:
        return db.rows(con, """SELECT c.* FROM companies c LEFT JOIN company_checks k ON k.company_id=c.id AND k.source=?
                               WHERE c.tracked=1 AND (k.last_checked IS NULL OR k.last_checked < ?)
                               ORDER BY (k.last_checked IS NOT NULL), k.last_checked,
                                        CASE c.size_class WHEN 'TOPIX Core30' THEN 0 WHEN 'TOPIX Large70' THEN 1 WHEN 'TOPIX Mid400' THEN 2
                                             WHEN 'TOPIX Small 1' THEN 3 ELSE 4 END, c.sec_code LIMIT ?""", (source, cutoff, n))


def _mark(cid: str, source: str, status: str, n_new: int, detail: str = "") -> None:
    with db.db() as con:
        con.execute("INSERT OR REPLACE INTO company_checks(company_id,source,last_checked,status,n_new,detail) VALUES(?,?,?,?,?,?)",
                    (cid, source, db.now(), status, n_new, detail[:500]))


def snapshot(company_id: str, as_of: str | None = None) -> dict:
    as_of = as_of or date.today().isoformat()
    with db.db() as con:
        rows = db.rows(con, "SELECT grade, synthetic, archetypes_json FROM needs WHERE company_id=?", (company_id,))
        arch: dict[str, float] = {}
        for r in rows:
            for a, w in json.loads(r["archetypes_json"] or "{}").items():
                arch[a] = max(arch.get(a, 0.0), w * GRADE_W.get(r["grade"], 0.25))
        real = [r for r in rows if not r["synthetic"]]
        best = min((r["grade"] for r in rows), default=None)
        top = dict(sorted(arch.items(), key=lambda kv: -kv[1])[:8])
        con.execute("INSERT OR REPLACE INTO company_profiles(company_id,as_of,n_signals,n_real,best_grade,archetypes_json,basis) VALUES(?,?,?,?,?,?,?)",
                    (company_id, as_of, len(rows), len(real), best, json.dumps(top), "weekly snapshot; archetype weight = tag score x grade weight"))
    return {"n_signals": len(rows), "n_real": len(real), "best_grade": best}


def run_cycle(sources: list[str] | None = None, per_day: int | None = None, search_fn=None, openalex_client=None) -> dict:
    t0 = db.now()
    sources = [s for s in (sources or config.DISCOVERY_SOURCES) if s in SOURCES]
    per_day = per_day or config.DISCOVERY_COMPANIES_PER_DAY
    summary: dict = {s: {"companies": 0, "new": 0, "errors": []} for s in sources}
    touched: set[str] = set()
    for src in sources:
        if src == "web" and config.SEARCH_PROVIDER == "none" and search_fn is None:
            summary[src]["errors"].append("SEARCH_PROVIDER not configured; skipped")
            continue
        if src == "openalex" and not config.OPENALEX_API_KEY and openalex_client is None:
            summary[src]["errors"].append("OPENALEX_API_KEY not set; skipped")
            continue
        calls_left = config.OPENALEX_DAILY_BUDGET
        for comp in _due(src, per_day, config.DISCOVERY_RECHECK_DAYS):
            try:
                if src == "prior":
                    n = prior.add_prior(comp)
                elif src == "openalex":
                    if calls_left <= 0:
                        break
                    r = openalex.discover(comp, client=openalex_client)
                    calls_left -= r.get("calls", 1)
                    n = r["new"]
                else:
                    r = websearch.discover(comp, search_fn=search_fn)
                    n = r["new"]
                    if r.get("stopped"):
                        summary[src]["errors"].append(r["stopped"])
                        break
                _mark(comp["id"], src, "ok", n)
                summary[src]["companies"] += 1
                summary[src]["new"] += n
                touched.add(comp["id"])
            except Exception as e:  # one failing company must not stop the cycle
                _mark(comp["id"], src, "error", 0, f"{type(e).__name__}: {e}")
                summary[src]["errors"].append(f'{comp["name_ja"]}: {type(e).__name__}: {e}'[:200])
    for cid in touched:
        snapshot(cid)
    total_new = sum(v["new"] for v in summary.values())
    errs = sum(len(v["errors"]) for v in summary.values())
    store.log_run("discovery", "ok" if not errs else ("partial" if total_new else "failed"), json.dumps(summary, ensure_ascii=False), t0)
    return summary


def fetch_company(cid: str) -> dict:
    """Fetch what can be fetched for ONE company right now (the 'AI match' button on a company with no data): profile, financial reference and news
    (companyintel, every request through netpolicy), then the discovery sources that are configured (prior always; OpenAlex needs its key, web search its
    provider). Reports progress; contacts nobody. Returns what was found and, when there is still no real signal, why."""
    from . import activity
    from .collectors import companyintel
    with db.db() as con:
        c = db.rows(con, "SELECT * FROM companies WHERE id=?", (cid,))
    if not c:
        raise KeyError(f"company {cid} not found")
    c = c[0]
    out: dict = {"company": c["name_ja"] or c["name_en"] or cid, "notes": []}
    activity.report("Fetching profile, financial reference and news", pct=3, pct_to=45, expected_s=25)
    try:
        r = companyintel.enrich(c, None)
        out["enrich"] = {k: v.get("status") for k, v in r.items()}
    except Exception as e:
        out["notes"].append(f"profile/news fetch failed: {type(e).__name__}: {e}"[:200])
    got = 0
    for src, step in (("prior", "Adding the industry prior (a labelled hypothesis, not a company statement)"), ("openalex", "Searching OpenAlex for the company's research"), ("web", "Searching the web for the company's stated needs")):
        if src == "openalex" and not config.OPENALEX_API_KEY:
            out["notes"].append("OpenAlex key not set (Settings): no research-paper signals")
            continue
        if src == "web" and config.SEARCH_PROVIDER == "none":
            out["notes"].append("no web-search provider set (Settings): no web signals")
            continue
        activity.report(step, pct=45 if src == "prior" else 60, pct_to=60 if src == "prior" else 85, expected_s=8)
        try:
            n = prior.add_prior(c) if src == "prior" else (openalex.discover(c)["new"] if src == "openalex" else websearch.discover(c)["new"])
            _mark(cid, src, "ok", n)
            got += n
        except Exception as e:
            _mark(cid, src, "error", 0, f"{type(e).__name__}: {e}")
            out["notes"].append(f"{src}: {type(e).__name__}: {e}"[:200])
    activity.report("Saving the company profile", pct=88, pct_to=95)
    snapshot(cid)
    with db.db() as con:
        out["real_signals"] = con.execute("SELECT COUNT(*) FROM needs WHERE company_id=? AND synthetic=0", (cid,)).fetchone()[0]
        out["hypotheses"] = con.execute("SELECT COUNT(*) FROM needs WHERE company_id=? AND synthetic=1", (cid,)).fetchone()[0]
    return out


def snapshot_all() -> int:
    with db.db() as con:
        ids = [r[0] for r in con.execute("SELECT DISTINCT company_id FROM needs WHERE company_id IS NOT NULL")]
    for cid in ids:
        snapshot(cid)
    return len(ids)


def llm_hypotheses(limit: int = 10) -> dict:
    """Optional: LLM hypotheses (grade E) for tracked companies that already have real signals but no hypothesis yet."""
    with db.db() as con:
        comps = db.rows(con, """SELECT c.* FROM companies c WHERE c.tracked=1
                                AND EXISTS(SELECT 1 FROM needs n WHERE n.company_id=c.id AND n.synthetic=0)
                                AND NOT EXISTS(SELECT 1 FROM needs n WHERE n.company_id=c.id AND n.kind='llm_hypothesis') LIMIT ?""", (limit,))
    new, errs = 0, []
    for c in comps:
        try:
            new += prior.add_llm_hypotheses(c)
        except Exception as e:
            errs.append(f'{c["name_ja"]}: {e}'[:200])
    return {"companies": len(comps), "new": new, "errors": errs}


def _trend(cid: str) -> dict:
    with db.db() as con:
        ps = db.rows(con, "SELECT as_of, n_real, best_grade FROM company_profiles WHERE company_id=? ORDER BY as_of DESC LIMIT 2", (cid,))
    if len(ps) == 2:
        return {"n_real_change": ps[0]["n_real"] - ps[1]["n_real"], "since": ps[1]["as_of"]}
    return {}


def prospects(limit: int = 30, include_hypothesis_only: bool = False) -> list[dict]:
    """Rank companies by: capability fit (0.45) + evidence strength (0.35) + R&D scale (0.20). Real evidence outranks synthesized."""
    with db.db() as con:
        caps = store.load_capabilities(con)
        comps = db.rows(con, """SELECT c.id, c.name_ja, c.name_en, c.sec_code, c.industry33, c.size_class FROM companies c
                                WHERE c.id IN (SELECT DISTINCT company_id FROM needs WHERE company_id IS NOT NULL)""")
        needs = db.rows(con, "SELECT id, company_id, kind, grade, synthetic, title, text, url, published, rd_spend_jpy_m, archetypes_json FROM needs WHERE company_id IS NOT NULL")
    by: dict[str, list[dict]] = {}
    for n in needs:
        by.setdefault(n["company_id"], []).append(n)
    out = []
    for c in comps:
        ns = by.get(c["id"], [])
        real = [n for n in ns if not n["synthetic"]]
        if not real and not include_hypothesis_only:
            continue
        arch: dict[str, float] = {}
        for n in ns:
            for a, w in json.loads(n["archetypes_json"] or "{}").items():
                arch[a] = max(arch.get(a, 0.0), w * GRADE_W.get(n["grade"], 0.25))
        if not arch:
            continue
        text = " ".join(f'{n["title"]} {n["text"][:600]}' for n in (real or ns)[:8])
        ranked = matcher.best_per_team(matcher.rank_capabilities(text, arch, caps), arch)
        top = ranked[0] if ranked else None
        ev = 1.0
        for n in ns:
            ev *= 1 - GRADE_W.get(n["grade"], 0.25) * (0.5 if n["synthetic"] else 1.0) * 0.5
        ev = 1 - ev
        rd = max((n["rd_spend_jpy_m"] or 0 for n in ns), default=0)
        scale = min(1.0, math.log10(rd + 1) / 6.0) if rd else 0.0  # 1e6 million JPY = 1 trillion JPY -> 1.0
        score = 0.45 * (top["fit"] if top else 0) + 0.35 * ev + 0.20 * scale
        out.append({"company_id": c["id"], "company": c["name_ja"], "name_en": c["name_en"], "sec_code": c["sec_code"], "industry": c["industry33"],
                    "size_class": c["size_class"], "score": round(score, 3), "fit": round(top["fit"], 3) if top else 0, "evidence": round(ev, 3),
                    "rd_spend_jpy_m": rd or None, "n_real": len(real), "n_synthetic": len(ns) - len(real),
                    "best_grade": min(n["grade"] for n in ns), "top_team": top["cap"]["team_name"] if top else None,
                    "top_archetypes": sorted(arch, key=arch.get, reverse=True)[:4], "hypothesis_only": not real,
                    "latest_need_id": max(n["id"] for n in ns), "trend": _trend(c["id"])})
    out.sort(key=lambda r: (r["hypothesis_only"], -r["score"]))
    return out[:limit]


def company_detail(cid: str) -> dict | None:
    with db.db() as con:
        c = db.rows(con, "SELECT * FROM companies WHERE id=?", (cid,))
        if not c:
            return None
        needs = db.rows(con, "SELECT id, kind, grade, synthetic, title, substr(text,1,500) AS snippet, url, published, signal_date, rd_spend_jpy_m, archetypes_json FROM needs WHERE company_id=? ORDER BY COALESCE(published, signal_date) DESC, id DESC LIMIT 300", (cid,))
        profiles = db.rows(con, "SELECT as_of, n_signals, n_real, best_grade, archetypes_json FROM company_profiles WHERE company_id=? ORDER BY as_of", (cid,))
        checks = db.rows(con, "SELECT source, last_checked, status, n_new, detail FROM company_checks WHERE company_id=?", (cid,))
    for p in profiles:
        p["archetypes"] = json.loads(p.pop("archetypes_json") or "{}")
    for n in needs:
        n["archetypes"] = json.loads(n.pop("archetypes_json") or "{}")
    from .collectors import companyintel
    from . import matchmaker
    return {"company": c[0], "needs": needs, "profiles": profiles, "checks": checks, "profile": companyintel.profile(cid),
            "matchmaking": matchmaker.pairs(company=cid, limit=10), **_company_insight(cid)}


def _company_insight(cid: str) -> dict:
    """Aggregated view for browsing: archetype weights, grade mix, R&D spend series and the R-CCS teams that fit best."""
    with db.db() as con:
        caps = store.load_capabilities(con)
        ns = db.rows(con, "SELECT id, grade, synthetic, title, text, published, signal_date, rd_spend_jpy_m, archetypes_json, kind FROM needs WHERE company_id=?", (cid,))
    arch: dict[str, float] = {}
    grades: dict[str, int] = {}
    rd: dict[str, float] = {}
    for n in ns:
        grades[n["grade"]] = grades.get(n["grade"], 0) + 1
        for a, w in json.loads(n["archetypes_json"] or "{}").items():
            arch[a] = max(arch.get(a, 0.0), w * GRADE_W.get(n["grade"], 0.25))
        if n["rd_spend_jpy_m"]:
            rd[(n["published"] or n["signal_date"] or "")[:4] or "?"] = max(rd.get(((n["published"] or n["signal_date"] or "")[:4] or "?"), 0), n["rd_spend_jpy_m"])
    fit = []
    if arch and ns:
        real = [n for n in ns if not n["synthetic"]] or ns
        text = " ".join(f'{n["title"]} {(n["text"] or "")[:600]}' for n in real[:8])
        for r in matcher.best_per_team(matcher.rank_capabilities(text, arch, caps), arch)[:4]:
            c = r["cap"]
            fit.append({"team_id": c["team_id"], "team": c["team_name"], "pi": c["pi"], "capability_id": c["id"], "capability": c["title"], "fit": round(r["fit"], 3),
                        "coverage": round(r.get("coverage", 0), 3), "shared": [a for a in r.get("shared", [])][:6] if isinstance(r.get("shared"), list) else []})
    return {"archetype_weights": dict(sorted(((a, round(w, 3)) for a, w in arch.items()), key=lambda kv: -kv[1])[:10]), "grade_counts": grades,
            "rd_series": dict(sorted(rd.items())), "fit": fit}


def universe_status() -> dict:
    with db.db() as con:
        q = lambda s: con.execute(s).fetchone()[0]  # noqa: E731
        return {"registry": q("SELECT COUNT(*) FROM companies"), "tracked": q("SELECT COUNT(*) FROM companies WHERE tracked=1"),
                "with_edinet_code": q("SELECT COUNT(*) FROM companies WHERE edinet_code IS NOT NULL"),
                "companies_with_real_signals": q("SELECT COUNT(DISTINCT company_id) FROM needs WHERE company_id IS NOT NULL AND synthetic=0"),
                "signals_real": q("SELECT COUNT(*) FROM needs WHERE synthetic=0 AND company_id IS NOT NULL"),
                "signals_synthesized": q("SELECT COUNT(*) FROM needs WHERE synthetic=1 AND company_id IS NOT NULL"),
                "profile_snapshots": q("SELECT COUNT(*) FROM company_profiles"),
                "search_provider": config.SEARCH_PROVIDER, "openalex_key": bool(config.OPENALEX_API_KEY), "edinet_key": bool(config.EDINET_API_KEY)}
