"""Live progress of everything that runs in the background, shared by the API process and the worker process (v0.5.8).

Every long action (an AI match of one pair, the deep-dive cycle, a news run, enrichment ...) records its state in the `activity` table:
which step it is on, how many items are done of how many, which AI model is working, and how long that step usually takes. The UI polls
`/api/activity` and draws a progress bar for each running item, so nobody stares at a silent button any more. The table is a status board
only: nothing here triggers work and nothing is sent anywhere.

Usage inside a job:  with activity.track("match:JP-1/t1", "AI match JP-1 x t1") as a: ... activity.report("Scoring", pct_to=80, expected_s=20)
`report()` finds the running item of the current thread, so deep code (matcher, matchmaker) needs no extra arguments.
"""
import json
import threading
import time
from contextlib import contextmanager

from . import db

_local = threading.local()
ROLE = "api"  # the worker process sets this to "worker" so a restart only clears its own items
STALL_S = 600  # a running item that has not reported for this long is shown as stalled (and marked failed if its process is gone)
DEFAULTS = {"llm": 20.0, "default": 8.0}


def _ensure() -> None:
    with db.db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS activity(
            id TEXT PRIMARY KEY, label TEXT, state TEXT, step TEXT, done INTEGER, total INTEGER, pct REAL, pct_to REAL, message TEXT, model TEXT,
            started REAL, step_started REAL, expected_s REAL, updated REAL, finished REAL, result TEXT, error TEXT, kind TEXT, pid INTEGER)""")
        con.execute("CREATE TABLE IF NOT EXISTS step_stats(key TEXT PRIMARY KEY, avg_s REAL, n INTEGER, updated REAL)")


_ready = False


def _db():
    global _ready
    if not _ready:
        _ensure()
        _ready = True
    return db.db()


# ------------------------------------------------------------------------------------------------ learned step durations
def expected(key: str, default: float | None = None) -> float:
    """How long a kind of step usually takes (moving average of earlier runs), so a bar can fill at the right speed."""
    with _db() as con:
        r = con.execute("SELECT avg_s FROM step_stats WHERE key=?", (key,)).fetchone()
    return float(r["avg_s"]) if r and r["avg_s"] else float(default if default is not None else DEFAULTS["default"])


def learn(key: str, seconds: float) -> None:
    if seconds <= 0:
        return
    with _db() as con:
        r = con.execute("SELECT avg_s, n FROM step_stats WHERE key=?", (key,)).fetchone()
        if r:
            n = min(int(r["n"] or 0) + 1, 20)
            avg = r["avg_s"] + (seconds - r["avg_s"]) / n
        else:
            n, avg = 1, seconds
        con.execute("INSERT OR REPLACE INTO step_stats(key,avg_s,n,updated) VALUES(?,?,?,?)", (key, round(avg, 2), n, time.time()))


# ------------------------------------------------------------------------------------------------ writing
def begin(aid: str, label: str, *, total: int | None = None, kind: str = "job", model: str = "") -> str:
    now = time.time()
    with _db() as con:
        con.execute("""INSERT OR REPLACE INTO activity(id,label,state,step,done,total,pct,pct_to,message,model,started,step_started,expected_s,updated,finished,result,error,kind,pid)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL,NULL,?,?)""",
                    (aid, label, "running", "Starting", 0, total, 0.0, 0.0, "", model, now, now, None, now, kind, ROLE))
    return aid


def update(aid: str, step: str | None = None, *, done: int | None = None, total: int | None = None, pct: float | None = None, pct_to: float | None = None,
           message: str | None = None, model: str | None = None, expected_s: float | None = None) -> None:
    """Move the bar. `pct` is where the bar stands now, `pct_to` where it will be when the current step ends; the UI fills smoothly between the two
    over `expected_s` seconds. Items counted as done/total (pairs, companies) set pct from the counts when no pct is given."""
    now = time.time()
    sets, args = ["updated=?"], [now]
    if step is not None:
        sets += ["step=?", "step_started=?"]
        args += [step, now]
    if done is not None:
        sets.append("done=?")
        args.append(int(done))
    if total is not None:
        sets.append("total=?")
        args.append(int(total))
    if pct is None and done is not None and total:
        pct = 100.0 * done / max(1, total)
        pct_to = pct_to if pct_to is not None else min(100.0, 100.0 * (done + 1) / max(1, total))
    if pct is not None:
        sets.append("pct=?")
        args.append(round(float(pct), 1))
        if pct_to is None:
            pct_to = pct
    if pct_to is not None:
        sets.append("pct_to=?")
        args.append(round(float(pct_to), 1))
    if message is not None:
        sets.append("message=?")
        args.append(message[:300])
    if model is not None:
        sets.append("model=?")
        args.append(model[:120])
    if expected_s is not None:
        sets.append("expected_s=?")
        args.append(float(expected_s))
    args.append(aid)
    with _db() as con:
        con.execute(f"UPDATE activity SET {', '.join(sets)} WHERE id=?", args)


def end(aid: str, result=None, error: str | None = None) -> None:
    now = time.time()
    with _db() as con:
        if not error:
            con.execute("UPDATE activity SET done=total WHERE id=? AND total IS NOT NULL", (aid,))
        con.execute("UPDATE activity SET state=?, finished=?, updated=?, pct=?, pct_to=?, error=?, result=?, step=? WHERE id=?",
                    ("failed" if error else "done", now, now, 100.0 if not error else None, 100.0 if not error else None, (error or "")[:400] or None,
                     json.dumps(result, ensure_ascii=False, default=str)[:1500] if result is not None else None, "Failed" if error else "Done", aid))


def current() -> str | None:
    return getattr(_local, "aid", None)


@contextmanager
def slot(lo: float, hi: float, prefix: str = ""):
    """Inside a multi-item job: the percentages reported by the code of ONE item (0-100) are squeezed into [lo, hi] of the whole bar, and the step
    text is prefixed with `prefix` ("Pair 2 of 5 · ..."), so a per-pair match inside a 5-pair job moves the whole bar forward, not back to 0."""
    prev = getattr(_local, "slot", None)
    _local.slot = (lo, hi, prefix)
    try:
        yield
    finally:
        _local.slot = prev


def report(step: str | None = None, **kw) -> None:
    """Progress report for the running item of this thread; silently nothing when the code runs outside a tracked job (tests, scripts)."""
    aid = current()
    if not aid:
        return
    sl = getattr(_local, "slot", None)
    if sl:
        lo, hi, prefix = sl
        for k in ("pct", "pct_to"):
            if kw.get(k) is not None:
                kw[k] = lo + (hi - lo) * float(kw[k]) / 100.0
        kw.pop("done", None)
        kw.pop("total", None)
        if step is not None and prefix:
            step = f"{prefix} · {step}"
    try:
        update(aid, step, **kw)
    except Exception:  # a progress board must never break the work it describes
        pass


@contextmanager
def track(aid: str, label: str, *, total: int | None = None, kind: str = "job", model: str = ""):
    """Run a block as a tracked activity of this thread. Nested use keeps the outer item (the inner block only reports into it)."""
    outer = current()
    if outer:
        yield outer
        return
    try:
        begin(aid, label, total=total, kind=kind, model=model)
    except Exception:
        yield None
        return
    _local.aid = aid
    try:
        yield aid
    except BaseException as e:
        try:
            end(aid, error=f"{type(e).__name__}: {e}")
        except Exception:
            pass
        raise
    else:
        # the block's return value is recorded by the caller through finish(); a plain exit means done
        try:
            if _state(aid) == "running":
                end(aid)
        except Exception:
            pass
    finally:
        _local.aid = None


@contextmanager
def adopt(aid: str):
    """Like track() for an item that was already created with begin() by the caller (jobs.start creates it before the thread starts, so a client
    polling right after the request never sees 'no such activity')."""
    _local.aid = aid
    try:
        yield aid
    except BaseException as e:
        try:
            end(aid, error=f"{type(e).__name__}: {e}")
        except Exception:
            pass
        raise
    else:
        try:
            if _state(aid) == "running":
                end(aid)
        except Exception:
            pass
    finally:
        _local.aid = None


def finish(result=None) -> None:
    """Record the result of the current item (shown in the UI when it completes)."""
    aid = current()
    if aid:
        try:
            end(aid, result=result)
        except Exception:
            pass


def _state(aid: str) -> str | None:
    with _db() as con:
        r = con.execute("SELECT state FROM activity WHERE id=?", (aid,)).fetchone()
    return r["state"] if r else None


# ------------------------------------------------------------------------------------------------ reading
def _view(r: dict, now: float) -> dict:
    d = dict(r)
    try:
        d["result"] = json.loads(d["result"]) if d.get("result") else None
    except Exception:
        pass
    d["now"] = now
    d["elapsed_s"] = round((d["finished"] or now) - d["started"], 1)
    d["idle_s"] = round(now - (d["updated"] or now), 1) if d["state"] == "running" else 0
    d["stalled"] = d["state"] == "running" and d["idle_s"] > STALL_S
    return d


def listing(recent_s: float = 90) -> list[dict]:
    """Running items plus those finished in the last `recent_s` seconds, running first."""
    now = time.time()
    with _db() as con:
        rows = db.rows(con, "SELECT * FROM activity WHERE state='running' OR finished>? ORDER BY (state='running') DESC, started DESC LIMIT 60", (now - recent_s,))
    return [_view(r, now) for r in rows]


def get(aid: str) -> dict | None:
    with _db() as con:
        r = con.execute("SELECT * FROM activity WHERE id=?", (aid,)).fetchone()
    return _view(dict(r), time.time()) if r else None


def reset_stale(role: str | None = None) -> int:
    """At process start: items of that process (api | worker) still marked running belong to a process that no longer exists."""
    with _db() as con:
        return con.execute("UPDATE activity SET state='failed', error='interrupted: the service was restarted', finished=?, step='Failed' WHERE state='running' AND pid=?",
                           (time.time(), role or ROLE)).rowcount


def prune(keep_days: float = 3) -> None:
    with _db() as con:
        con.execute("DELETE FROM activity WHERE state!='running' AND finished<?", (time.time() - keep_days * 86400,))
