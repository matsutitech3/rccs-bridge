"""The R-CCS organisation: divisions, research teams and units (data/org.yaml).

`seed()` registers every entry as a `teams` row (kind team|unit) with its public page as a `page` source and the leader's name as an alias,
and fills missing organisation fields of teams that curated capability files already created. It never overwrites a curated name, leader or card.
Cards for the entries without a curated file are drafted from their own page by `collectors.teampages.draft_card` (status draft, origin page_auto).
"""
import yaml

from . import config, db


def load() -> dict:
    p = config.DATA_DIR / "org.yaml"
    if not p.exists():
        return {"divisions": [], "entries": []}
    doc = yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}
    return {"divisions": doc.get("divisions") or [], "entries": doc.get("entries") or []}


def seed(force: bool = False) -> dict:
    org = load()
    n_new = n_upd = 0
    with db.db() as con:
        for i, d in enumerate(org["divisions"]):
            con.execute("INSERT INTO divisions(id,name_en,name_ja,url,sort) VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name_en=excluded.name_en, "
                        "url=excluded.url, sort=excluded.sort", (d["id"], d["name_en"], d.get("name_ja", ""), d.get("url", ""), i))
        names = {d["id"]: d["name_en"] for d in org["divisions"]}
        # A person who leads several entries (e.g. K. Sano) is searched in the literature once, for the first entry listed (teams come before units);
        # the other entries inherit that body of work through their own page and are matched on their own page text.
        owner: dict[str, str] = {}
        for e in org["entries"]:
            if e.get("leader"):
                owner.setdefault(e["leader"], e["id"])
        for e in org["entries"]:
            ex = con.execute("SELECT id, name_en, pi, url FROM teams WHERE id=?", (e["id"],)).fetchone()
            div = names.get(e.get("division"), e.get("division", ""))
            if not ex:
                con.execute("INSERT INTO teams(id,name_en,name_ja,pi,division,url,members_json,kind,division_id,sub_en,org_seen) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                            (e["id"], e["name_en"], e.get("name_ja", ""), e.get("leader", ""), div, e.get("url", ""), "[]", e.get("kind", "team"),
                             e.get("division"), e.get("sub_en", ""), db.now()))
                n_new += 1
            else:  # curated rows keep their own name, leader and url; only the organisation fields are filled
                con.execute("UPDATE teams SET kind=?, division_id=?, sub_en=COALESCE(NULLIF(?, ''), sub_en), org_seen=?, "
                            "url=COALESCE(NULLIF(url,''), ?), pi=COALESCE(NULLIF(pi,''), ?) WHERE id=?",
                            (e.get("kind", "team"), e.get("division"), e.get("sub_en", ""), db.now(), e.get("url", ""), e.get("leader", ""), e["id"]))
                n_upd += 1
            for kind, ref in (("page", e.get("url")), ("alias", e.get("leader") if owner.get(e.get("leader")) == e["id"] else None)):
                if ref:
                    con.execute("INSERT OR IGNORE INTO team_sources(team_id,kind,ref,verified,note,created_at) VALUES(?,?,?,?,?,?)",
                                (e["id"], kind, ref, 1, "from data/org.yaml", db.now()))
    return {"divisions": len(org["divisions"]), "entries": len(org["entries"]), "new": n_new, "updated": n_upd}


def tree() -> list[dict]:
    """Divisions with their teams/units (for the browse view)."""
    with db.db() as con:
        divs = db.rows(con, "SELECT * FROM divisions ORDER BY sort")
        ts = db.rows(con, "SELECT id,name_en,name_ja,pi,kind,division_id,sub_en,url FROM teams ORDER BY division_id, kind DESC, name_en")
    by: dict = {}
    for t in ts:
        by.setdefault(t["division_id"] or "", []).append(t)
    out = [{**d, "teams": by.pop(d["id"], [])} for d in divs]
    if by:
        out.append({"id": "", "name_en": "Other", "teams": [t for v in by.values() for t in v]})
    return out
