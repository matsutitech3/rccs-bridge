"""Replay harness (the key experiment): given pre-engagement need text, does the system rank the real team in its top-k?
Compares the full matcher (archetypes + BM25) with baseline B1 (BM25 text only, no archetypes)."""
import json
import random

import yaml

from . import archetypes, db, matcher, store


def _rank_ids(text: str, use_arch: bool, caps) -> list[str]:
    na = archetypes.tag(text)
    ranked = matcher.rank_capabilities(text, na, caps, use_archetypes=use_arch)
    return [r["cap"]["team_id"] for r in matcher.best_per_team(ranked, na if use_arch else None)]


def evaluate(path: str, ks=(1, 3, 10)) -> dict:
    cases = yaml.safe_load(open(path, encoding="utf-8-sig"))["cases"]
    with db.db() as con:
        caps = store.load_capabilities(con)
    res = {"n": len(cases), "system": {}, "baseline_text_only": {}, "cases": []}
    for name, use in (("system", True), ("baseline_text_only", False)):
        hits = {k: 0 for k in ks}
        rr = 0.0
        for c in cases:
            truth = set(c["truth_teams"])
            order = _rank_ids(c["need_text"], use, caps)
            pos = next((i + 1 for i, t in enumerate(order) if t in truth), None)
            for k in ks:
                hits[k] += int(pos is not None and pos <= k)
            rr += 1.0 / pos if pos else 0.0
            if use:
                res["cases"].append({"id": c["id"], "truth": sorted(truth), "first_correct_rank": pos, "top3": order[:3]})
        res[name] = {f"hit@{k}": round(hits[k] / len(cases), 3) for k in ks}
        res[name]["MRR"] = round(rr / len(cases), 3)
    res["chance_hit@3"] = round(min(1.0, 3 / max(1, len({t for c in cases for t in c['truth_teams']} | {r['team_id'] for r in caps}))), 3)
    return res


def export_rating_sheet(need_ids: list[int], out_csv: str, out_key: str, k: int = 5, seed: int = 7) -> None:
    """Blind rating: for each need, pool system top-k and text-only baseline top-k, shuffle, hide the source."""
    import csv
    rng = random.Random(seed)
    key = []
    with db.db() as con:
        caps = store.load_capabilities(con)
        needs = {n["id"]: n for n in store.load_needs(con)}
    with open(out_csv, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["need_id", "company", "need_title", "need_text", "candidate_team", "rating_0to3_worth_a_meeting", "comment"])
        for nid in need_ids:
            n = needs[nid]
            text = f'{n["title"]}\n{n["text"]}'
            sysr = _rank_ids(text, True, caps)[:k]
            base = _rank_ids(text, False, caps)[:k]
            pool = list(dict.fromkeys(sysr + base))
            rng.shuffle(pool)
            names = {c["team_id"]: c["team_name"] for c in caps}
            for t in pool:
                w.writerow([nid, n["company"], n["title"], n["text"][:500], names[t], "", ""])
                key.append({"need_id": nid, "team": t, "in_system_topk": t in sysr, "in_baseline_topk": t in base})
    json.dump(key, open(out_key, "w"), indent=1)
