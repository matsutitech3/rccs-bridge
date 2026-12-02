"""Worker loop: runs the persistent scheduler (bridge/scheduler.py). Every job logs to `schedule` (last run, status) and the `runs` table;
how often external services are called is governed by bridge/netpolicy.py."""
import time
import traceback

from . import config, db, scheduler, search, settings, store


def main() -> None:
    db.init()
    store.seed()
    try:
        search.ensure_fresh()
    except Exception:
        traceback.print_exc()
    print("[worker] started; jobs:", ", ".join(scheduler.JOBS), flush=True)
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
