"""S3 matcher: retrieve -> fit analysis -> team composition -> topic + PoC plan -> scores.

Two modes:
  heuristic  (default, no API key): deterministic, fully explainable; text from templates.
  llm        topic / plan / judge scores written by the configured model; heuristics are still computed and kept.
Weights and thresholds are PLACEHOLDERS to be calibrated with the replay harness (bridge replay).
"""
import functools
import json
import math
import time
from datetime import date, datetime

from . import activity, archetypes, config, db, llm, store, teamintel
from .textutil import BM25

GRADE_W = {"A": 1.0, "B": 0.85, "C": 0.65, "D": 0.45, "E": 0.25}
GATE_MIN_COVERAGE = 0.25


# ---------------------------------------------------------------- capability side
@functools.lru_cache(maxsize=512)
def _cap_weights_cached(text: str, declared: tuple) -> tuple:
    w = {a: 1.0 for a in declared}
    for a, s in archetypes.tag(text).items():
        w.setdefault(a, round(0.6 * s, 3))
    return tuple(w.items())


def _cap_weights(c: dict) -> dict[str, float]:
    """A card's archetype weights: declared ones 1.0, keyword-tagged ones 0.6 x score. Cached per card text: tagging 52 cards cost 0.3 s per call, which made
    the Prospects page (one call per company) take 14-50 s on a real database."""
    text = f'{c["title"]} {c["summary"]} {c.get("title_ja","")} {c.get("summary_ja","")}'
    return dict(_cap_weights_cached(text, tuple(c["archetypes"])))


@functools.lru_cache(maxsize=4)
def _bm25_for(texts: tuple) -> BM25:
    return BM25(list(texts))


def _age_months(c: dict) -> float | None:
    lv = c.get("last_verified")
    if not lv:
        return None
    try:
        d = datetime.strptime(lv, "%Y-%m-%d").date()
    except ValueError:
        return None
    return max(0.0, (date.today() - d).days / 30.4)


def _freshness(c: dict) -> float:
    """Approved+recent = 1.0; decays by half every 12 months beyond the freshness window; drafts are discounted."""
    if c["status"] != "approved":
        return 0.8
    age = _age_months(c) or 0.0
    return 0.5 ** (max(0.0, age - config.FRESHNESS_MONTHS) / 12.0)


def _cap_text(c: dict) -> str:
    return " ".join([c["title"], c["summary"], c.get("title_ja", ""), c.get("summary_ja", ""), c.get("demonstrated_scale", ""),
                     c["team_name"], c.get("team_name_ja", "")])


# ---------------------------------------------------------------- retrieval + fit
def rank_capabilities(need_text: str, need_arch: dict[str, float], caps: list[dict], use_archetypes: bool = True) -> list[dict]:
    bm = _bm25_for(tuple(_cap_text(c) for c in caps))
    text_sim = bm.normalized(need_text)
    total_need = sum(need_arch.values()) or 1.0
    out = []
    for c, ts in zip(caps, text_sim):
        cw = _cap_weights(c)
        shared = {a: min(w, cw[a]) for a, w in need_arch.items() if a in cw}
        coverage = sum(shared.values()) / total_need if use_archetypes else 0.0
        maturity = c["trl"] / 9.0
        fit = (0.55 * coverage + 0.30 * ts + 0.15 * maturity) if use_archetypes else ts
        fit *= _freshness(c)
        out.append({"cap": c, "fit": fit, "coverage": coverage, "text_sim": ts, "shared": sorted(shared, key=shared.get, reverse=True),
                    "cap_weights": cw})
    out.sort(key=lambda r: r["fit"], reverse=True)
    return out


def best_per_team(ranked: list[dict], need_arch: dict[str, float] | None = None) -> list[dict]:
    """Aggregate capability-level fits to team level: a team covers the union of its cards' archetypes."""
    groups: dict[str, list[dict]] = {}
    for r in ranked:
        groups.setdefault(r["cap"]["team_id"], []).append(r)
    total = (sum(need_arch.values()) or 1.0) if need_arch is not None else None
    out = []
    for tid, rs in groups.items():
        best = max(rs, key=lambda r: r["fit"])
        if need_arch is None:  # text-only baseline: team = its best card
            out.append(best)
            continue
        tw: dict[str, float] = {}
        for r in rs:
            for a, w in r["cap_weights"].items():
                tw[a] = max(tw.get(a, 0.0), w)
        shared = {a: min(w, tw[a]) for a, w in need_arch.items() if a in tw}
        cov = sum(shared.values()) / total
        ts = max(r["text_sim"] for r in rs)
        maturity = max(r["cap"]["trl"] for r in rs if r["shared"] or r is best) / 9.0
        fit = (0.55 * cov + 0.30 * ts + 0.15 * maturity) * _freshness(best["cap"])
        used = [r for r in sorted(rs, key=lambda r: r["fit"], reverse=True) if r["shared"]][:2] or [best]
        out.append({"cap": best["cap"], "caps_used": [u["cap"] for u in used], "fit": fit, "coverage": cov, "text_sim": ts,
                    "shared": sorted(shared, key=shared.get, reverse=True), "cap_weights": tw})
    out.sort(key=lambda r: r["fit"], reverse=True)
    return out


def compose(need_arch: dict[str, float], ranked: list[dict], max_teams: int = 3, min_gain: float = 0.12) -> dict:
    """Greedy set cover over need archetypes. Lead = best team; add partners that cover what the lead leaves uncovered."""
    teams = ranked if ranked and "caps_used" in ranked[0] else best_per_team(ranked, need_arch)
    if not teams or teams[0]["fit"] <= 0:
        return {"members": [], "covered": [], "uncovered": sorted(need_arch), "coverage": 0.0}
    total = sum(need_arch.values()) or 1.0
    chosen, covered = [teams[0]], {a: teams[0]["cap_weights"][a] for a in teams[0]["shared"]}
    while len(chosen) < max_teams:
        best, best_gain = None, 0.0
        for t in teams:
            if t in chosen:
                continue
            gain = sum(max(0.0, min(need_arch[a], t["cap_weights"].get(a, 0.0)) - covered.get(a, 0.0)) for a in need_arch) / total
            if gain > best_gain:
                best, best_gain = t, gain
        if not best or best_gain < min_gain:
            break
        chosen.append(best)
        for a in need_arch:
            covered[a] = max(covered.get(a, 0.0), min(need_arch[a], best["cap_weights"].get(a, 0.0)))
    cov = sum(min(need_arch[a], covered.get(a, 0.0)) for a in need_arch) / total
    return {"members": chosen, "covered": sorted(a for a in need_arch if covered.get(a, 0) > 0),
            "uncovered": sorted(a for a in need_arch if covered.get(a, 0) == 0), "coverage": round(cov, 3)}


# ---------------------------------------------------------------- scoring (heuristic proxies; weights to be calibrated)
def heuristic_scores(need: dict, comp: dict, evidence_counts: dict[str, int]) -> dict:
    members = comp["members"]
    cov = comp["coverage"]
    grade_w = GRADE_W.get(need.get("grade", "D"), 0.45)
    mean_trl = sum(m["cap"]["trl"] for m in members) / len(members) if members else 0
    fit = members[0]["fit"] if members else 0.0
    ev = sum(evidence_counts.get(m["cap"]["team_id"], 0) for m in members)
    # Scientific value: harder/earlier-stage problems that the composition still covers, backed by publication evidence
    S = 100 * (0.40 * cov + 0.30 * (1 - mean_trl / 9) + 0.15 * min(1.0, len(members) / 3) + 0.15 * min(1.0, ev / 20))
    # Industry value: how well-evidenced the need is, how well covered, how mature the assets are
    I = 100 * (0.45 * grade_w + 0.35 * cov + 0.20 * mean_trl / 9)
    # Financial proxy (NOT rNPV): company R&D spend if known (log scale, 100M..100B JPY), discounted by coverage
    spend = need.get("rd_spend_jpy_m")
    scale = 0.5 if not spend else min(1.0, max(0.0, (math.log10(max(spend, 1)) - 2.0) / 3.0))
    F = 100 * (0.6 * scale + 0.4 * cov)
    # Strategic: multi-team composition + strong fit = bigger programme potential
    St = 100 * (0.5 * min(1.0, fit * 1.5) + 0.5 * min(1.0, (len(members) - 1) / 2 if members else 0))
    gate = 1.0 if cov >= GATE_MIN_COVERAGE else 0.0
    return {"S": round(S, 1), "I": round(I, 1), "F": round(F, 1), "St": round(St, 1), "gate": gate, "judge": "heuristic"}


def priority(sc: dict) -> float:
    w = config.WEIGHTS
    return round(sc["gate"] * (w["S"] * sc["S"] + w["I"] * sc["I"] + w["F"] * sc["F"] + w["St"] * sc["St"]), 1)


def quadrant(sc: dict) -> str:
    if not sc["gate"]:
        return "Gate failed (coverage too low)"
    hi_s, hi_i = sc["S"] >= 60, sc["I"] >= 60
    return {(True, True): "Flagship", (True, False): "Science bet", (False, True): "Service deal", (False, False): "Park"}[(hi_s, hi_i)]


# ---------------------------------------------------------------- text generation
def _names(aids):
    A = archetypes.load()
    return [A[a]["name_en"] for a in aids if a in A]


def heuristic_topic(need: dict, comp: dict) -> dict:
    m = comp["members"]
    lead = m[0]["cap"]
    caps = "; ".join(c["title"] for x in m for c in x.get("caps_used", [x["cap"]]))
    a_cov = _names(comp["covered"])
    a_gap = _names(comp["uncovered"])
    title = f'{need.get("title") or "Need"}: {lead["team_name"]}' + (f' + {len(m)-1} partner team(s)' if len(m) > 1 else "")
    rationale = (f'Need archetypes covered by this composition: {", ".join(a_cov) or "none"}. '
                 f'Not covered: {", ".join(a_gap) or "none"}. Assets used: {caps}.')
    plan = {
        "variant": "A: proof of concept",
        "duration_months": 6,
        "phases": [
            {"name": "M0-1 Scoping", "work": "Joint workshop; agree target quantity of interest, baseline workflow and success metric; NDA and data-handling terms."},
            {"name": "M1-4 Pilot", "work": f'Run the lead capability ({lead["title"]}) on a reduced-scale instance of the company problem; '
                                          + ("partner teams supply the uncovered archetypes; " if len(m) > 1 else "") + "weekly metric review."},
            {"name": "M4-6 Evaluation", "work": "Compare against the company baseline on the agreed metric; write the go/no-go memo and a scale-up estimate (nodes, node-hours)."},
        ],
        "deliverables": ["Scoped problem statement and metric", "Pilot results on agreed benchmark", "Go/no-go memo with scale-up cost"],
        "risks": [c["constraints"] for x in m for c in x.get("caps_used", [x["cap"]]) if c.get("constraints")] + (
            [f"Gap archetypes without a team: {', '.join(a_gap)}"] if a_gap else []),
        "mode": "template",
    }
    return {"topic": title, "rationale": rationale, "plan": plan}


SYS_TOPIC = """You are the matchmaking analyst for RIKEN R-CCS. Given an industry need and a set of R-CCS capability cards,
propose ONE concrete R&D topic and a proof-of-concept plan. Use ONLY facts in the cards; never invent results, scale or
partners. Flag gaps honestly. Reply with a JSON object: {"topic": str, "topic_ja": str, "rationale": str,
"plan": {"variant":"A: proof of concept","duration_months":int,"phases":[{"name":str,"work":str}],
"deliverables":[str],"risks":[str]}}"""

SYS_JUDGE = """You are an independent evaluator of R&D proposals. Score the proposal 0-100 on S (scientific value), I (industry
value), F (financial value / business opportunity), St (strategic value for R-CCS), strictly from the evidence given.
Do not reward length. Reply with JSON: {"S":n,"I":n,"F":n,"St":n,"justification":str}"""


# a model that answers with the wrong JSON shape must degrade to the heuristic like an unreachable one, never fail the whole match
SOFT = (llm.LLMError, KeyError, TypeError, ValueError, AttributeError)


def _llm_topic(need: dict, comp: dict, base: dict) -> dict:
    cards = [{"team": c["team_name"], "pi": c["pi"], "title": c["title"], "summary": c["summary"],
              "scale": c["demonstrated_scale"], "trl": c["trl"], "constraints": c["constraints"],
              "status": c["status"]} for m in comp["members"] for c in m.get("caps_used", [m["cap"]])]
    user = json.dumps({"need": {k: need.get(k) for k in ("company", "sector", "title", "text", "grade")},
                       "covered_archetypes": _names(comp["covered"]), "uncovered_archetypes": _names(comp["uncovered"]),
                       "capability_cards": cards}, ensure_ascii=False)
    out = llm.chat_json(SYS_TOPIC, user, task="match_plan")
    plan = out.get("plan") or base["plan"]
    plan["mode"] = "llm"
    return {"topic": out.get("topic", base["topic"]), "topic_ja": out.get("topic_ja", ""),
            "rationale": out.get("rationale", base["rationale"]), "plan": plan}


def _llm_judge(need: dict, topic: dict, comp: dict, heur: dict) -> dict:
    user = json.dumps({"need": {k: need.get(k) for k in ("company", "sector", "title", "text", "grade")},
                       "proposal": topic, "coverage": comp["coverage"]}, ensure_ascii=False)
    j = llm.chat_json(SYS_JUDGE, user, model=config.LLM_JUDGE_MODEL or None, task="match_judge")
    clamp = lambda v: round(max(0.0, min(100.0, float(v))), 1)
    return {"S": clamp(j["S"]), "I": clamp(j["I"]), "F": clamp(j["F"]), "St": clamp(j["St"]), "gate": heur["gate"],
            "judge": "llm:" + (llm.describe("match_judge")["model"] if llm.describe("match_judge")["source"] == "routed" else llm.effective_model(config.LLM_JUDGE_MODEL or None)), "justification": j.get("justification", "")}


# ---------------------------------------------------------------- public entry point
def run_match(need_text: str = "", need_id: int | None = None, k: int = 10, use_llm: bool | None = None,
              max_teams: int = 3) -> dict:
    with db.db() as con:
        need = None
        if need_id is not None:
            r = con.execute("SELECT * FROM needs WHERE id=?", (need_id,)).fetchone()
            if not r:
                raise KeyError(f"need {need_id} not found")
            need = dict(r)
            need["archetypes"] = json.loads(need.pop("archetypes_json") or "{}")
            need_text = f'{need["title"]}\n{need["text"]}'
        else:
            need = {"id": None, "title": need_text.strip().split("\n")[0][:120], "text": need_text, "grade": "D", "company": "", "sector": "",
                    "archetypes": archetypes.tag(need_text), "rd_spend_jpy_m": None}
        caps = store.load_capabilities(con)
        ev = {r["team_id"]: r["n"] for r in con.execute("SELECT team_id, COUNT(*) n FROM evidence GROUP BY team_id")}
    if not caps:
        raise RuntimeError("no capability cards loaded; run seed")
    activity.report("Ranking research capabilities against the need", pct=3, pct_to=15, expected_s=1)
    na = need["archetypes"]
    ranked = rank_capabilities(need_text, na, caps)
    teams = best_per_team(ranked, na)
    activity.report("Composing the team and scoring (heuristic)", pct=15, pct_to=22, expected_s=1)
    comp = compose(na, teams, max_teams=max_teams)
    heur = heuristic_scores(need, comp, ev)
    topic = heuristic_topic(need, comp) if comp["members"] else {"topic": "No credible match", "rationale": "No capability covers any archetype.", "plan": None}
    mode, warnings = "heuristic", []
    scores = dict(heur)
    any_llm = llm.available("match_plan") or llm.available("match_judge")
    want_llm = any_llm if use_llm is None else use_llm
    used: dict = {}
    if want_llm and comp["members"] and any_llm:
        d1, d2 = llm.describe("match_plan"), llm.describe("match_judge")
        used = {"plan": d1["name"], "judge": d2["name"]}
        k1, k2 = "llm:match_plan:" + d1["name"], "llm:match_judge:" + d2["name"]
        e1, e2 = activity.expected(k1, 18), activity.expected(k2, 6)
        activity.report(f"{d1['name']} is writing the R&D topic and PoC plan", pct=22, pct_to=70, expected_s=e1, model=d1["name"])
        t0 = time.time()
        try:
            topic = _llm_topic(need, comp, topic)
            mode = "llm"
            activity.learn(k1, time.time() - t0)
        except SOFT as e:
            warnings.append(f"LLM topic step failed, kept the heuristic topic: {e}")
        activity.report(f"{d2['name']} is scoring S / I / F / St", pct=70, pct_to=95, expected_s=e2, model=d2["name"])
        t0 = time.time()
        try:
            scores = _llm_judge(need, topic, comp, heur)
            mode = "llm"
            activity.learn(k2, time.time() - t0)
        except SOFT as e:
            warnings.append(f"LLM scoring step failed, kept heuristic scores: {e}")
    elif use_llm and not any_llm:
        warnings.append("LLM requested but none is configured (.env BRIDGE_LLM_* or a routed AI provider); heuristic mode used.")
    result = {
        "need": {k: need.get(k) for k in ("id", "company", "sector", "title", "grade", "synthetic", "url")},
        "need_archetypes": {a: s for a, s in na.items()},
        "need_archetype_names": _names(na),
        "mode": mode, "warnings": warnings, "llm_used": used,
        "ranking": [{"rank": i + 1, "team_id": r["cap"]["team_id"], "team": r["cap"]["team_name"], "pi": r["cap"]["pi"],
                     "capability_id": r["cap"]["id"], "capability": r["cap"]["title"], "capabilities_used": [c["title"] for c in r.get("caps_used", [r["cap"]])], "fit": round(r["fit"], 3),
                     "coverage": round(r["coverage"], 3), "text_sim": round(r["text_sim"], 3),
                     "shared_archetypes": _names(r["shared"]), "status": r["cap"]["status"], "trl": r["cap"]["trl"]}
                    for i, r in enumerate(teams[:k])],
        "composition": {"teams": [{"team_id": m["cap"]["team_id"], "team": m["cap"]["team_name"], "pi": m["cap"]["pi"],
                                   "capability": m["cap"]["title"], "capabilities_used": [c["title"] for c in m.get("caps_used", [m["cap"]])],
                                   "recent_work": teamintel.recent_for(m["cap"]["team_id"], list(need["archetypes"]))} for m in comp["members"]],
                        "coverage": comp["coverage"], "covered": _names(comp["covered"]), "uncovered": _names(comp["uncovered"])},
        "proposal": topic,
        "scores": scores, "heuristic_scores": heur,
        "priority": priority(scores), "quadrant": quadrant(scores),
        "notes": "Scores in heuristic mode are transparent proxies, not rNPV; weights are placeholders pending replay calibration.",
    }
    activity.report("Saving the match", pct=95, pct_to=99, expected_s=1)
    with db.db() as con:
        cur = con.execute("INSERT INTO matches(need_id,need_text,mode,result_json,created_at) VALUES(?,?,?,?,?)",
                          (need_id, need_text[:4000], mode, json.dumps(result, ensure_ascii=False), db.now()))
        result["match_id"] = cur.lastrowid
    return result


def search_capabilities(q: str, k: int = 10) -> list[dict]:
    with db.db() as con:
        caps = store.load_capabilities(con)
    if not caps:
        return []
    ranked = rank_capabilities(q, archetypes.tag(q), caps)
    out = []
    for r in ranked[:k]:
        c = r["cap"]
        out.append({"id": c["id"], "team": c["team_name"], "pi": c["pi"], "title": c["title"], "summary": c["summary"],
                    "trl": c["trl"], "status": c["status"], "score": round(r["fit"], 3)})
    return out


def search_needs(q: str, k: int = 10) -> list[dict]:
    with db.db() as con:
        needs = store.load_needs(con)
    if not needs:
        return []
    bm = BM25([f'{n["company"]} {n["sector"]} {n["title"]} {n["text"]}' for n in needs])
    sc = bm.normalized(q)
    idx = sorted(range(len(needs)), key=lambda i: sc[i], reverse=True)[:k]
    return [{"id": needs[i]["id"], "company": needs[i]["company"], "sector": needs[i]["sector"], "title": needs[i]["title"],
             "grade": needs[i]["grade"], "source": needs[i]["source"], "synthetic": bool(needs[i]["synthetic"]),
             "snippet": needs[i]["text"][:240], "score": round(sc[i], 3)} for i in idx if sc[i] > 0]
