"""Team web pages: change-tracked snapshots of what a team says about its own research, plus discovery of teams from the R-CCS labs index.

A snapshot row (kind `team_page`) is written only when the page text changes, so the sequence of snapshots is the team's self-described direction
over time. robots.txt is honoured. Live fetches are NOT exercised from the build sandbox; parsing is fixture-tested.
"""
import hashlib
import re
from datetime import date

import httpx

from .. import config, db, teamintel
from . import websearch

UA = websearch.UA
LAB_LINK = re.compile(r'href="(?P<u>(?:https?://[^"/]+)?/en/research/labs/(?P<abbr>[a-z0-9]+)/(?:index\.html)?)"[^>]*>(?P<t>.*?)</a>', re.I | re.S)


def page_text(html: str, limit: int = 12000) -> str:
    t = re.sub(r"(?is)<(script|style|noscript|nav|header|footer).*?</\1>", " ", html)
    t = re.sub(r"<[^>]+>", " ", t)
    t = t.replace("&nbsp;", " ").replace("&amp;", "&")
    return re.sub(r"\s+", " ", t).strip()[:limit]


def principal_of(text: str) -> str | None:
    """R-CCS pages print the name as 'Given SURNAME' after 'Team Principal'; fall back to two capitalised words."""
    m = re.search(r"Team Principal\s+(.{0,60})", text)
    if not m:
        return None
    seg = m.group(1)
    mm = re.match(r"([A-Z][a-z]+(?:[ \-][A-Z][a-z]+)*)\s+([A-Z]{2,}(?:-[A-Z]+)?)\b", seg)
    if mm:
        return f"{mm.group(1)} {mm.group(2).title()}"
    mm = re.match(r"([A-Z][A-Za-z\.\-']+)\s+([A-Z][A-Za-z\.\-']+)", seg)
    return f"{mm.group(1)} {mm.group(2)}" if mm else None


def parse_labs_index(html: str, base: str = "https://www.r-ccs.riken.jp") -> list[dict]:
    seen, out = set(), []
    for m in LAB_LINK.finditer(html):
        abbr = m.group("abbr")
        if abbr in ("past", "index") or abbr in seen:
            continue
        seen.add(abbr)
        u = m.group("u")
        out.append({"abbr": abbr, "name": re.sub(r"<[^>]+>", "", m.group("t")).strip(),
                    "url": u if u.startswith("http") else base + (u if u.endswith(".html") else u.rstrip("/") + "/index.html")})
    return out


def snapshot_page(team_id: str, url: str, html: str) -> bool:
    text = page_text(html)
    if len(text) < 200:
        return False
    h = hashlib.sha1(text.encode()).hexdigest()[:12]
    with db.db() as con:
        last = con.execute("SELECT url FROM evidence WHERE team_id=? AND kind='team_page' AND url LIKE ? ORDER BY id DESC LIMIT 1", (team_id, url + "#%")).fetchone()
        if last and last["url"].endswith("#sha=" + h):
            return False
        return teamintel.add_evidence(con, team_id, source="team_page", kind="team_page", title=f"Team page snapshot {date.today().isoformat()} {url} {h}",
                                      url=f"{url}#sha={h}", date_=date.today().isoformat(), abstract=text, confidence="high")


def ingest_team(team_id: str, client: httpx.Client | None = None) -> dict:
    with db.db() as con:
        pages = [r["ref"] for r in teamintel.team_sources(con, team_id, "page")]
    c = client or httpx.Client(timeout=30, headers={"User-Agent": UA}, follow_redirects=True)
    new, errs = 0, []
    try:
        for url in pages:
            try:
                if client is None and not websearch._allowed(url, c):
                    errs.append(f"{url}: disallowed by robots.txt")
                    continue
                r = c.get(url)
                r.raise_for_status()
                new += int(snapshot_page(team_id, url, r.text))
            except Exception as e:
                errs.append(f"{url}: {type(e).__name__}: {e}")
    finally:
        if client is None:
            c.close()
    return {"new": new, "errors": errs}


def discover_labs(client: httpx.Client | None = None, html: str | None = None) -> list[dict]:
    """List teams on the R-CCS labs index and flag those not yet registered here (report only; nothing is created)."""
    import yaml
    if html is None:
        idx = yaml.safe_load((config.DATA_DIR / "team_sources.yaml").read_text(encoding="utf-8-sig"))["labs_index"]
        c = client or httpx.Client(timeout=30, headers={"User-Agent": UA}, follow_redirects=True)
        try:
            r = c.get(idx)
            r.raise_for_status()
            html = r.text
        finally:
            if client is None:
                c.close()
    labs = parse_labs_index(html)
    with db.db() as con:
        known = {r["ref"] for r in db.rows(con, "SELECT ref FROM team_sources WHERE kind='page'")}
    for l in labs:
        l["registered"] = l["url"] in known
    return labs
