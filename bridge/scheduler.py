"""Persistent job scheduler for the worker: every periodic update of the system, with the time each one last ran.

Each job has an interval and its last start/end/status in the `schedule` table, so a restart does not re-fire everything and the UI can show
"updated at ..." for each kind of data. Jobs are deliberately small slices (a few teams, a few companies per run); how fast external services are
called is governed separately and strictly by `netpolicy` (spacing, daily caps, back-off), so a slice just stops early when a host asks it to wait.
"""
import json
import math
import time
import traceback
from datetime import date, timedelta

from . import activity, config, db, netpolicy


def _teams():
    """Pages first (a team never read before is read at once, up to 50 per run, each spaced by the host policy), then papers in small slices."""
    from . import teamintel
    with db.db() as con:
        never = con.execute("SELECT COUNT(*) FROM teams t WHERE NOT EXISTS(SELECT 1 FROM team_checks k WHERE k.team_id=t.id AND k.source='pages')").fetchone()[0]
    pages = teamintel.run(sources=["pages"], limit=min(50, max(never, config.TEAMS_PER_CYCLE)))
    rest = teamintel.run(sources=[s for s in teamintel.SOURCES if s != "pages"], limit=config.TEAMS_PER_CYCLE)
    return {"pages": pages.get("pages"), "papers": {k: v for k, v in rest.items() if isinstance(v, dict)}, "proposals_created": pages.get("proposals_created", 0) + rest.get("proposals_created", 0)}


def _enrich():
    from .collectors import companyintel
    return companyintel.run_cycle(per_day=max(1, math.ceil(config.ENRICH_PER_DAY / 4)))


def _discovery():
    from . import discovery
    return discovery.run_cycle(per_day=max(1, math.ceil(config.DISCOVERY_COMPANIES_PER_DAY / 4)))


def _edinet():
    from .collectors import edinet
    if not config.EDINET_API_KEY:
        return {"skipped": "EDINET_API_KEY not set"}
    return edinet.ingest(date.today() - timedelta(days=2), date.today())


def _universe():
    from . import universe
    r = universe.refresh()
    return {"loaded": r.get("loaded"), "errors": r.get("errors"), "tracking": universe.apply_tracking()}


def _reindex():
    from . import search
    return search.ensure_fresh()


def _media():
    from . import media
    return media.run_cycle()


def _news():
    from . import newsroom
    return newsroom.run_cycle()


def _match_light():
    from . import matchmaker
    return matchmaker.light()


def _match_deep():
    from . import matchmaker
    return matchmaker.deep(limit=matchmaker.per_wakeup())


# name: (label, default interval in hours, function, enabled by default)
JOBS: dict[str, tuple[str, float, callable, bool]] = {
    "teams":      ("R-CCS teams and units: pages, papers", 1.0, _teams, True),
    "companies":  ("Company enrichment: links, profile, financials, news", 6.0, _enrich, True),
    "discovery":  ("Company need discovery", 6.0, _discovery, True),
    "edinet":     ("EDINET new filings", 24.0, _edinet, True),
    "universe":   ("Company registry (JPX + EDINET lists)", 24.0 * 30, _universe, True),
    "match_light": ("Matchmaking: lightweight pass over all pairs", 24.0, _match_light, True),
    "match_deep": ("Matchmaking: AI deep-dive on promising pairs", 0.25, _match_deep, True),
    "media":      ("Pictures: R-CCS banners, team portraits, company logos", 1.0, _media, True),
    "news":       ("R-CCS news, press releases and Fugaku research highlights", 6.0, _news, True),
    "reindex":    ("Search index", 1.0, _reindex, True),
}


def _interval(name: str, row) -> float:
    default = JOBS[name][1]
    if name == "edinet":
        default = config.WORKER_EDINET_HOURS
    elif name == "universe":
        default = config.UNIVERSE_REFRESH_DAYS * 24
    elif name == "match_light":
        default = config.MATCH_LIGHT_HOURS
    elif name == "match_deep":
        return config.deep_interval_hours()  # chosen in Settings → Matchmaking
    return (row["interval_s"] / 3600.0) if row and row["interval_s"] else default


def _row(con, name):
    return con.execute("SELECT * FROM schedule WHERE job=?", (name,)).fetchone()


def _finish(name: str, t0: float, status: str, detail: str) -> None:
    with db.db() as con:
        con.execute("UPDATE schedule SET last_end=?, last_status=?, last_detail=? WHERE job=?", (db.now(), status, detail, name))
        con.execute("INSERT INTO runs(kind,started,finished,status,detail) VALUES(?,?,?,?,?)", (f"job:{name}", t0, db.now(), status, detail[:2000]))


def run_job(name: str) -> dict:
    """Run one job now (also used by the 'run now' buttons). Records start/end/status in `schedule` and a line in `runs`."""
    if name not in JOBS:
        raise KeyError(name)
    t0 = db.now()
    with db.db() as con:
        con.execute("INSERT INTO schedule(job,last_start,last_status) VALUES(?,?,'running') ON CONFLICT(job) DO UPDATE SET last_start=excluded.last_start, last_status='running'", (name, t0))
    print(f"[scheduler] {name}: start", flush=True)
    try:
        with activity.track(f"job:{name}", JOBS[name][0], kind="job"):
            res = JOBS[name][2]()
            activity.finish(res)
        status, detail = "ok", json.dumps(res, ensure_ascii=False, default=str)[:1500]
    except netpolicy.RateLimited as e:
        status, detail, res = "waiting", f"stopped early, will retry next time: {e}", {"waiting": str(e)}
    except BaseException as e:  # also non-Exception failures: the job must never be left 'running' without a trace
        traceback.print_exc()
        status, detail, res = "error", f"{type(e).__name__}: {e}"[:600], {"error": str(e)}
        if isinstance(e, (KeyboardInterrupt, SystemExit)):
            _finish(name, t0, status, detail)
            raise
    _finish(name, t0, status, detail)
    print(f"[scheduler] {name}: {status} in {db.now() - t0:.1f}s", flush=True)
    return {"job": name, "status": status, "seconds": round(db.now() - t0, 1), "result": res}


def reset_stale() -> int:
    """Called once when the worker starts: a job still marked 'running' belonged to a process that no longer exists (restart, update), so it is
    marked 'interrupted' and becomes due again at once instead of blocking for an hour."""
    with db.db() as con:
        return con.execute("UPDATE schedule SET last_status='interrupted', last_end=?, last_detail='the worker was restarted while this job was running' WHERE last_status='running'",
                           (db.now(),)).rowcount


def due_jobs(now: float | None = None) -> list[str]:
    now = now or time.time()
    out = []
    with db.db() as con:
        for name in JOBS:
            r = _row(con, name)
            if r and not r["enabled"]:
                continue
            if r and r["last_status"] == "running" and r["last_start"] and now - r["last_start"] < 3600:
                continue  # another process is on it (a stale 'running' older than an hour is retried)
            if r and r["last_status"] == "interrupted":
                out.append(name)
            elif not r or not r["last_start"] or now - r["last_start"] >= _interval(name, r) * 3600:
                out.append(name)
    return out


def tick() -> list[dict]:
    """Run every due job once, in the order of JOBS. Called by the worker loop."""
    return [run_job(n) for n in due_jobs()]


def status() -> list[dict]:
    now = time.time()
    out = []
    with db.db() as con:
        for name, (label, _, _, default_on) in JOBS.items():
            r = _row(con, name)
            iv = _interval(name, r)
            last = r["last_start"] if r else None
            enabled = bool(r["enabled"]) if r else default_on
            out.append({"job": name, "label": label, "interval_hours": round(iv, 2), "enabled": enabled, "last_start": last, "last_end": r["last_end"] if r else None,
                        "last_status": r["last_status"] if r else None, "last_detail": (r["last_detail"] if r else None),
                        "next_due": (last + iv * 3600) if (last and enabled) else (now if enabled else None)})
    return out


def configure(name: str, enabled: bool | None = None, interval_hours: float | None = None) -> dict:
    if name not in JOBS:
        raise KeyError(name)
    if interval_hours is not None and interval_hours < 0.25:
        raise ValueError("interval must be at least 15 minutes")
    if interval_hours is not None and name == "match_deep":  # the interval of this job lives in Settings (a fixed menu): take the nearest entry
        from . import settings
        settings.save({"MATCH_DEEP_INTERVAL": min(config.DEEP_INTERVALS, key=lambda k: abs(config.DEEP_INTERVALS[k] - interval_hours))})
    with db.db() as con:
        con.execute("INSERT OR IGNORE INTO schedule(job) VALUES(?)", (name,))
        if enabled is not None:
            con.execute("UPDATE schedule SET enabled=? WHERE job=?", (int(enabled), name))
        if interval_hours is not None:
            con.execute("UPDATE schedule SET interval_s=? WHERE job=?", (None if name == "match_deep" else interval_hours * 3600, name))
    return next(s for s in status() if s["job"] == name)
