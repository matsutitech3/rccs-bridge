"""Periodic matchmaking between every R-CCS team/unit and every company that has real signals.

Two stages, each stamped with the time it ran:
  light  every company x every team, in memory and in seconds: archetype coverage (how much of the company's need profile the team's cards cover)
         blended with text similarity, scaled by the strength of the company's best evidence. The top few teams per company are kept in `pair_scores`.
  deep   a pair whose light score reaches MATCH_PROMISING, with at least one real shared archetype, is escalated automatically: the normal matcher
         (`matcher.run_match`, with the configured AI model when one is available, heuristic otherwise) is run on the company's most relevant real
         signal. A rolling hourly budget (MATCH_DEEP_PER_HOUR, spread over the wake-ups of the job) bounds the AI work. A pair that was dug and whose
         inputs (the team's cards, the company's strongest signals) are unchanged is redundant and skipped for MATCH_DEEP_RECHECK_DAYS; a significant
         change of either side (a different fingerprint), or an AI model becoming available after a heuristic dig, re-opens it at once.
Nothing here contacts anyone: results are leads for a human to review (`review`: new / seen / starred / dismissed).
Scores and the promising threshold are placeholders until calibrated with the replay harness.
"""
import hashlib
import json
import math
import time

from . import activity, config, db, llm, matcher, store
from .textutil import BM25

GRADE_W = matcher.GRADE_W
TEXT_W, COVER_W = 0.35, 0.65


def _fp(*parts) -> str:
    return hashlib.sha1(json.dumps(parts, ensure_ascii=False, default=str).encode()).hexdigest()[:16]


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
        m.setdefault("sig", []).append([c.get("id"), c.get("title"), c.get("summary"), c.get("trl"), c.get("status"), c.get("origin")])
    for m in by.values():  # significant = a card added, removed, retitled, re-summarised, re-graded or re-approved (not a re-harvest timestamp)
        m["fp"] = _fp(sorted(m.pop("sig"), key=lambda x: str(x[0])), sorted(a for a, w in m["arch"].items() if w >= config.MATCH_FP_ARCH_MIN))
    return by


def _company_models(con, hypotheses_for: tuple | list = ()) -> dict[str, dict]:
    """Per company with real (non-synthesized) signals: noisy-or archetype profile, strongest grade, and text of its best signals.
    `hypotheses_for`: companies a person asked about by name that have NO real signal yet; their synthetic hypotheses (grade E) are used so the pair can still be
    matched, and the result is labelled hypothesis-only. The scheduled passes never pass it."""
    rows = db.rows(con, "SELECT id, company_id, grade, title, text, archetypes_json FROM needs WHERE company_id IS NOT NULL AND synthetic=0 ORDER BY id DESC")
    if hypotheses_for:
        have = {r["company_id"] for r in rows}
        want = [c for c in hypotheses_for if c not in have]
        if want:
            q = ",".join("?" * len(want))
            rows += db.rows(con, f"SELECT id, company_id, grade, title, text, archetypes_json FROM needs WHERE company_id IN ({q}) AND synthetic=1 ORDER BY id DESC", tuple(want))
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
        top = sorted(m["needs"], key=lambda n: (-n["w"], -n["id"]))[:max(1, config.MATCH_FP_SIGNALS)]  # only the strongest signals count: a stray weak one is not a significant change
        m["fp"] = _fp([(n["id"], n["w"]) for n in sorted(top, key=lambda n: n["id"])])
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


def light(company_ids: list[str] | None = None, top: int | None = None, hypotheses: bool = False) -> dict:
    """All companies with real signals x all teams. Returns the run summary; `pair_scores` is updated in place."""
    t0 = db.now()
    top = top or config.MATCH_TOP_TEAMS
    with db.db() as con:
        teams = _team_models(con)
        comps = _company_models(con, tuple(company_ids or ()) if hypotheses else ())
    if company_ids is not None:
        comps = {k: v for k, v in comps.items() if k in set(company_ids)}
    tids = [t for t, m in teams.items() if m["arch"]]
    bm = BM25([" ".join(teams[t]["text"]) for t in tids]) if tids else None
    n_pairs = n_prom = 0
    rows = []
    activity.report("Scoring every company against every team", done=0, total=len(comps), pct=0, pct_to=90)
    for ci, (cid, cm) in enumerate(comps.items()):
        if ci % 20 == 0:
            activity.report(done=ci, total=len(comps), pct=90.0 * ci / max(1, len(comps)), pct_to=90.0 * (ci + 20) / max(1, len(comps)), message=f"{ci} / {len(comps)} companies", expected_s=1.5)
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
    activity.report("Saving pair scores", pct=92, pct_to=99)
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


def per_wakeup() -> int:
    """How many deep-dives one wake-up of the job may start: its share of the hourly budget (8 per hour, every 15 min -> 2)."""
    return max(1, math.ceil(config.MATCH_DEEP_PER_HOUR * config.deep_interval_hours())) if config.MATCH_DEEP_PER_HOUR > 0 else 0


def used_last_hour() -> int:
    with db.db() as con:
        return con.execute("SELECT COALESCE(SUM(n_pairs),0) FROM match_runs WHERE kind='deep' AND started>=?", (db.now() - 3600,)).fetchone()[0]


def deep_candidates(limit: int, stats: dict | None = None) -> list[dict]:
    """Pairs worth a (re-)dive now, most valuable first. Redundant pairs (dug, inputs unchanged, younger than the refresh interval) are counted in
    stats['redundant'] and skipped."""
    now = db.now()
    cutoff = now - config.MATCH_DEEP_RECHECK_DAYS * 86400
    want_llm = llm.available("match_plan") or llm.available("match_judge")
    with db.db() as con:
        teams, comps = _team_models(con), _company_models(con)
        rows = db.rows(con, "SELECT * FROM pair_scores WHERE promising=1 AND best_need_id IS NOT NULL ORDER BY light_score DESC")
    ranked, baseline = [], []
    st = stats if stats is not None else {}
    st.update(redundant=0, changed=0, fresh=0, stale=0, retry=0, upgrade=0)
    for r in rows:
        d = json.loads(r["deep_detail"] or "{}") if r["deep_detail"] and str(r["deep_detail"]).startswith("{") else {}
        fp = _fp(teams.get(r["team_id"], {}).get("fp"), comps.get(r["company_id"], {}).get("fp"))
        r["_fp"] = fp
        if r["deep_at"] is None:
            ranked.append((0, r)); st["fresh"] += 1; continue
        if r["deep_status"] == "error":
            if now - r["deep_at"] > config.MATCH_DEEP_RETRY_HOURS * 3600:
                ranked.append((2, r)); st["retry"] += 1
            continue
        if r.get("deep_fp") is None:  # dug before fingerprints existed: take today's inputs as the baseline instead of re-digging everything
            baseline.append((fp, r["company_id"], r["team_id"]))
            r["deep_fp"] = fp
        if r["deep_fp"] != fp and now - r["deep_at"] > config.MATCH_DEEP_CHANGE_GAP_HOURS * 3600:
            ranked.append((1, r)); st["changed"] += 1
        elif want_llm and d.get("mode") == "heuristic":
            ranked.append((3, r)); st["upgrade"] += 1
        elif r["deep_at"] < cutoff:
            ranked.append((4, r)); st["stale"] += 1
        else:
            st["redundant"] += 1
    if baseline:
        with db.db() as con:
            con.executemany("UPDATE pair_scores SET deep_fp=? WHERE company_id=? AND team_id=? AND deep_fp IS NULL", baseline)
    ranked.sort(key=lambda x: (x[0], -x[1]["light_score"]))
    return [r for _, r in ranked[:limit]]


def deep(limit: int | None = None, use_llm: bool | None = None) -> dict:
    """Escalate promising pairs to the full matcher (AI when available), within the rolling hourly budget."""
    t0 = db.now()
    used = used_last_hour()
    left = max(0, config.MATCH_DEEP_PER_HOUR - used)
    n = min(left, limit) if limit else left
    stats: dict = {}
    done = errors = 0
    notes: list[str] = []
    cands = deep_candidates(n, stats) if n > 0 else []
    exp = activity.expected("pair:deep", 22)
    activity.report("AI deep-dive on promising pairs" if cands else "Nothing to dive into (all pairs redundant or budget used)", done=0, total=len(cands), pct=0 if cands else 100,
                    pct_to=100.0 / max(1, len(cands)) if cands else 100, expected_s=exp, message=f"{len(cands)} pair(s) queued · {stats.get('redundant', 0)} skipped as redundant")
    for i, r in enumerate(cands):
        activity.report(f"Pair {i + 1} of {len(cands)}: {r['company_id']} × {r['team_id']}", done=i, total=len(cands), expected_s=exp,
                        message=f"{done} done, {errors} failed")
        tp = time.time()
        try:
            with activity.slot(100.0 * i / len(cands), 100.0 * (i + 1) / len(cands), f"Pair {i + 1}/{len(cands)} {r['company_id']} × {r['team_id']}"):
                res = matcher.run_match(need_id=r["best_need_id"], use_llm=use_llm)
            activity.learn("pair:deep", time.time() - tp)
            _store_deep(res, r, r["_fp"])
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
                    (t0, db.now(), "ok" if not errors else ("partial" if done else "failed"), done + errors, nprom, done, (f'redundant {stats.get("redundant", 0)}, changed {stats.get("changed", 0)}; ' + "; ".join(notes))[:900]))
    return {"deep_done": done, "errors": errors, "budget_left_hour": max(0, left - done - errors), "redundant": stats.get("redundant", 0), "notes": notes[:5]}


def _store_deep(res: dict, r: dict, fp: str, hypothesis_only: bool = False) -> dict:
    rank = next((x["rank"] for x in res["ranking"] if x["team_id"] == r["team_id"]), None)
    in_comp = any(m["team_id"] == r["team_id"] for m in res["composition"]["teams"])
    detail = {"mode": res["mode"], "quadrant": res["quadrant"], "priority": res["priority"], "team_rank": rank, "in_composition": in_comp,
              "topic": (res.get("proposal") or {}).get("topic", ""), "warnings": res.get("warnings", [])[:3]}
    if hypothesis_only:
        detail["hypothesis_only"] = True
    with db.db() as con:
        con.execute("UPDATE pair_scores SET deep_status='done', deep_match_id=?, deep_at=?, deep_score=?, deep_detail=?, deep_fp=? WHERE company_id=? AND team_id=?",
                    (res["match_id"], db.now(), res["priority"], json.dumps(detail, ensure_ascii=False), fp, r["company_id"], r["team_id"]))
    return detail


def deep_pair(company_id: str, team_id: str, use_llm: bool | None = True) -> dict:
    """On-demand full match for ONE pair (the 'AI match' button). Always runs: it ignores the redundancy skip and is not held back by the hourly
    budget (a person asked for it), but it is recorded in match_runs so it shows in the hourly count. Nothing is sent to anyone."""
    t0 = db.now()
    with db.db() as con:
        r = con.execute("SELECT * FROM pair_scores WHERE company_id=? AND team_id=?", (company_id, team_id)).fetchone()
        teams, comps = _team_models(con), _company_models(con)
    if r is None:
        raise KeyError(f"pair {company_id} / {team_id} not found")
    r = dict(r)
    cm = comps.get(company_id)
    nid = r.get("best_need_id") or (_best_need(cm, teams.get(team_id, {}).get("arch", {})) if cm else None)
    if nid is None:
        raise ValueError("this company has no usable signal yet, so there is nothing to match; run enrichment or discovery for it first")
    fp = _fp(teams.get(team_id, {}).get("fp"), (cm or {}).get("fp"))
    try:
        res = matcher.run_match(need_id=nid, use_llm=use_llm)
        r["best_need_id"] = nid
        detail = _store_deep(res, r, fp, hypothesis_only=cm is None)
        status, n_err = "ok", 0
    except Exception as e:
        with db.db() as con:
            con.execute("UPDATE pair_scores SET deep_status='error', deep_at=?, deep_detail=? WHERE company_id=? AND team_id=?", (db.now(), str(e)[:300], company_id, team_id))
            con.execute("INSERT INTO match_runs(kind,started,finished,status,n_pairs,n_deep,detail) VALUES('deep',?,?,'failed',1,0,?)", (t0, db.now(), f"manual {company_id}/{team_id}: {e}"[:300]))
        raise
    with db.db() as con:
        con.execute("INSERT INTO match_runs(kind,started,finished,status,n_pairs,n_deep,detail) VALUES('deep',?,?,?,1,1,?)", (t0, db.now(), status, f"manual {company_id}/{team_id}"))
    activity.learn("pair:deep", db.now() - t0)
    return {"company_id": company_id, "team_id": team_id, "match_id": res["match_id"], "mode": detail["mode"], "quadrant": detail["quadrant"],
            "priority": detail["priority"], "team_rank": detail["team_rank"], "topic": detail["topic"], "seconds": round(db.now() - t0, 1),
            "llm_used": res.get("llm_used") or {}, "warnings": res.get("warnings", [])[:3]}


def run_for(company_id: str = "", team_id: str = "", stage: str = "light", limit: int = 5) -> dict:
    """On-demand matchmaking for one company or one team. stage 'light' re-scores its pairs (no AI, no network); 'deep' runs the full AI match on
    its best `limit` promising pairs right now (manual: ignores the redundancy skip and the hourly budget)."""
    if not company_id and not team_id:
        raise ValueError("give a company_id or a team_id")
    out: dict = {}
    if stage in ("light", "both"):
        out["light"] = light([company_id]) if company_id else light()  # a team's pairs live in each company's top list, so a team re-score is a light pass
    if stage in ("deep", "both"):
        if company_id and not team_id:
            with db.db() as con:
                have = con.execute("SELECT COUNT(*) FROM pair_scores WHERE company_id=?", (company_id,)).fetchone()[0]
            if not have:  # nothing to match yet: fetch what can be fetched for this company, score it, and say plainly what is missing
                from . import discovery
                activity.report("This company has no matches yet: fetching its data first", pct=1, pct_to=30, expected_s=30)
                with activity.slot(0, 35, "Fetching data"):
                    out["fetch"] = discovery.fetch_company(company_id)
                activity.report("Scoring the company against every team", pct=35, pct_to=40, expected_s=2)
                out["light"] = light([company_id], hypotheses=True)
                if not out["fetch"].get("real_signals"):
                    out["notes"] = [f"{out['fetch']['company']} has no real signal (only industry hypotheses): matched on the hypothesis, so treat the result as a starting point. "
                                    + "; ".join(out["fetch"]["notes"][:3])]
        with db.db() as con:
            where, args = ("company_id=?", (company_id,)) if company_id else ("team_id=?", (team_id,))
            if company_id and team_id:
                where, args = "company_id=? AND team_id=?", (company_id, team_id)
            rows = db.rows(con, f"SELECT company_id, team_id FROM pair_scores WHERE {where} AND (promising=1 OR best_need_id IS NOT NULL) ORDER BY light_score DESC LIMIT ?", args + (max(1, min(limit, 20)),))
        done, errs = 0, []
        exp = activity.expected("pair:deep", 22)
        base = 40.0 if "fetch" in out else 0.0   # the data-fetching phase of a company without data takes the first 40% of the bar
        span = lambda k: base + (100.0 - base) * k / max(1, len(rows))
        for i, r in enumerate(rows):
            activity.report(f"Pair {i + 1} of {len(rows)}: {r['company_id']} × {r['team_id']}", done=i, total=len(rows), pct=span(i), pct_to=span(i + 1), expected_s=exp, message=f"{done} done, {len(errs)} failed")
            try:
                with activity.slot(span(i), span(i + 1), f"Pair {i + 1}/{len(rows)} {r['company_id']} × {r['team_id']}"):
                    deep_pair(r["company_id"], r["team_id"])
                done += 1
            except Exception as e:
                errs.append(f'{r["company_id"]}/{r["team_id"]}: {e}'[:160])
        out["deep"] = {"deep_done": done, "errors": errs, "pairs": len(rows)}
        if not rows:
            out.setdefault("notes", []).append("No pair could be built: the company has no signal at all, or no R-CCS team shares a theme with it. Fetch more data (Settings: OpenAlex key, web search, EDINET key) and try again.")
    return out


def _queue_stats() -> dict:
    st: dict = {}
    deep_candidates(10**6, st)
    return st


def run_cycle(light_first: bool = True) -> dict:
    out = {}
    if light_first:
        out["light"] = light()
    out["deep"] = deep()
    return out


# ------------------------------------------------------------------------------------------------------------ read side
def _pairs_sql(where: str, args: tuple, limit: int, order: str = "p.light_score DESC") -> list[dict]:
    with db.db() as con:
        rows = db.rows(con, f"""SELECT p.*, COALESCE(c.name_ja, c.name_en, p.company_id) AS company, c.sec_code, c.website, t.name_en AS team, t.pi, t.kind AS team_kind, t.url AS team_url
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
        recent = db.rows(con, "SELECT * FROM match_runs ORDER BY id DESC LIMIT 12")
    return {"last_light": last["light"][0] if last["light"] else None, "last_deep": last["deep"][0] if last["deep"] else None,
            "pairs": n["a"] or 0, "promising": n["p"] or 0, "deep_done": n["d"] or 0, "deep_errors": n["e"] or 0, "companies": n["c"] or 0, "teams": n["t"] or 0,
            "deep_hour": used_last_hour(), "deep_budget": config.MATCH_DEEP_PER_HOUR, "deep_interval": config.MATCH_DEEP_INTERVAL,
            "deep_refresh_days": config.MATCH_DEEP_RECHECK_DAYS, "deep_queue": _queue_stats(), "threshold": config.MATCH_PROMISING, "ai_available": bool(llm.available("match_plan") or llm.available("match_judge")),
            "recent_runs": recent}
