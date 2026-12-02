"""CLI:  docker compose exec api python -m bridge.cli <command>"""
import argparse
import json
from datetime import date, timedelta

from . import db, matcher, replay, store


def main() -> None:
    p = argparse.ArgumentParser(prog="bridge")
    sp = p.add_subparsers(dest="cmd", required=True)
    s = sp.add_parser("seed"); s.add_argument("--force", action="store_true")
    sp.add_parser("stats")
    sp.add_parser("llm-test")
    sp.add_parser("purge-synthetic")
    sp.add_parser("ingest-arxiv")
    e = sp.add_parser("ingest-edinet"); e.add_argument("--from", dest="start", required=True); e.add_argument("--to", dest="end", default=date.today().isoformat())
    sp.add_parser("universe-refresh"); sp.add_parser("universe-load"); sp.add_parser("universe-track"); sp.add_parser("universe-status")
    d = sp.add_parser("discover"); d.add_argument("--sources", default=""); d.add_argument("--per-day", type=int, default=0)
    pr = sp.add_parser("prospects"); pr.add_argument("-n", type=int, default=20); pr.add_argument("--hypotheses", action="store_true")
    h = sp.add_parser("hypotheses"); h.add_argument("-n", type=int, default=10)
    tr = sp.add_parser("teams-refresh"); tr.add_argument("--sources", default=""); tr.add_argument("--teams", default=""); tr.add_argument("--llm", action="store_true")
    en = sp.add_parser("enrich", help="company links/profile/news: one company (id or securities code) or the daily cycle")
    en.add_argument("company", nargs="?", default=""); en.add_argument("--sources", default=""); en.add_argument("--per-day", type=int, default=0)
    eb = sp.add_parser("edinet-backfill", help="scan EDINET for annual reports of tracked companies (financials + R&D text)"); eb.add_argument("--months", type=int, default=12)
    sp.add_parser("labs-discover")
    sq = sp.add_parser("search", help="full-text search over teams, cards, papers, companies, needs, news"); sq.add_argument("query"); sq.add_argument("--kinds", default=""); sq.add_argument("-n", type=int, default=5)
    sp.add_parser("org-seed", help="register all R-CCS divisions/teams/units from data/org.yaml")
    sp.add_parser("schedule", help="every periodic job: last run, status, next due; per-host request counts")
    sr = sp.add_parser("schedule-run", help="run one periodic job now"); sr.add_argument("job")
    mm = sp.add_parser("matchmake", help="team x company matchmaking: light pass, AI deep-dive for promising pairs"); mm.add_argument("stage", nargs="?", default="both", choices=["light", "deep", "both"])
    mp = sp.add_parser("pairs", help="list matched team-company pairs"); mp.add_argument("--team", default=""); mp.add_argument("--company", default=""); mp.add_argument("--promising", action="store_true"); mp.add_argument("-n", type=int, default=20)
    isch = sp.add_parser("import-scholar"); isch.add_argument("team_id"); isch.add_argument("file", help="Scholar profile export (.csv) or BibTeX (.bib)")
    ps = sp.add_parser("proposals"); ps.add_argument("--team", default="")
    dc = sp.add_parser("decide"); dc.add_argument("proposal_id", type=int); dc.add_argument("--accept", action="store_true"); dc.add_argument("--reject", action="store_true"); dc.add_argument("--by", required=True)
    vs = sp.add_parser("verify-source"); vs.add_argument("team_id"); vs.add_argument("kind"); vs.add_argument("ref")
    i = sp.add_parser("import-needs"); i.add_argument("csv"); i.add_argument("--source", default="manual")
    a = sp.add_parser("approve"); a.add_argument("capability_id"); a.add_argument("--by", required=True)
    a2 = sp.add_parser("approve-all"); a2.add_argument("--by", required=True)
    m = sp.add_parser("match"); m.add_argument("text"); m.add_argument("-k", type=int, default=5); m.add_argument("--llm", action="store_true")
    r = sp.add_parser("replay"); r.add_argument("file", nargs="?", default="/app/data/replay_example.yaml")
    x = sp.add_parser("export-rating"); x.add_argument("--needs", required=True, help="comma-separated need ids"); x.add_argument("--out", default="rating_sheet.csv"); x.add_argument("--key", default="rating_key.json")
    args = p.parse_args()
    db.init()
    if args.cmd == "seed":
        print(store.seed(args.force))
    elif args.cmd == "stats":
        with db.db() as con:
            print({t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("teams", "capabilities", "needs", "evidence", "matches", "feedback", "companies", "company_profiles")})
    elif args.cmd == "llm-test":
        from . import llm
        print(json.dumps(llm.ping(), ensure_ascii=False, indent=1))
    elif args.cmd == "purge-synthetic":
        with db.db() as con:
            print("deleted", con.execute("DELETE FROM needs WHERE synthetic=1").rowcount)
    elif args.cmd == "ingest-arxiv":
        from .collectors import arxiv
        print(arxiv.ingest())
    elif args.cmd == "ingest-edinet":
        from .collectors import edinet
        print(edinet.ingest(date.fromisoformat(args.start), date.fromisoformat(args.end)))
    elif args.cmd == "universe-refresh":
        from . import universe
        print(json.dumps({**universe.refresh(), "tracking": universe.apply_tracking()}, ensure_ascii=False, indent=1))
    elif args.cmd == "universe-load":
        from . import universe
        print(json.dumps({"loaded": universe.load_local(), "tracking": universe.apply_tracking()}, ensure_ascii=False, indent=1))
    elif args.cmd == "universe-track":
        from . import universe
        print(universe.apply_tracking())
    elif args.cmd == "universe-status":
        from . import discovery
        print(json.dumps(discovery.universe_status(), ensure_ascii=False, indent=1))
    elif args.cmd == "discover":
        from . import discovery
        src = [x for x in args.sources.split(",") if x] or None
        print(json.dumps(discovery.run_cycle(sources=src, per_day=args.per_day or None), ensure_ascii=False, indent=1))
    elif args.cmd == "prospects":
        from . import discovery
        for r in discovery.prospects(args.n, args.hypotheses):
            tag = "HYPOTHESIS-ONLY" if r["hypothesis_only"] else f'real={r["n_real"]}'
            print(f'{r["score"]:.3f}  {r["sec_code"]}  {r["company"]}  [{r["industry"]}]  grade {r["best_grade"]}  {tag}  -> {r["top_team"]}  {",".join(r["top_archetypes"])}')
    elif args.cmd == "hypotheses":
        from . import discovery
        print(discovery.llm_hypotheses(args.n))
    elif args.cmd == "teams-refresh":
        from . import teamintel
        print(json.dumps(teamintel.run([x for x in args.sources.split(",") if x] or None, [x for x in args.teams.split(",") if x] or None, force=True, with_llm=args.llm), ensure_ascii=False, indent=1))
    elif args.cmd == "labs-discover":
        from .collectors import teampages
        for l in teampages.discover_labs():
            print(("registered " if l["registered"] else "NEW        "), l["abbr"], l["name"], l["url"])
    elif args.cmd == "import-scholar":
        from .collectors import scholarly
        print("new items:", scholarly.import_scholar_file(args.team_id, args.file))
    elif args.cmd == "proposals":
        from . import teamintel
        for p in teamintel.list_proposals(args.team or None):
            print(f'#{p["id"]} {p["team_id"]} {p["kind"]} -> {p["capability_id"]}: {p["rationale"]}')
    elif args.cmd == "decide":
        from . import teamintel
        if args.accept == args.reject:
            raise SystemExit("choose exactly one of --accept / --reject")
        print(teamintel.decide(args.proposal_id, args.accept, args.by))
    elif args.cmd == "enrich":
        from .collectors import companyintel
        if args.company:
            with db.db() as con:
                rows = db.rows(con, "SELECT * FROM companies WHERE id=? OR sec_code=? OR sec_code=? OR name_ja=?", (args.company, args.company, args.company + "0", args.company))
            if not rows:
                raise SystemExit("company not found (use the id, the securities code or the exact Japanese name)")
            res = companyintel.enrich(rows[0], [x for x in args.sources.split(",") if x] or list(companyintel.SOURCES))
            for k, v in res.items():
                print(f'{k:10} {v["status"]:8} links+{v["new_links"]} facts {v["facts"]} news+{v["news"]}  {v["detail"]}')
        else:
            print(json.dumps(companyintel.run_cycle(args.per_day or None), ensure_ascii=False, indent=1))
    elif args.cmd == "search":
        from . import search
        r = search.search(args.query, [x for x in args.kinds.split(",") if x] or None, per_kind=args.n)
        print(f'{r["total"]} hits in {r["took_ms"]} ms' + (" (relaxed to any word)" if r["relaxed"] else ""))
        for g in r["groups"]:
            print(f'\n== {g["label"]}: {g["n"]}')
            for it in g["items"]:
                print(f'  {it["ref"]:<22} {it["title"][:70]}')
    elif args.cmd == "org-seed":
        from . import org
        print(org.seed())
    elif args.cmd == "schedule":
        from . import netpolicy, scheduler
        from datetime import datetime
        f = lambda t: datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M") if t else "-"  # noqa: E731
        for j in scheduler.status():
            print(f'{j["job"]:12} {"on " if j["enabled"] else "OFF"} every {j["interval_hours"]:>6}h  last {f(j["last_start"])}  next {f(j["next_due"])}  {j["last_status"] or "-":8} {j["label"]}')
        print()
        for h_ in netpolicy.status():
            print(f'{h_["host"]:34} today {h_["today"]:>4}/{h_["daily_cap"]:<5} gap {h_["min_interval_s"]:g}s  back-off until {f(h_["backoff_until"])}')
    elif args.cmd == "schedule-run":
        from . import scheduler
        print(json.dumps(scheduler.run_job(args.job), ensure_ascii=False, indent=1, default=str))
    elif args.cmd == "matchmake":
        from . import matchmaker
        print(json.dumps(matchmaker.light() if args.stage == "light" else matchmaker.deep() if args.stage == "deep" else matchmaker.run_cycle(), ensure_ascii=False, indent=1))
    elif args.cmd == "pairs":
        from . import matchmaker
        for r in matchmaker.pairs(args.team, args.company, args.promising, limit=args.n):
            dp = (r.get("deep") or {}).get("quadrant", "")
            print(f'{r["light_score"]:.3f} {"*" if r["promising"] else " "} {r["company"][:22]:<22} <-> {r["team"][:44]:<44} deep:{dp or "-"}')
    elif args.cmd == "edinet-backfill":
        from .collectors import edinet
        print(edinet.ingest(date.today() - timedelta(days=int(args.months * 30.5)), date.today()))
    elif args.cmd == "verify-source":
        with db.db() as con:
            print("updated", con.execute("UPDATE team_sources SET verified=1 WHERE team_id=? AND kind=? AND ref=?", (args.team_id, args.kind, args.ref)).rowcount)
    elif args.cmd == "import-needs":
        print("imported", store.import_needs_csv(args.csv, args.source))
    elif args.cmd == "approve":
        print(store.approve(args.capability_id, args.by))
    elif args.cmd == "approve-all":
        with db.db() as con:
            ids = [r[0] for r in con.execute("SELECT id FROM capabilities WHERE status!='approved' AND COALESCE(origin,'curated')!='page_auto'")]  # auto-drafted cards need their own PI's review
        print("approved", sum(store.approve(i, args.by) for i in ids))
    elif args.cmd == "match":
        res = matcher.run_match(need_text=args.text, k=args.k, use_llm=args.llm or None)
        print(json.dumps(res, ensure_ascii=False, indent=1))
    elif args.cmd == "replay":
        print(json.dumps(replay.evaluate(args.file), ensure_ascii=False, indent=1))
    elif args.cmd == "export-rating":
        replay.export_rating_sheet([int(i) for i in args.needs.split(",")], args.out, args.key)
        print("wrote", args.out, args.key)


if __name__ == "__main__":
    main()
