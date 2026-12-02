"""OpenAlex: corporate research publications as a (grade-C) signal of what a company is working on.

OpenAlex requires a free API key since 2026-02-13 (OPENALEX_API_KEY). Institutions are resolved to an OpenAlex ID once (type=company,
country JP) and works are then queried by institution ID, never by name. Live calls are not exercised from the build sandbox.
"""
from datetime import date

import httpx

from .. import netpolicy

from .. import config, db, store

BASE = "https://api.openalex.org"


def _params(extra: dict) -> dict:
    p = dict(extra)
    if config.OPENALEX_API_KEY:
        p["api_key"] = config.OPENALEX_API_KEY
    if config.OPENALEX_MAILTO:
        p["mailto"] = config.OPENALEX_MAILTO
    return p


def pick_institution(results: list[dict]) -> dict | None:
    for r in results:
        if r.get("country_code") == "JP" and r.get("type") == "company":
            return r
    return None


def resolve_institution(company: dict, c: httpx.Client) -> str | None:
    for q in (company.get("name_en"), company.get("name_ja")):
        if not q:
            continue
        r = c.get(f"{BASE}/institutions", params=_params({"search": q, "per-page": 5}))
        r.raise_for_status()
        inst = pick_institution(r.json().get("results") or [])
        if inst:
            return inst["id"].rsplit("/", 1)[-1]
    return None


def reconstruct_abstract(inv: dict | None) -> str:
    if not inv:
        return ""
    pos = {}
    for word, idxs in inv.items():
        for i in idxs:
            pos[i] = word
    return " ".join(pos[i] for i in sorted(pos))


def add_works(company: dict, works: list[dict]) -> int:
    n = 0
    with db.db() as con:
        for w in works:
            abs_ = reconstruct_abstract(w.get("abstract_inverted_index"))
            title = w.get("title") or w.get("display_name") or ""
            if not (title or abs_):
                continue
            wid = (w.get("id") or "").rsplit("/", 1)[-1]
            n += store.add_need(con, source="publication", kind="publication", company=company["name_ja"], company_id=company["id"],
                                sector=company.get("industry33") or "", title=title[:200], text=abs_ or title,
                                url=w.get("doi") or w.get("id") or "", published=w.get("publication_date") or "",
                                source_key=f'openalex:{wid}', provenance={"openalex_work": wid, "type": w.get("type")}) is not None
    return n


def discover(company: dict, since_year: int | None = None, per_page: int = 25, client: httpx.Client | None = None) -> dict:
    if not config.OPENALEX_API_KEY:
        raise RuntimeError("OPENALEX_API_KEY is not set (free key required by OpenAlex)")
    c = client or netpolicy.Client(timeout=40, headers={"User-Agent": f"RCCSBridge/0.4 ({config.CONTACT})"})
    try:
        oid = company.get("openalex_id")
        calls = 0
        if not oid:
            oid = resolve_institution(company, c)
            calls += 1
            if not oid:
                return {"new": 0, "calls": calls, "note": "no OpenAlex institution match"}
            with db.db() as con:
                con.execute("UPDATE companies SET openalex_id=? WHERE id=?", (oid, company["id"]))
        y = since_year or date.today().year - 3
        flt = f"authorships.institutions.id:{oid},from_publication_date:{y}-01-01,has_abstract:true"
        r = c.get(f"{BASE}/works", params=_params({"filter": flt, "search": config.OPENALEX_QUERY, "per-page": per_page, "sort": "publication_date:desc"}))
        r.raise_for_status()
        calls += 1
        return {"new": add_works(company, r.json().get("results") or []), "calls": calls}
    finally:
        if client is None:
            c.close()
