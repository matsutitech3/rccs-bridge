"""Scheduler loop: periodic ingestion. Runs in its own container; every job logs to the `runs` table."""
import time
import traceback
from datetime import date, timedelta

from . import config, db, discovery, settings, store, teamintel, universe


def main() -> None:
    db.init()
    store.seed()
    last = {"arxiv": 0.0, "edinet": 0.0, "universe": 0.0, "discovery": 0.0, "enrich": 0.0, "teams": 0.0}
    print("[worker] started", flush=True)
    while True:
        try:
            settings.apply()  # keys saved in the UI take effect without a restart
        except Exception:
            traceback.print_exc()
        now = time.time()
        if config.ARXIV_ENABLED and now - last["arxiv"] > config.WORKER_ARXIV_HOURS * 3600:
            last["arxiv"] = now
            try:
                from .collectors import arxiv
                print("[worker] arxiv:", arxiv.ingest(), flush=True)
            except Exception:
                traceback.print_exc()
        if config.EDINET_API_KEY and now - last["edinet"] > config.WORKER_EDINET_HOURS * 3600:
            last["edinet"] = now
            try:
                from .collectors import edinet
                print("[worker] edinet:", edinet.ingest(date.today() - timedelta(days=2), date.today()), flush=True)
            except Exception:
                traceback.print_exc()
        if now - last["universe"] > config.UNIVERSE_REFRESH_DAYS * 86400:
            last["universe"] = now
            try:
                r = universe.refresh()
                print("[worker] universe:", r.get("loaded"), r.get("errors"), universe.apply_tracking(), flush=True)
            except Exception:
                traceback.print_exc()
        if now - last["discovery"] > 24 * 3600:
            last["discovery"] = now
            try:
                print("[worker] discovery:", discovery.run_cycle(), flush=True)
            except Exception:
                traceback.print_exc()
        if now - last["enrich"] > 24 * 3600:
            last["enrich"] = now
            try:
                from .collectors import companyintel
                print("[worker] company enrichment:", companyintel.run_cycle(), flush=True)
            except Exception:
                traceback.print_exc()
        if now - last["teams"] > 24 * 3600:
            last["teams"] = now
            try:
                print("[worker] team intel:", teamintel.run(), flush=True)
            except Exception:
                traceback.print_exc()
        time.sleep(config.WORKER_POLL_SECONDS)


if __name__ == "__main__":
    main()
