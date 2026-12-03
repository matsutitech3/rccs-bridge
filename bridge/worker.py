"""Worker loop: runs the persistent scheduler (bridge/scheduler.py). Every job logs to `schedule` (last run, status) and the `runs` table;
how often external services are called is governed by bridge/netpolicy.py."""
import faulthandler
import time
import traceback

from . import activity, config, db, scheduler, search, settings, store


def main() -> None:
    faulthandler.enable()                      # fatal signals print a stack trace
    faulthandler.dump_traceback_later(1800, repeat=True)  # a stack dump every 30 min shows where a stuck job waits
    activity.ROLE = "worker"
    db.init()
    store.seed()
    try:
        search.ensure_fresh()
    except Exception:
        traceback.print_exc()
    activity.reset_stale("worker")
    n = scheduler.reset_stale()
    print("[worker] started; jobs:", ", ".join(scheduler.JOBS), f"({n} interrupted job(s) will be re-run)" if n else "", flush=True)
    while True:
        try:
            settings.apply()  # keys saved in the UI take effect without a restart
        except Exception:
            traceback.print_exc()
        try:
            for r in scheduler.tick():
                print(f"[worker] {r['job']}: {r['status']} in {r['seconds']}s", flush=True)
        except Exception:
            traceback.print_exc()
        time.sleep(config.WORKER_POLL_SECONDS)


if __name__ == "__main__":
    main()
