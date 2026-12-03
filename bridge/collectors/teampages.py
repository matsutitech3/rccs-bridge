"""Team web pages: change-tracked snapshots of what a team says about its own research, plus discovery of teams from the R-CCS labs index.

A snapshot row (kind `team_page`) is written only when the page text changes, so the sequence of snapshots is the team's self-described direction
over time. robots.txt is honoured. Live fetches are NOT exercised from the build sandbox; parsing is fixture-tested.
"""
import hashlib
import re
from datetime import date

import httpx

from .. import netpolicy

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


_STOPS = ("Research", "Main research", "Representative", "Annual", "Members", "Publications", "Team Principal", "Unit Leader", "Contact", "Job",
          "News", "Career", "Select Language", "Projects", "Achievements", "Awards", "Papers", "Links")


def _cut(seg: str, markers=_STOPS) -> str:
    end = len(seg)
    for m in markers:
        i = seg.find(m)
        if i > 0:
            end = min(end, i)
    return seg[:end].strip(" :-·|")


def extract_profile(text: str) -> dict:
    """What a team says about itself on its own R-CCS page: `Keywords ...` and the research summary that follows. Pure text extraction, no inference."""
    kw, summary = [], ""
    m = re.search(r"Keywords?\s*[:：]?\s*(.{0,400})", text)
    if m:
        seg = _cut(m.group(1))
        kw = [k.strip() for k in re.split(r"[,;、，；・]|\s{2,}", seg) if 2 <= len(k.strip()) <= 60][:12]
        if len(kw) <= 1 and seg and len(seg) < 200:  # keywords printed as plain words separated by single spaces
            kw = [seg]
    m = re.search(r"(?:Research (?:summary|topics|overview)|Research Content|Overview|Research Outline)\s*[:：]?\s*(.{0,900})", text)
    if m:
        summary = _cut(m.group(1), ("Main research", "Representative", "Annual", "Members", "Publications", "Contact", "Job", "News"))
    if not summary:  # fall back to the text right after the keywords
        m = re.search(r"Keywords?\s*[:：]?\s*.{0,400}?(?:Research|Overview)\b\s*[:：]?\s*(.{0,900})", text)
        if m:
            summary = _cut(m.group(1), ("Main research", "Representative", "Annual", "Members", "Publications", "Contact", "Job", "News"))
    return {"keywords": kw, "summary": summary[:700], "principal": principal_of(text)}


def draft_card(team_id: str, url: str, html: str) -> str | None:
    """Create or refresh the page-derived DRAFT capability card of a team that has no curated card. Returns 'created' | 'updated' | None.

    Facts come only from the page. TRL, scale and constraints are unknown and listed in needs_pi_input. A card a PI has approved, or a team with curated
    cards, is never touched (page changes then surface as card proposals through teamintel.propose)."""
    import json

    from .. import archetypes
    text = page_text(html)
    prof = extract_profile(text)
    if not (prof["keywords"] or prof["summary"]):
        return None
    h = hashlib.sha1((" ".join(prof["keywords"]) + "|" + prof["summary"]).encode()).hexdigest()[:12]
    with db.db() as con:
        t = con.execute("SELECT name_en, name_ja, sub_en FROM teams WHERE id=?", (team_id,)).fetchone()
        if not t:
            return None
        if con.execute("SELECT 1 FROM capabilities WHERE team_id=? AND COALESCE(origin,'curated')='curated'", (team_id,)).fetchone():
            return None
        cid = f"{team_id}-page"
        ex = con.execute("SELECT status, page_hash FROM capabilities WHERE id=?", (cid,)).fetchone()
        if ex and (ex["status"] != "draft" or ex["page_hash"] == h):
            return None
        blob = f'{t["name_en"]} {t["sub_en"] or ""} ' + " ".join(prof["keywords"]) + " " + prof["summary"]
        tags = archetypes.tag(blob)
        archs = [a for a, _ in sorted(tags.items(), key=lambda kv: -kv[1])[:6]]
        title = t["name_en"] + (f' ({t["sub_en"]})' if t["sub_en"] else "")
        summary = prof["summary"] or ("Research keywords: " + ", ".join(prof["keywords"]))
        if prof["keywords"] and prof["summary"]:
            summary += "  Keywords: " + ", ".join(prof["keywords"]) + "."
        need = ("Auto-drafted from the team's public page on %s. The PI must confirm: demonstrated scale, TRL (shown as 3 = placeholder), constraints, "
                "and which of these topics are offered to industry." % date.today().isoformat())
        evid = json.dumps([{"type": "team_page", "ref": url, "verified": False}])
        if ex:
            con.execute("UPDATE capabilities SET title=?, summary=?, archetypes_json=?, evidence_json=?, needs_pi_input=?, page_hash=?, source_url=?, updated_at=? WHERE id=?",
                        (title, summary, json.dumps(archs), evid, need, h, url, db.now(), cid))
            return "updated"
        con.execute("""INSERT INTO capabilities(id,team_id,title,title_ja,summary,summary_ja,archetypes_json,demonstrated_scale,trl,constraints,evidence_json,status,
                       approved_by,last_verified,needs_pi_input,updated_at,origin,source_url,page_hash) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (cid, team_id, title, "", summary, "", json.dumps(archs), "", 3, "", evid, "draft", None, None, need, db.now(), "page_auto", url, h))
        return "created"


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
    c = client or netpolicy.Client(timeout=30, headers={"User-Agent": UA}, follow_redirects=True)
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
                try:
                    from .. import media
                    media.register_team_html(team_id, str(r.url), r.text)  # portrait / figure addresses come from the page we already hold: no extra request
                except Exception:
                    pass
                try:
                    draft_card(team_id, url, r.text)
                except Exception as e:  # a card is a convenience; the snapshot already succeeded
                    errs.append(f"{url}: draft card failed: {type(e).__name__}: {e}")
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
        c = client or netpolicy.Client(timeout=30, headers={"User-Agent": UA}, follow_redirects=True)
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
