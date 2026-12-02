"""Politeness towards external services: per-host minimum spacing, daily request caps and back-off after 429/503, shared by every process.

All collectors build their HTTP clients with `netpolicy.Client`. Before each request (each redirect hop too) a slot is reserved in the `host_limits`
table (so the API container and the worker container share one budget); the caller sleeps until its slot. A host over its daily cap, or in back-off,
raises `RateLimited` (a transport error), which every collector already records as an ordinary failure and retries on the next cycle.
Limits are conservative defaults taken from each service's published guidance where one exists; `data/ratelimits.yaml` overrides them.
"""
import threading
import time
from datetime import date
from urllib.parse import urlsplit

import httpx

from . import config, db

# host suffix -> (minimum seconds between requests, requests per day). First (longest) matching suffix wins.
DEFAULTS: dict[str, tuple[float, int]] = {
    "export.arxiv.org": (3.2, 400), "arxiv.org": (3.2, 400),                 # arXiv API terms: at most one request every three seconds
    "api.crossref.org": (1.2, 3000),                                          # polite pool (mailto) is generous; stay far below
    "api.semanticscholar.org": (1.6, 1500),                                   # unauthenticated: ~100 requests / 5 min
    "api.openalex.org": (0.3, 5000),
    "dblp.org": (1.6, 1200),
    "r-ccs.riken.jp": (5.0, 600), "riken.jp": (5.0, 600),
    "query.wikidata.org": (3.5, 400),                                         # SPARQL endpoint is the most restrictive Wikimedia service
    "wikidata.org": (1.2, 2000), "wikipedia.org": (1.2, 2500),
    "news.google.com": (15.0, 150), "www.bing.com": (15.0, 150),              # news RSS: no published quota, so slow and capped
    "info.gbiz.go.jp": (1.2, 3000),
    "edinet-fsa.go.jp": (2.0, 5000),
    "jpx.co.jp": (6.0, 60),
    "api.search.brave.com": (1.2, 1500), "api.tavily.com": (1.2, 1500), "www.googleapis.com": (1.2, 500),
}
DEFAULT_OTHER = (6.0, 400)      # a company website or any host not listed: one request every six seconds, 400 a day
_lock = threading.Lock()
_overrides: dict | None = None


class RateLimited(httpx.TransportError):
    """Raised instead of sending: the host is over its daily cap or in back-off. Not an error in the service; try again later."""


def _load_overrides() -> dict:
    global _overrides
    if _overrides is None:
        _overrides = {}
        p = config.DATA_DIR / "ratelimits.yaml"
        if p.exists():
            import yaml
            for h, v in (yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}).get("hosts", {}).items():
                _overrides[h] = (float(v.get("min_interval", 5)), int(v.get("daily", 300)))
    return _overrides


def policy(host: str) -> tuple[float, int]:
    host = (host or "").lower().rstrip(".")
    for table in (_load_overrides(), DEFAULTS):
        best = None
        for suf, v in table.items():
            if (host == suf or host.endswith("." + suf)) and (best is None or len(suf) > len(best[0])):
                best = (suf, v)
        if best:
            return best[1]
    return DEFAULT_OTHER


def is_wait(text: str) -> bool:
    """True when a recorded failure was our own politeness limit (not the service failing): the item is retried soon, not after its full recheck period."""
    return "RateLimited" in (text or "")


def retry_stamp(recheck_days: float, hours: float = 6.0) -> float:
    """A `last_checked` value that makes an item due again in `hours`."""
    return time.time() - recheck_days * 86400 + hours * 3600


def enabled() -> bool:
    return config.NET_POLICY


def acquire(host: str, max_wait: float | None = None) -> float:
    """Reserve the next slot for `host`; sleep until it. Returns seconds waited. Raises RateLimited when the host is capped or backing off."""
    if not enabled():
        return 0.0
    max_wait = config.NET_MAX_WAIT_S if max_wait is None else max_wait
    gap, cap = policy(host)
    today = date.today().isoformat()
    with _lock:
        con = db.connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            r = con.execute("SELECT last_request, day, n_today, backoff_until FROM host_limits WHERE host=?", (host,)).fetchone()
            now = time.time()
            last, day, n, backoff = (r["last_request"], r["day"], r["n_today"], r["backoff_until"]) if r else (0.0, today, 0, 0.0)
            if day != today:
                n = 0
            if n >= cap:
                con.execute("ROLLBACK")
                raise RateLimited(f"{host}: daily limit of {cap} requests reached")
            at = max(now, last + gap, backoff)
            if at - now > max_wait:
                con.execute("ROLLBACK")
                raise RateLimited(f"{host}: next slot in {at - now:.0f}s (spacing {gap:g}s{', backing off' if backoff > now else ''})")
            con.execute("INSERT INTO host_limits(host,last_request,day,n_today,backoff_until,updated_at) VALUES(?,?,?,?,?,?) "
                        "ON CONFLICT(host) DO UPDATE SET last_request=excluded.last_request, day=excluded.day, n_today=excluded.n_today, updated_at=excluded.updated_at",
                        (host, at, today, n + 1, backoff, now))
            con.execute("COMMIT")
        finally:
            con.close()
    wait = at - time.time()
    if wait > 0:
        time.sleep(wait)
    return max(0.0, wait)


def report(host: str, status: int, retry_after: str | None = None) -> None:
    """Feed a response back: 429/503 start an exponentially growing back-off (honouring Retry-After); a success clears it."""
    if not enabled():
        return
    now = time.time()
    with db.db() as con:
        r = con.execute("SELECT n_429 FROM host_limits WHERE host=?", (host,)).fetchone()
        n429 = r["n_429"] if r else 0
        if status in (429, 503):
            try:
                ra = float(retry_after) if retry_after else 0.0
            except ValueError:
                ra = 0.0
            n429 += 1
            until = now + min(6 * 3600.0, max(ra, 60.0 * 2 ** min(n429 - 1, 7)))
            con.execute("INSERT INTO host_limits(host,backoff_until,n_429,last_status,updated_at) VALUES(?,?,?,?,?) "
                        "ON CONFLICT(host) DO UPDATE SET backoff_until=excluded.backoff_until, n_429=excluded.n_429, last_status=excluded.last_status, updated_at=excluded.updated_at",
                        (host, until, n429, status, now))
        elif r is not None:
            con.execute("UPDATE host_limits SET last_status=?, n_429=CASE WHEN ? < 400 THEN 0 ELSE n_429 END, "
                        "backoff_until=CASE WHEN ? < 400 THEN 0 ELSE backoff_until END, updated_at=? WHERE host=?", (status, status, status, now, host))


class Client(httpx.Client):
    """httpx.Client that obeys the per-host policy on every request, redirects included."""

    def _send_single_request(self, request):
        host = urlsplit(str(request.url)).hostname or ""
        acquire(host)
        resp = super()._send_single_request(request)
        try:
            report(host, resp.status_code, resp.headers.get("retry-after"))
        except Exception:
            pass
        return resp


def status() -> list[dict]:
    """Per-host usage for the Status page: requests today, cap, spacing, back-off."""
    today = date.today().isoformat()
    with db.db() as con:
        rows = db.rows(con, "SELECT * FROM host_limits ORDER BY host")
    out = []
    for r in rows:
        gap, cap = policy(r["host"])
        out.append({"host": r["host"], "today": r["n_today"] if r["day"] == today else 0, "daily_cap": cap, "min_interval_s": gap,
                    "last_request": r["last_request"] or None, "backoff_until": r["backoff_until"] if (r["backoff_until"] or 0) > time.time() else None,
                    "last_status": r["last_status"], "n_429": r["n_429"]})
    return out
