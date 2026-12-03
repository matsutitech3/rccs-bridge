"""Tiny in-process background jobs for long actions started from the UI (batch enrichment, EDINET backfill).

One job per name at a time; progress and result are kept in memory (the work itself is recorded in the `runs` table by the callee).
"""
import threading
import time
import traceback

from . import activity

_jobs: dict[str, dict] = {}
_lock = threading.Lock()


def start(name: str, fn, *args, label: str = "", total: int | None = None, **kw) -> dict:
    with _lock:
        cur = _jobs.get(name)
        if cur and cur["state"] == "running":
            return {**cur, "already_running": True}
        job = {"name": name, "state": "running", "started": time.time(), "finished": None, "result": None, "error": None}
        _jobs[name] = job

    aid = name  # the progress board (activity table) uses the job name as its id; scheduler jobs track themselves under "job:<name>"
    if not name.startswith("job:"):
        try:
            activity.begin(aid, label or name, total=total)  # created before the thread starts: a poll right after the request must find it
        except Exception:
            pass

    def run():
        try:
            if name.startswith("job:"):
                job["result"] = fn(*args, **kw)
            else:
                with activity.adopt(aid):
                    job["result"] = fn(*args, **kw)
                    activity.finish(job["result"])
            job["state"] = "done"
        except Exception as e:
            traceback.print_exc()
            job["error"], job["state"] = f"{type(e).__name__}: {e}"[:400], "failed"
        job["finished"] = time.time()

    threading.Thread(target=run, daemon=True, name=f"job-{name}").start()
    return job


def status() -> dict:
    with _lock:
        return {k: dict(v) for k, v in _jobs.items()}
