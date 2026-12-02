"""arXiv ingestion: publications as *claims* attached to teams by PI name. Confidence stays 'low' unless the
Atom entry carries a RIKEN affiliation. (Attribution integrity - the S1.5 system - is deferred past the prototype.)"""
import time
import xml.etree.ElementTree as ET

import httpx

from .. import netpolicy

from .. import db, store, teamintel

NS = {"a": "http://www.w3.org/2005/Atom", "x": "http://arxiv.org/schemas/atom"}
API = "https://export.arxiv.org/api/query"


def parse_atom(xml_text: str) -> list[dict]:
    root = ET.fromstring(xml_text)
    out = []
    for e in root.findall("a:entry", NS):
        authors, riken = [], False
        for au in e.findall("a:author", NS):
            authors.append((au.findtext("a:name", "", NS) or "").strip())
            for af in au.findall("x:affiliation", NS):
                if af.text and "riken" in af.text.lower():
                    riken = True
        out.append({"abstract": " ".join((e.findtext("a:summary", "", NS) or "").split()),
                    "title": " ".join((e.findtext("a:title", "", NS) or "").split()),
                    "url": (e.findtext("a:id", "", NS) or "").strip(), "date": (e.findtext("a:published", "", NS) or "")[:10],
                    "authors": authors, "confidence": "medium" if riken else "low"})
    return out


def author_query(pi: str, aliases: list[str] | None = None) -> str:
    """Full-name phrase queries. The 'Surname_I' key form returns nothing for many authors (verified: au:Domke_J -> 0, au:"Jens Domke" -> 24)."""
    names = []
    for n in [pi, *(aliases or [])]:
        if n and n.isascii() and n.strip() and n not in names:
            names.append(n.strip())
    return " OR ".join(f'au:"{n}"' for n in names) or f"au:{pi_key(pi)}"


def pi_key(pi: str) -> str:
    parts = pi.split()
    return f"{parts[-1]}_{parts[0][0]}"


def ingest_team(team_id: str, max_results: int = 25, client: httpx.Client | None = None, delay: float = 3.0) -> dict:
    """Query by PI name (arXiv author key) - low confidence unless the entry carries a RIKEN affiliation; merged with other sources by title."""
    with db.db() as con:
        t = con.execute("SELECT id, pi FROM teams WHERE id=?", (team_id,)).fetchone()
        aliases = [r["ref"] for r in con.execute("SELECT ref FROM team_sources WHERE team_id=? AND kind='alias'", (team_id,))]
    c = client or netpolicy.Client(timeout=40, follow_redirects=True)
    try:
        r = c.get(API, params={"search_query": author_query(t["pi"], aliases), "start": 0, "max_results": max_results,
                               "sortBy": "submittedDate", "sortOrder": "descending"})
        r.raise_for_status()
        entries = parse_atom(r.text)
    except Exception as ex:
        return {"new": 0, "errors": [f"{team_id}: {type(ex).__name__}: {ex}"]}
    finally:
        if client is None:
            c.close()
    added = 0
    with db.db() as con:
        for e in entries:
            added += teamintel.add_evidence(con, team_id, source="arxiv", kind="paper", title=e["title"], url=e["url"], date_=e["date"],
                                            authors=e["authors"], abstract=e.get("abstract", ""), confidence=e["confidence"])
    if client is None:
        time.sleep(delay)
    return {"new": added, "errors": []}


def ingest(max_per_team: int = 25, delay: float = 3.0) -> dict:
    t0, added, errors = db.now(), 0, []
    with db.db() as con:
        teams = [r["id"] for r in db.rows(con, "SELECT id FROM teams")]
    for tid in teams:
        r = ingest_team(tid, max_per_team, delay=delay)
        added += r["new"]
        errors += r["errors"]
    status = "ok" if not errors else ("partial" if added else "failed")
    store.log_run("arxiv", status, f"added={added}; errors={errors[:3]}", t0)
    return {"added": added, "errors": errors}
