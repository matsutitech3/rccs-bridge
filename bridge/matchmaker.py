"""Periodic matchmaking between every R-CCS team/unit and every company that has real signals.

Two stages, each stamped with the time it ran:
  light  every company x every team, in memory and in seconds: archetype coverage (how much of the company's need profile the team's cards cover)
         blended with text similarity, scaled by the strength of the company's best evidence. The top few teams per company are kept in `pair_scores`.
  deep   a pair whose light score reaches MATCH_PROMISING, with at least one real shared archetype, is escalated automatically: the normal matcher
         (`matcher.run_match`, with the configured AI model when one is available, heuristic otherwise) is run on the company's most relevant real
         signal. A daily budget bounds the AI work; a pair is revisited after MATCH_DEEP_RECHECK_DAYS, or once an AI model becomes available.
Nothing here contacts anyone: results are leads for a human to review (`review`: new / seen / starred / dismissed).
Scores and the promising threshold are placeholders until calibrated with the replay harness.
"""
import json
import time
from datetime import datetime

from . import config, db, llm, matcher, store
from .textutil import BM25

GRADE_W = matcher.GRADE_W
TEXT_W, COVER_W = 0.35, 0.65


def _team_models(con) -> dict[str, dict]:
    caps = store.load_capabilities(con)
    by: dict[str, dict] = {}
    for c in caps:
        m = by.setdefault(c["team_id"], {"arch": {}, "text": [], "name": c["team_name"], "pi": c["pi"], "caps": 0, "auto_only": True})
        for a, w in matcher._cap_weights(c).items():
            m["arch"][a] = max(m["arch"].get(a, 0.0), w)
        m["text"].append(matcher._cap_text(c))
        m["caps"] += 1
        if c.get("origin", "curated") != "page_auto":
            m["auto_only"] = False
    return by


def _company_models(con) -> dict[str, dict]:
    """Per company with real (non-synthesized) signals: noisy-or archetype profile, strongest grade, and text of its best signals."""
    rows = db.rows(con, "SELECT id, company_id, grade, title, text, archetypes_json FROM needs WHERE company_id IS NOT NULL AND synthetic=0 ORDER BY id DESC")
    out: dict[str, dict] = {}
    for n in rows:
        m = out.setdefault(n["company_id"], {"arch": {}, "needs": [], "best_w": 0.0})
        gw = GRADE_W.get(n["grade"], 0.25)
        m["best_w"] = max(m["best_w"], gw)
        for a, s in json.loads(n["archetypes_json"] or "{}").items():
            p = min(1.0, gw * float(s))
            m["arch"][a] = 1 - (1 - m["arch"].get(a, 0.0)) * (1 - p)
        m["needs"].append({"id": n["id"], "w": gw, "arch": json.loads(n["archetypes_json"] or "{}"), "text": f'{n["title"]} {(n["text"] or "")[:500]}'})
    names = {r["id"]: (r["name_ja"] or r["name_en"] or r["id"]) for r in con.execute("SELECT id,name_ja,name_en FROM companies")}
    for cid, m in out.items():
        m["name"] = names.get(cid, cid)
        m["text"] = m["name"] + " " + " ".join(n["text"] for n in sorted(m["needs"], key=lambda n: -n["w"])[:8])
    return out


def _best_need(cm: dict, tarch: dict[str, float]) -> int | None:
    best, bv = None, -1.0
    for n in cm["needs"]:
        v = n["w"] * sum(min(s, tarch.get(a, 0.0)) for a, s in n["arch"].items())
        if v > bv:
            best, bv = n["id"], v
    return best if bv > 0 else (cm["needs"][0]["id"] if cm["needs"] else None)


def light(company_ids: list[str] | None = None, top: int | None = None) -> dict:
    """All companies with real signals x all teams. Returns the run summary; `pair_scores` is updated in place."""
    t0 = db.now()
    top = top or config.MATCH_TOP_TEAMS
    with db.db() as con:
        teams = _team_models(con)
        comps = _company_models(con)
    if company_ids is not None:
        comps = {k: v for k, v in comps.items() if k in set(company_ids)}
    tids = [t for t, m in teams.items() if m["arch"]]
    bm = BM25([" ".join(teams[t]["text"]) for t in tids]) if tids else None
    n_pairs = n_prom = 0
    rows = []
    for cid, cm in comps.items():
        total = sum(cm["arch"].values()) or 1.0
        ts = bm.normalized(cm["text"]) if bm else []
        scored = []
        for i, tid in enumerate(tids):
            ta = teams[tid]["arch"]
            shared = {a: min(w, ta[a]) for a, w in cm["arch"].items() if a in ta}
            cov = sum(shared.values()) / total
            if not shared and ts[i] < 0.5:
                continue
            strength = 0.5 + 0.5 * cm["best_w"]
            score = (COVER_W * cov + TEXT_W * ts[i]) * strength
            scored.append((score, tid, cov, ts[i], shared))
        scored.sort(key=lambda r: -r[0])
        for score, tid, cov, tsim, shared in scored[:top]:
            promising = int(score >= config.MATCH_PROMISING and bool(shared))
            rows.append((cid, tid, round(score, 4), round(cov, 4), round(tsim, 4), json.dumps(sorted(shared, key=shared.get, reverse=True)[:8]), len(cm["needs"]),
                         _best_need(cm, teams[tid]["arch"]), promising))
            n_pairs += 1
            n_prom += promising
    with db.db() as con:
        for cid in comps:  # forget this company's old light pairs that fell out of its top list, but keep ones that already have a deep result
            con.execute("DELETE FROM pair_scores WHERE company_id=? AND deep_at IS NULL", (cid,))
        for r in rows:
            con.execute("""INSERT INTO pair_scores(company_id,team_id,light_score,coverage,text_sim,shared_json,n_signals,best_need_id,promising,light_at)
                           VALUES(?,?,?,?,?,?,?,?,?,?)
                           ON CONFLICT(company_id,team_id) DO UPDATE SET light_score=excluded.light_score, coverage=excluded.coverage, text_sim=excluded.text_sim,
                             shared_json=excluded.shared_json, n_signals=excluded.n_signals, best_need_id=excluded.best_need_id, promising=excluded.promising,
                             light_at=excluded.light_at""", r + (db.now(),))
        con.execute("INSERT INTO match_runs(kind,started,finished,status,n_companies,n_teams,n_pairs,n_promising,detail) VALUES('light',?,?,?,?,?,?,?,?)",
                    (t0, db.now(), "ok", len(comps), len(tids), n_pairs, n_prom, ""))
    return {"companies": len(comps), "teams": len(tids), "pairs": n_pairs, "promising": n_prom, "seconds": round(db.now() - t0, 2)}


def _today_start() -> float:
    d = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    return d.timestamp()


def deep_candidates(limit: int) -> list[dict]:
    cutoff = db.now() - config.MATCH_DEEP_RECHECK_DAYS * 86400
    want_llm = llm.available("match_plan") or llm.available("match_judge")
    with db.db() as con:
        rows = db.rows(con, "SELECT * FROM pair_scores WHERE promising=1 AND best_need_id IS NOT NULL ORDER BY light_score DESC")
    out = []
    for r in rows:
        d = json.loads(r["deep_detail"] or "{}") if r["deep_detail"] and str(r["deep_detail"]).startswith("{") else {}
        if r["deep_at"] is None:
            out.append(r)
        elif r["deep_status"] == "error" and db.now() - r["deep_at"] > 86400:
            out.append(r)
        elif r["deep_at"] < cutoff:
            out.append(r)
        elif want_llm and d.get("mode") == "heuristic":  # an AI model is available now: upgrade the earlier heuristic dig
            out.append(r)
        if len(out) >= limit:
            break
    return out


def deep(limit: int | None = None, use_llm: bool | None = None) -> dict:
    """Escalate promising pairs to the full matcher (AI when available), within the daily budget."""
    t0 = db.now()
    with db.db() as con:
        used = con.execute("SELECT COUNT(*) FROM pair_scores WHERE deep_at>=?", (_today_start(),)).fetchone()[0]
    left = max(0, config.MATCH_DEEP_PER_DAY - used)
    n = min(left, limit) if limit else left
    done = errors = 0
    notes: list[str] = []
    for r in deep_candidates(n) if n > 0 else []:
        try:
            res = matcher.run_match(need_id=r["best_need_id"], use_llm=use_llm)
            rank = next((x["rank"] for x in res["ranking"] if x["team_id"] == r["team_id"]), None)
            in_comp = any(m["team_id"] == r["team_id"] for m in res["composition"]["teams"])
            detail = {"mode": res["mode"], "quadrant": res["quadrant"], "priority": res["priority"], "team_rank": rank, "in_composition": in_comp,
                      "topic": (res.get("proposal") or {}).get("topic", ""), "warnings": res.get("warnings", [])[:3]}
            with db.db() as con:
                con.execute("UPDATE pair_scores SET deep_status='done', deep_match_id=?, deep_at=?, deep_score=?, deep_detail=? WHERE company_id=? AND team_id=?",
                            (res["match_id"], db.now(), res["priority"], json.dumps(detail, ensure_ascii=False), r["company_id"], r["team_id"]))
            done += 1
        except Exception as e:  # one failing pair never stops the cycle; it is retried after a day
            errors += 1
            notes.append(f'{r["company_id"]}/{r["team_id"]}: {type(e).__name__}: {e}'[:200])
            with db.db() as con:
                con.execute("UPDATE pair_scores SET deep_status='error', deep_at=?, deep_detail=? WHERE company_id=? AND team_id=?",
                            (db.now(), str(e)[:300], r["company_id"], r["team_id"]))
    with db.db() as con:
        nprom = con.execute("SELECT COUNT(*) FROM pair_scores WHERE promising=1").fetchone()[0]
        con.execute("INSERT INTO match_runs(kind,started,finished,status,n_pairs,n_promising,n_deep,detail) VALUES('deep',?,?,?,?,?,?,?)",
                    (t0, db.now(), "ok" if not errors else ("partial" if done else "failed"), done + errors, nprom, done, "; ".join(notes)[:900]))
    return {"deep_done": done, "errors": errors, "budget_left_today": max(0, left - done - errors), "notes": notes[:5]}


def run_cycle(light_first: bool = True) -> dict:
    out = {}
    if light_first:
        out["light"] = light()
    out["deep"] = deep()
    return out


# ------------------------------------------------------------------------------------------------------------ read side
def _pairs_sql(where: str, args: tuple, limit: int, order: str = "p.light_score DESC") -> list[dict]:
    with db.db() as con:
        rows = db.rows(con, f"""SELECT p.*, COALESCE(c.name_ja, c.name_en, p.company_id) AS company, c.sec_code, t.name_en AS team, t.pi, t.kind AS team_kind
                                FROM pair_scores p LEFT JOIN companies c ON c.id=p.company_id LEFT JOIN teams t ON t.id=p.team_id
                                {where} ORDER BY {order} LIMIT ?""", args + (limit,))
    for r in rows:
        r["shared"] = json.loads(r.pop("shared_json") or "[]")
        d = r.get("deep_detail") or ""
        r["deep"] = json.loads(d) if d.startswith("{") else ({"error": d} if d else None)
        r.pop("deep_detail", None)
    return rows


def pairs(team: str = "", company: str = "", promising: bool = False, review: str = "", limit: int = 100, min_score: float = 0.0) -> list[dict]:
    w, a = ["p.light_score>=?"], [min_score]
    if team:
        w.append("p.team_id=?"); a.append(team)
    if company:
        w.append("p.company_id=?"); a.append(company)
    if promising:
        w.append("p.promising=1")
    if review:
        w.append("p.review=?"); a.append(review)
    return _pairs_sql("WHERE " + " AND ".join(w), tuple(a), limit)


def set_review(company_id: str, team_id: str, review: str) -> bool:
    if review not in ("new", "seen", "starred", "dismissed"):
        raise ValueError("review must be new, seen, starred or dismissed")
    with db.db() as con:
        return con.execute("UPDATE pair_scores SET review=? WHERE company_id=? AND team_id=?", (review, company_id, team_id)).rowcount > 0


def status() -> dict:
    with db.db() as con:
        last = {k: db.rows(con, "SELECT * FROM match_runs WHERE kind=? ORDER BY id DESC LIMIT 1", (k,)) for k in ("light", "deep")}
        n = con.execute("SELECT COUNT(*) a, SUM(promising) p, SUM(deep_status='done') d, SUM(deep_status='error') e, COUNT(DISTINCT company_id) c, COUNT(DISTINCT team_id) t FROM pair_scores").fetchone()
        used = con.execute("SELECT COUNT(*) FROM pair_scores WHERE deep_at>=?", (_today_start(),)).fetchone()[0]
        recent = db.rows(con, "SELECT * FROM match_runs ORDER BY id DESC LIMIT 12")
    return {"last_light": last["light"][0] if last["light"] else None, "last_deep": last["deep"][0] if last["deep"] else None,
            "pairs": n["a"] or 0, "promising": n["p"] or 0, "deep_done": n["d"] or 0, "deep_errors": n["e"] or 0, "companies": n["c"] or 0, "teams": n["t"] or 0,
            "deep_today": used, "deep_budget": config.MATCH_DEEP_PER_DAY, "threshold": config.MATCH_PROMISING, "ai_available": bool(llm.available("match_plan") or llm.available("match_judge")),
            "recent_runs": recent}
