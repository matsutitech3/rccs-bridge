"""Scholarly sources per team: OpenAlex (author id), DBLP (pid), Google Scholar (PI-supplied export, or SerpAPI if configured).

Google Scholar has no public API and forbids automated scraping, so this module never scrapes it. Researchers already keep their profiles current;
the supported routes are (a) the profile's own export (CSV / BibTeX) imported with `import_scholar_file`, (b) SerpAPI's Google Scholar Author engine
when SERPAPI_KEY is set (third-party paid service, check its terms). Scholar data are 'claims' - duplicates and mis-attributions occur - so items are
deduplicated by normalised title across all sources and carry a confidence level.
Live OpenAlex/DBLP/SerpAPI calls are NOT exercised from the build sandbox; parsing is fixture-tested.
"""
import csv
import io
import re
import xml.etree.ElementTree as ET
from datetime import date

import httpx

from .. import netpolicy

from .. import config, db, teamintel
from .openalex import BASE as OA, reconstruct_abstract

UA = f"RCCSBridge/0.4 ({config.CONTACT})"


def _oa(extra: dict) -> dict:
    p = dict(extra)
    if config.OPENALEX_API_KEY:
        p["api_key"] = config.OPENALEX_API_KEY
    if config.OPENALEX_MAILTO:
        p["mailto"] = config.OPENALEX_MAILTO
    return p


# ---------------------------------------------------------------------------------------------- OpenAlex
def pick_author(results: list[dict]) -> dict | None:
    for r in results:
        insts = " ".join((i.get("display_name") or "") for i in (r.get("last_known_institutions") or []))
        if "riken" in insts.lower() or "理化学研究所" in insts:
            return r
    return None


def resolve_openalex_author(team_id: str, c: httpx.Client) -> str | None:
    with db.db() as con:
        known = teamintel.team_sources(con, team_id, "openalex_author")
        if known:
            return known[0]["ref"]
        t = con.execute("SELECT pi FROM teams WHERE id=?", (team_id,)).fetchone()
    r = c.get(f"{OA}/authors", params=_oa({"search": t["pi"], "per-page": 5}))
    r.raise_for_status()
    a = pick_author(r.json().get("results") or [])
    if not a:
        return None
    aid = a["id"].rsplit("/", 1)[-1]
    with db.db() as con:  # unverified until a person confirms it: attribution integrity
        con.execute("INSERT OR IGNORE INTO team_sources(team_id,kind,ref,verified,note,created_at) VALUES(?,?,?,?,?,?)",
                    (team_id, "openalex_author", aid, 0, f'auto-resolved: {a.get("display_name")} (works={a.get("works_count")}) - CONFIRM', db.now()))
    return aid


def add_openalex_works(team_id: str, works: list[dict], verified: bool) -> int:
    n = 0
    with db.db() as con:
        for w in works:
            title = w.get("title") or w.get("display_name") or ""
            loc = ((w.get("primary_location") or {}).get("source") or {})
            auth = [(a.get("author") or {}).get("display_name", "") for a in w.get("authorships") or []][:30]
            n += teamintel.add_evidence(con, team_id, source="openalex", kind="paper", title=title, url=w.get("doi") or w.get("id") or "",
                                        date_=w.get("publication_date") or "", authors=auth, abstract=reconstruct_abstract(w.get("abstract_inverted_index")),
                                        venue=loc.get("display_name") or "", doi=w.get("doi") or "", confidence="high" if verified else "medium")
    return n


def ingest_openalex(team_id: str, since_year: int | None = None, client: httpx.Client | None = None, per_page: int = 50) -> dict:
    if not config.OPENALEX_API_KEY and client is None:
        raise RuntimeError("OPENALEX_API_KEY is not set (free key required by OpenAlex)")
    c = client or netpolicy.Client(timeout=40, headers={"User-Agent": UA})
    try:
        aid = resolve_openalex_author(team_id, c)
        if not aid:
            return {"new": 0, "note": "no RIKEN-affiliated OpenAlex author found; add openalex_author to data/team_sources.yaml"}
        with db.db() as con:
            verified = any(r["verified"] for r in teamintel.team_sources(con, team_id, "openalex_author"))
        y = since_year or date.today().year - 5
        r = c.get(f"{OA}/works", params=_oa({"filter": f"authorships.author.id:{aid},from_publication_date:{y}-01-01", "per-page": per_page, "sort": "publication_date:desc"}))
        r.raise_for_status()
        return {"new": add_openalex_works(team_id, r.json().get("results") or [], verified), "author": aid, "verified": verified}
    finally:
        if client is None:
            c.close()


# ---------------------------------------------------------------------------------------------- DBLP
def parse_dblp_person(xml_text: str) -> list[dict]:
    root = ET.fromstring(xml_text)
    out = []
    for r in root.findall("r"):
        for e in r:
            title = "".join(e.find("title").itertext()).strip().rstrip(".") if e.find("title") is not None else ""
            if not title:
                continue
            out.append({"title": title, "year": e.findtext("year") or "", "venue": e.findtext("journal") or e.findtext("booktitle") or "",
                        "url": e.findtext("ee") or e.get("key") and f'https://dblp.org/rec/{e.get("key")}', "authors": [a.text or "" for a in e.findall("author")]})
    return out


def ingest_dblp(team_id: str, client: httpx.Client | None = None) -> dict:
    with db.db() as con:
        pids = teamintel.team_sources(con, team_id, "dblp_pid")
    if not pids:
        return {"new": 0, "note": "no dblp_pid configured"}
    c = client or netpolicy.Client(timeout=40, headers={"User-Agent": UA}, follow_redirects=True)
    new = 0
    try:
        for p in pids:
            r = c.get(f'https://dblp.org/pid/{p["ref"]}.xml')
            r.raise_for_status()
            if "<dblpperson" not in r.text[:2000]:
                return {"new": new, "note": "DBLP answered with a bot-check page instead of data (it blocks automated clients); use Semantic Scholar/Crossref or import a Scholar/BibTeX export"}
            with db.db() as con:
                for it in parse_dblp_person(r.text):
                    new += teamintel.add_evidence(con, team_id, source="dblp", kind="paper", title=it["title"], url=it["url"] or "", date_=it["year"],
                                                  authors=it["authors"], venue=it["venue"], confidence="high" if p["verified"] else "medium")
    finally:
        if client is None:
            c.close()
    return {"new": new}


# ---------------------------------------------------------------------------------------------- Google Scholar (export / SerpAPI)
def parse_scholar_csv(text: str) -> list[dict]:
    out = []
    for r in csv.DictReader(io.StringIO(text)):
        r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
        if r.get("title"):
            out.append({"title": r["title"], "authors": [a.strip() for a in re.split(r",|;| and ", r.get("authors", "")) if a.strip()],
                        "year": r.get("year", ""), "venue": r.get("publication") or r.get("journal") or r.get("venue") or ""})
    return out


def parse_bibtex(text: str) -> list[dict]:
    out = []
    for m in re.finditer(r"@\w+\s*\{[^,]*,(.*?)\n\}", text, re.S):
        body = m.group(1)

        def f(name):
            mm = re.search(rf"\b{name}\s*=\s*(?:\{{(.*?)\}}|\"(.*?)\"|(\d+))\s*,?\s*(?:\n|$)", body, re.S | re.I)
            return re.sub(r"[{}]", "", next((g for g in mm.groups() if g), "")).strip() if mm else ""
        if f("title"):
            out.append({"title": f("title"), "authors": [a.strip() for a in f("author").split(" and ") if a.strip()], "year": f("year"),
                        "venue": f("journal") or f("booktitle")})
    return out


def import_scholar_file(team_id: str, path: str) -> int:
    text = open(path, encoding="utf-8-sig", errors="replace").read()
    items = parse_bibtex(text) if path.lower().endswith((".bib", ".bibtex")) or text.lstrip().startswith("@") else parse_scholar_csv(text)
    n = 0
    with db.db() as con:
        for it in items:
            n += teamintel.add_evidence(con, team_id, source="scholar", kind="paper", title=it["title"], date_=it["year"], authors=it["authors"],
                                        venue=it["venue"], confidence="high")  # supplied by the team itself
    return n


def ingest_serpapi(team_id: str, client: httpx.Client | None = None) -> dict:
    with db.db() as con:
        users = teamintel.team_sources(con, team_id, "scholar_user")
    if not users:
        return {"new": 0, "note": "no scholar_user configured"}
    if not config.SERPAPI_KEY:
        return {"new": 0, "note": "SERPAPI_KEY not set; use import-scholar with the profile's export instead"}
    c = client or netpolicy.Client(timeout=40)
    new = 0
    try:
        for u in users:
            r = c.get("https://serpapi.com/search.json", params={"engine": "google_scholar_author", "author_id": u["ref"], "sort": "pubdate",
                                                                  "num": 50, "api_key": config.SERPAPI_KEY})
            r.raise_for_status()
            with db.db() as con:
                for a in r.json().get("articles") or []:
                    new += teamintel.add_evidence(con, team_id, source="scholar", kind="paper", title=a.get("title", ""), url=a.get("link", ""),
                                                  date_=str(a.get("year", "")), authors=[x.strip() for x in (a.get("authors") or "").split(",")],
                                                  venue=a.get("publication", ""), confidence="high" if u["verified"] else "medium")
    finally:
        if client is None:
            c.close()
    return {"new": new}


# ---------------------------------------------------------------------------------------------- Semantic Scholar (no key needed)
S2 = "https://api.semanticscholar.org/graph/v1"


def pick_s2_author(cands: list[dict]) -> tuple[dict | None, str]:
    """Returns (candidate, basis). Attribution is never certain: 'riken' = affiliation says RIKEN, 'only' = single namesake, 'ambiguous' = best guess by paper count."""
    for a in cands:
        if any("riken" in (x or "").lower() for x in a.get("affiliations") or []):
            return a, "riken"
    if len(cands) == 1:
        return cands[0], "only"
    if cands:
        return max(cands, key=lambda a: a.get("paperCount") or 0), "ambiguous"
    return None, ""


def _s2_headers() -> dict:
    h = {"User-Agent": UA}
    if config.S2_API_KEY:
        h["x-api-key"] = config.S2_API_KEY
    return h


def add_s2_papers(team_id: str, papers: list[dict], confidence: str) -> int:
    n = 0
    with db.db() as con:
        for p in papers:
            ext = p.get("externalIds") or {}
            url = f'https://doi.org/{ext["DOI"]}' if ext.get("DOI") else (f'https://arxiv.org/abs/{ext["ArXiv"]}' if ext.get("ArXiv") else "")
            n += teamintel.add_evidence(con, team_id, source="s2", kind="paper", title=p.get("title") or "", url=url,
                                        date_=p.get("publicationDate") or str(p.get("year") or ""), abstract=p.get("abstract") or "",
                                        venue=p.get("venue") or "", doi=ext.get("DOI") or "", confidence=confidence)
    return n


def ingest_s2(team_id: str, client: httpx.Client | None = None, limit: int = 100) -> dict:
    c = client or netpolicy.Client(timeout=40, headers=_s2_headers())
    try:
        with db.db() as con:
            known = teamintel.team_sources(con, team_id, "s2_author")
            pi = con.execute("SELECT pi FROM teams WHERE id=?", (team_id,)).fetchone()["pi"]
        if known:
            aid, verified, basis = known[0]["ref"], bool(known[0]["verified"]), "configured"
        else:
            r = c.get(f"{S2}/author/search", params={"query": pi, "fields": "name,affiliations,paperCount,externalIds", "limit": 5})
            if r.status_code == 429:
                return {"new": 0, "errors": ["Semantic Scholar rate limit (429); retry later or set S2_API_KEY (free)"]}
            r.raise_for_status()
            cand, basis = pick_s2_author(r.json().get("data") or [])
            if not cand:
                return {"new": 0, "note": "no Semantic Scholar author found for the PI name"}
            aid, verified = cand["authorId"], False
            with db.db() as con:
                con.execute("INSERT OR IGNORE INTO team_sources(team_id,kind,ref,verified,note,created_at) VALUES(?,?,?,?,?,?)",
                            (team_id, "s2_author", aid, 0, f'auto-resolved ({basis}): {cand.get("name")}, {cand.get("paperCount")} papers - CONFIRM', db.now()))
        r = c.get(f"{S2}/author/{aid}/papers", params={"fields": "title,year,venue,abstract,externalIds,publicationDate", "limit": limit})
        if r.status_code == 429:
            return {"new": 0, "errors": ["Semantic Scholar rate limit (429); retry later or set S2_API_KEY (free)"]}
        r.raise_for_status()
        conf = "high" if verified else ("medium" if basis in ("riken", "only", "configured") else "low")
        return {"new": add_s2_papers(team_id, r.json().get("data") or [], conf), "author": aid, "basis": basis,
                "note": "" if verified else f"author id {aid} not yet confirmed ({basis})"}
    finally:
        if client is None:
            c.close()


# ---------------------------------------------------------------------------------------------- Crossref (no key needed)
def _strip_tags(t: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t or "")).strip()


def parse_crossref(items: list[dict], given: str, family: str) -> list[dict]:
    """Keep only works where an author with this name carries a RIKEN affiliation (Crossref name search alone is noisy)."""
    out = []
    for it in items:
        ok = False
        for a in it.get("author") or []:
            if (a.get("family") or "").lower() == family.lower() and (a.get("given") or "").lower().startswith(given[:1].lower()):
                if any("riken" in (x.get("name") or "").lower() or "理化学" in (x.get("name") or "") for x in a.get("affiliation") or []):
                    ok = True
        if not ok:
            continue
        dp = ((it.get("issued") or {}).get("date-parts") or [[None]])[0]
        d = "-".join(f"{x:02d}" if i else str(x) for i, x in enumerate([x for x in dp if x])) if dp and dp[0] else ""
        out.append({"title": (it.get("title") or [""])[0], "date": d, "doi": it.get("DOI") or "", "venue": (it.get("container-title") or [""])[0],
                    "abstract": _strip_tags(it.get("abstract") or ""), "authors": [f'{a.get("given","")} {a.get("family","")}'.strip() for a in it.get("author") or []][:30]})
    return out


def ingest_crossref(team_id: str, client: httpx.Client | None = None, rows: int = 100) -> dict:
    with db.db() as con:
        pi = con.execute("SELECT pi FROM teams WHERE id=?", (team_id,)).fetchone()["pi"]
    parts = pi.split()
    if len(parts) < 2 or not pi.isascii():
        return {"new": 0, "note": "PI name is not 'Given Family' in ASCII; skipped"}
    given, family = parts[0], parts[-1]
    c = client or netpolicy.Client(timeout=40, headers={"User-Agent": UA})
    try:
        params = {"query.author": pi, "query.affiliation": "RIKEN", "rows": rows, "sort": "issued", "order": "desc",
                  "select": "title,author,issued,DOI,container-title,abstract"}
        if config.OPENALEX_MAILTO or config.CONTACT:
            params["mailto"] = config.OPENALEX_MAILTO or config.CONTACT
        r = c.get("https://api.crossref.org/works", params=params)
        r.raise_for_status()
        works = parse_crossref(r.json()["message"].get("items") or [], given, family)
        n = 0
        with db.db() as con:
            for w in works:
                n += teamintel.add_evidence(con, team_id, source="crossref", kind="paper", title=w["title"], url=f'https://doi.org/{w["doi"]}' if w["doi"] else "",
                                            date_=w["date"], authors=w["authors"], abstract=w["abstract"], venue=w["venue"], doi=w["doi"], confidence="medium")
        return {"new": n, "kept": len(works)}
    finally:
        if client is None:
            c.close()
