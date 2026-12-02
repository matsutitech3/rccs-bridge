"""Web-search discovery: find public pages where a tracked company describes simulation/HPC/AI challenges, use cases or hiring.

Providers (set SEARCH_PROVIDER): brave | tavily | google (Programmable Search; needs SEARCH_CX) | searxng (self-hosted; SEARCH_URL).
Every hit is stored as a grade-D `web` observation: a pointer to public text, never proof of a need. Daily query budget is enforced
through the search_log table. With WEB_FETCH_PAGES=true the page text is fetched (robots.txt honoured) and stored as the evidence text;
otherwise only the title/snippet is kept. Live providers have NOT been exercised from the build sandbox; parsing is fixture-tested.
"""
import re
import time
import urllib.robotparser
from datetime import date
from urllib.parse import urlparse

import httpx

from .. import netpolicy
import yaml

from .. import config, db, store

UA = f"RCCSBridge/0.4 (+research; {config.CONTACT})"


def load_templates() -> dict:
    return yaml.safe_load((config.DATA_DIR / "search_queries.yaml").read_text(encoding="utf-8-sig"))


def _norm(items, title="title", url="url", snippet="snippet") -> list[dict]:
    return [{"title": (i.get(title) or "").strip(), "url": i.get(url) or "", "snippet": re.sub(r"<[^>]+>", "", i.get(snippet) or "").strip(),
             "date": i.get("date") or i.get("age") or i.get("published_date") or ""} for i in items if i.get(url)]


def parse_results(provider: str, data: dict) -> list[dict]:
    if provider == "brave":
        return _norm((data.get("web") or {}).get("results") or [], snippet="description")
    if provider == "tavily":
        return _norm(data.get("results") or [], snippet="content")
    if provider == "google":
        return _norm([{"title": i.get("title"), "url": i.get("link"), "snippet": i.get("snippet")} for i in data.get("items") or []])
    if provider == "searxng":
        return _norm(data.get("results") or [], snippet="content")
    raise ValueError(f"unknown search provider {provider}")


def search(query: str, n: int = 8, client: httpx.Client | None = None) -> list[dict]:
    p = config.SEARCH_PROVIDER
    if p == "none":
        raise RuntimeError("SEARCH_PROVIDER is not configured (brave|tavily|google|searxng)")
    c = client or netpolicy.Client(timeout=30, headers={"User-Agent": UA})
    try:
        if p == "brave":
            r = c.get("https://api.search.brave.com/res/v1/web/search", params={"q": query, "count": n, "country": "jp", "search_lang": "jp"},
                      headers={"X-Subscription-Token": config.SEARCH_API_KEY, "Accept": "application/json"})
        elif p == "tavily":
            r = c.post("https://api.tavily.com/search", json={"query": query, "max_results": n, "search_depth": "basic"},
                       headers={"Authorization": f"Bearer {config.SEARCH_API_KEY}"})
        elif p == "google":
            r = c.get("https://www.googleapis.com/customsearch/v1", params={"key": config.SEARCH_API_KEY, "cx": config.SEARCH_CX, "q": query,
                                                                            "num": min(n, 10), "lr": "lang_ja"})
        elif p == "searxng":
            r = c.get(config.SEARCH_URL.rstrip("/") + "/search", params={"q": query, "format": "json", "language": "ja"})
        else:
            raise ValueError(f"unknown search provider {p}")
        r.raise_for_status()
        return parse_results(p, r.json())[:n]
    finally:
        if client is None:
            c.close()


def budget_left() -> int:
    with db.db() as con:
        used = con.execute("SELECT COUNT(*) FROM search_log WHERE day=? AND provider=?", (date.today().isoformat(), config.SEARCH_PROVIDER)).fetchone()[0]
    return max(0, config.WEB_DAILY_BUDGET - used)


def _allowed(url: str, client: httpx.Client) -> bool:
    u = urlparse(url)
    try:
        r = client.get(f"{u.scheme}://{u.netloc}/robots.txt", timeout=10)
        rp = urllib.robotparser.RobotFileParser()
        rp.parse(r.text.splitlines() if r.status_code == 200 else [])
        return rp.can_fetch(UA, url)
    except Exception:
        return False


def fetch_text(url: str, client: httpx.Client, limit: int = 6000) -> str | None:
    if not _allowed(url, client):
        return None
    try:
        r = client.get(url, timeout=20, follow_redirects=True)
        if r.status_code != 200 or "html" not in r.headers.get("content-type", ""):
            return None
        t = re.sub(r"(?is)<(script|style|noscript).*?</\1>", " ", r.text)
        t = re.sub(r"<[^>]+>", " ", t)
        return re.sub(r"\s+", " ", t).strip()[:limit]
    except Exception:
        return None


def discover(company: dict, max_queries: int = 2, search_fn=None) -> dict:
    """Run up to max_queries templates for one registry company. `search_fn(query)->list[dict]` is injectable for tests."""
    tpl = load_templates()
    bad = tuple(tpl.get("excluded_domains") or [])
    fn = search_fn or search
    new = used = 0
    fetcher = netpolicy.Client(timeout=20, headers={"User-Agent": UA}) if config.WEB_FETCH_PAGES and search_fn is None else None
    try:
        for t in (tpl.get("templates") or [])[:max_queries]:
            if search_fn is None and budget_left() <= 0:
                return {"new": new, "queries": used, "stopped": "daily budget exhausted"}
            q = t["ja"].format(name=company["name_ja"], name_en=company.get("name_en") or "")
            res = fn(q)
            used += 1
            with db.db() as con:
                con.execute("INSERT INTO search_log(day,provider,query,n_results,created_at) VALUES(?,?,?,?,?)",
                            (date.today().isoformat(), config.SEARCH_PROVIDER, q, len(res), db.now()))
                key_name = company["name_ja"].replace("株式会社", "").strip()
                for h in res:
                    host = urlparse(h["url"]).netloc.lower()
                    if any(host.endswith(b) for b in bad):
                        continue
                    blob = f'{h["title"]} {h["snippet"]}'
                    if key_name and key_name not in blob and (company.get("name_en") or "\0").lower() not in blob.lower():
                        continue  # result does not actually mention the company
                    text = h["snippet"]
                    if fetcher:
                        body = fetch_text(h["url"], fetcher)
                        if body and key_name in body:
                            text = body
                    new += store.add_need(con, source="web", kind="web", company=company["name_ja"], company_id=company["id"],
                                          sector=company.get("industry33") or "", title=h["title"][:200], text=text, url=h["url"],
                                          published=str(h["date"])[:10], source_key=f'web:{company["id"]}:{h["url"]}',
                                          provenance={"query": q, "template": t["id"], "provider": config.SEARCH_PROVIDER}) is not None
            time.sleep(0.2 if search_fn is None else 0)
    finally:
        if fetcher:
            fetcher.close()
    return {"new": new, "queries": used}
