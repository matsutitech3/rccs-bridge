"""Team intelligence: keep each team's research record and direction current from public sources, and turn it into PI-reviewable proposals.

Sources: team web pages (change-tracked snapshots), arXiv, OpenAlex (author id), DBLP, Google Scholar (PI-supplied export, or SerpAPI if configured).
Everything lands in `evidence` (one row per paper/page-snapshot per team, deduplicated by normalised title across sources, sources merged).
Nothing here edits an approved capability card: changes become `card_proposals` that a PI accepts or rejects (accepting returns the card to draft).
"""
import hashlib
import sqlite3
import json
import re
import unicodedata
from datetime import date

from . import archetypes, config, db, llm, netpolicy

CONF_RANK = {"low": 0, "medium": 1, "high": 2}


def title_norm(t: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", t or "").lower())


def add_evidence(con, team_id: str, *, source: str, kind: str, title: str, url: str = "", date_: str = "", authors: list | None = None,
                 abstract: str = "", venue: str = "", doi: str = "", confidence: str = "low") -> bool:
    """Insert or merge. Returns True when a new row was created."""
    tn = title_norm(title)
    if not tn:
        return False
    url = url or f"urn:{source}:{hashlib.sha1((team_id + tn).encode()).hexdigest()[:16]}"
    row = con.execute("SELECT id, abstract, sources_json, confidence, venue, doi FROM evidence WHERE team_id=? AND title_norm=?", (team_id, tn)).fetchone()
    if row:
        srcs = set(json.loads(row["sources_json"] or "[]")) | {source}
        conf = confidence if CONF_RANK.get(confidence, 0) > CONF_RANK.get(row["confidence"] or "low", 0) else row["confidence"]
        con.execute("UPDATE evidence SET sources_json=?, confidence=?, abstract=COALESCE(NULLIF(abstract,''),?), venue=COALESCE(NULLIF(venue,''),?), "
                    "doi=COALESCE(NULLIF(doi,''),?) WHERE id=?", (json.dumps(sorted(srcs)), conf, abstract, venue, doi, row["id"]))
        if abstract and not (row["abstract"] or ""):  # a newly gained abstract can reveal more archetypes
            con.execute("UPDATE evidence SET archetypes_json=? WHERE id=?", (json.dumps(archetypes.tag(f"{title}\n{abstract}")), row["id"]))
        return False
    if con.execute("SELECT 1 FROM evidence WHERE url=?", (url,)).fetchone():
        return False
    tags = archetypes.tag(f"{title}\n{abstract}")
    try:
        _insert_evidence(con, team_id, kind, title, url, date_, authors, confidence, abstract, venue, doi, source, tags, tn)
    except sqlite3.IntegrityError:  # the worker and the API can harvest the same team at once: the other writer won, so merge into its row
        return add_evidence(con, team_id, source=source, kind=kind, title=title, url=url, date_=date_, authors=authors, abstract=abstract,
                            venue=venue, doi=doi, confidence=confidence) and False
    return True


def _insert_evidence(con, team_id, kind, title, url, date_, authors, confidence, abstract, venue, doi, source, tags, tn) -> None:
    con.execute("""INSERT INTO evidence(team_id,kind,title,url,date,authors_json,confidence,created_at,abstract,venue,doi,sources_json,archetypes_json,title_norm)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (team_id, kind, title.strip(), url, (date_ or "")[:10], json.dumps(authors or [], ensure_ascii=False), confidence, db.now(),
                 abstract, venue, doi, json.dumps([source]), json.dumps(tags), tn))


def backfill_evidence() -> int:
    """Rows written by v0.2 (arXiv only) lack title_norm/sources/archetypes: fill them so cross-source merging and direction snapshots see them."""
    n = 0
    with db.db() as con:
        for r in db.rows(con, "SELECT id, title, kind FROM evidence WHERE title_norm IS NULL"):
            try:
                con.execute("UPDATE evidence SET title_norm=?, sources_json=COALESCE(sources_json, ?), archetypes_json=COALESCE(archetypes_json, ?) WHERE id=?",
                            (title_norm(r["title"]), json.dumps([r["kind"]]), json.dumps(archetypes.tag(r["title"])), r["id"]))
                n += 1
            except Exception:  # unique (team, title) clash with an existing row: leave it
                pass
        con.execute("UPDATE evidence SET kind='paper' WHERE kind='arxiv'")
    return n


def team_sources(con, team_id: str, kind: str) -> list[dict]:
    return db.rows(con, "SELECT ref, verified, note FROM team_sources WHERE team_id=? AND kind=?", (team_id, kind))


def mark_check(team_id: str, source: str, status: str, n_new: int, detail: str = "", stamp: float | None = None) -> None:
    with db.db() as con:
        con.execute("INSERT OR REPLACE INTO team_checks(team_id,source,last_checked,status,n_new,detail) VALUES(?,?,?,?,?,?)",
                    (team_id, source, stamp or db.now(), status, n_new, detail[:500]))


# ---------------------------------------------------------------------------------------------- profile (direction over time)
def _year(d: str) -> int | None:
    m = re.match(r"(\d{4})", d or "")
    return int(m.group(1)) if m else None


def snapshot_team(team_id: str, as_of: str | None = None, with_llm: bool = False) -> dict:
    as_of = as_of or date.today().isoformat()
    cutoff_year = date.today().year - config.TEAM_RECENT_MONTHS // 12
    with db.db() as con:
        ev = db.rows(con, "SELECT date, title, archetypes_json, kind FROM evidence WHERE team_id=? AND kind!='team_page'", (team_id,))
    by_year: dict[str, dict[str, int]] = {}
    recent: dict[str, int] = {}
    n_recent = 0
    for e in ev:
        y = _year(e["date"])
        for a in json.loads(e["archetypes_json"] or "{}"):
            if y:
                by_year.setdefault(str(y), {}).setdefault(a, 0)
                by_year[str(y)][a] += 1
            if y and y >= cutoff_year:
                recent[a] = recent.get(a, 0) + 1
        if y and y >= cutoff_year:
            n_recent += 1
    summary = ""
    if with_llm and llm.available("team_direction") and ev:
        try:
            titles = "\n".join(f'- {e["date"][:4]} {e["title"]}' for e in sorted(ev, key=lambda e: e["date"] or "", reverse=True)[:25])
            out = llm.chat_json('Summarise a research team\'s current directions from its recent publication titles in 2-3 sentences. Reply JSON {"summary":"..."}.', titles, task="team_direction")
            summary = (out or {}).get("summary", "")
        except llm.LLMError:
            summary = ""
    with db.db() as con:
        con.execute("INSERT OR REPLACE INTO team_profiles(team_id,as_of,n_items,n_recent,by_year_json,recent_archetypes_json,summary) VALUES(?,?,?,?,?,?,?)",
                    (team_id, as_of, len(ev), n_recent, json.dumps(by_year), json.dumps(dict(sorted(recent.items(), key=lambda kv: -kv[1]))), summary))
    return {"n_items": len(ev), "n_recent": n_recent, "recent_archetypes": recent}


# ---------------------------------------------------------------------------------------------- proposals
def propose(team_id: str, min_items: int = 2) -> int:
    """Create pending proposals: emerging directions not covered by any card; card archetypes with no recent activity."""
    cutoff_year = date.today().year - config.TEAM_RECENT_MONTHS // 12
    stale_year = date.today().year - 3
    created = 0
    with db.db() as con:
        caps = db.rows(con, "SELECT id, title, archetypes_json FROM capabilities WHERE team_id=?", (team_id,))
        if not caps:
            return 0
        covered = {a for c in caps for a in json.loads(c["archetypes_json"] or "[]")}
        ev = db.rows(con, "SELECT id, date, title, archetypes_json FROM evidence WHERE team_id=? AND kind!='team_page' AND confidence!='low'", (team_id,))
        recent: dict[str, list[dict]] = {}
        last_year: dict[str, int] = {}
        for e in ev:
            y = _year(e["date"]) or 0
            for a in json.loads(e["archetypes_json"] or "{}"):
                last_year[a] = max(last_year.get(a, 0), y)
                if y >= cutoff_year:
                    recent.setdefault(a, []).append(e)
        names = archetypes.load()
        lead = max(caps, key=lambda c: len(json.loads(c["archetypes_json"] or "[]")))  # attach to the broadest card; PI can move it
        for a, items in recent.items():
            if a in covered or len(items) < min_items or a not in names:
                continue
            ids = [i["id"] for i in sorted(items, key=lambda i: i["date"], reverse=True)[:5]]
            cur = con.execute("INSERT OR IGNORE INTO card_proposals(team_id,capability_id,kind,key,payload_json,rationale,evidence_ids_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
                              (team_id, lead["id"], "add_archetype", a, json.dumps({"archetype": a, "name": names[a].get("name_en") or a}),
                               f'{len(items)} recent items (since {cutoff_year}) point to "{names[a].get("name_en") or a}", which no card of this team lists.',
                               json.dumps(ids), db.now()))
            created += cur.rowcount
        for c in caps:
            for a in json.loads(c["archetypes_json"] or "[]"):
                if a in last_year and last_year[a] >= stale_year:
                    continue
                if not ev:  # nothing harvested yet: cannot claim staleness
                    continue
                cur = con.execute("INSERT OR IGNORE INTO card_proposals(team_id,capability_id,kind,key,payload_json,rationale,evidence_ids_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
                                  (team_id, c["id"], "verify_archetype", f'{c["id"]}:{a}', json.dumps({"archetype": a}),
                                   f'Card "{c["title"]}" claims "{a}" but no harvested item since {stale_year} mentions it. Still active?', "[]", db.now()))
                created += cur.rowcount
    return created


def list_proposals(team_id: str | None = None, status: str = "pending") -> list[dict]:
    q, args = "SELECT * FROM card_proposals WHERE status=?", [status]
    if team_id:
        q += " AND team_id=?"
        args.append(team_id)
    with db.db() as con:
        out = db.rows(con, q + " ORDER BY id", tuple(args))
        for p in out:
            p["payload"] = json.loads(p.pop("payload_json") or "{}")
            ids = json.loads(p.pop("evidence_ids_json") or "[]")
            p["evidence"] = db.rows(con, f"SELECT id,title,url,date FROM evidence WHERE id IN ({','.join('?' * len(ids))})", tuple(ids)) if ids else []
    return out


def decide(proposal_id: int, accept: bool, by: str) -> dict:
    if not (by or "").strip():
        raise ValueError("'by' (decider name) is required")
    with db.db() as con:
        p = con.execute("SELECT * FROM card_proposals WHERE id=? AND status='pending'", (proposal_id,)).fetchone()
        if not p:
            raise KeyError("pending proposal not found")
        if accept:
            payload = json.loads(p["payload_json"])
            cap = con.execute("SELECT archetypes_json, needs_pi_input FROM capabilities WHERE id=?", (p["capability_id"],)).fetchone()
            if p["kind"] == "add_archetype":
                arch = json.loads(cap["archetypes_json"] or "[]")
                if payload["archetype"] not in arch:
                    arch.append(payload["archetype"])
                con.execute("UPDATE capabilities SET archetypes_json=?, status='draft', approved_by=NULL, updated_at=? WHERE id=?",
                            (json.dumps(arch), db.now(), p["capability_id"]))
            elif p["kind"] == "verify_archetype":  # accepting = "yes, this needs review": flag it on the card and return it to draft
                note = (cap["needs_pi_input"] or "") + f' Re-verify claim "{payload["archetype"]}" (no recent evidence).'
                con.execute("UPDATE capabilities SET needs_pi_input=?, status='draft', approved_by=NULL, updated_at=? WHERE id=?", (note.strip(), db.now(), p["capability_id"]))
        con.execute("UPDATE card_proposals SET status=?, decided_by=?, decided_at=? WHERE id=?", ("accepted" if accept else "rejected", by, db.now(), proposal_id))
    return {"ok": True, "status": "accepted" if accept else "rejected"}


# ---------------------------------------------------------------------------------------------- reading side
def recent_for(team_id: str, archs: list[str], n: int = 3) -> list[dict]:
    """Most recent harvested items of a team that touch the given archetypes (shown next to match results)."""
    want = set(archs)
    with db.db() as con:
        ev = db.rows(con, "SELECT id,title,url,date,confidence,archetypes_json FROM evidence WHERE team_id=? AND kind!='team_page' ORDER BY date DESC LIMIT 300", (team_id,))
    out = []
    for e in ev:
        if want & set(json.loads(e["archetypes_json"] or "{}")):
            out.append({k: e[k] for k in ("id", "title", "url", "date", "confidence")})
        if len(out) >= n:
            break
    return out


def teams_summary() -> list[dict]:
    """One row per team for the browse view: counts, latest direction snapshot and when it was last refreshed."""
    with db.db() as con:
        ts = db.rows(con, "SELECT * FROM teams ORDER BY id")
        for t in ts:
            tid = t["id"]
            t["members"] = db.jl(t.pop("members_json"))
            t["n_cards"] = con.execute("SELECT COUNT(*) FROM capabilities WHERE team_id=?", (tid,)).fetchone()[0]
            t["n_approved"] = con.execute("SELECT COUNT(*) FROM capabilities WHERE team_id=? AND status='approved'", (tid,)).fetchone()[0]
            t["n_evidence"] = con.execute("SELECT COUNT(*) FROM evidence WHERE team_id=? AND kind<>'team_page'", (tid,)).fetchone()[0]
            t["n_pending"] = con.execute("SELECT COUNT(*) FROM card_proposals WHERE team_id=? AND status='pending'", (tid,)).fetchone()[0]
            p = con.execute("SELECT as_of,n_recent,recent_archetypes_json,summary FROM team_profiles WHERE team_id=? ORDER BY as_of DESC LIMIT 1", (tid,)).fetchone()
            t["n_recent"] = p["n_recent"] if p else 0
            t["top_archetypes"] = list(json.loads(p["recent_archetypes_json"] or "{}"))[:4] if p else []
            t["summary"] = (p["summary"] if p else "") or ""
            k = con.execute("SELECT MAX(last_checked) m FROM team_checks WHERE team_id=?", (tid,)).fetchone()
            t["last_checked"] = k["m"]
            t["updated"] = {r["source"]: {"at": r["last_checked"], "status": r["status"]} for r in con.execute("SELECT source,last_checked,status FROM team_checks WHERE team_id=?", (tid,))}
            m = con.execute("SELECT MAX(light_at) l, MAX(deep_at) d, COUNT(*) n, SUM(promising) p FROM pair_scores WHERE team_id=?", (tid,)).fetchone()
            t["match"] = {"light_at": m["l"], "deep_at": m["d"], "n": m["n"], "promising": m["p"] or 0}
            t["has_page_card"] = bool(con.execute("SELECT 1 FROM capabilities WHERE team_id=? AND origin='page_auto'", (tid,)).fetchone())
            t["card_archetypes"] = sorted({a for r in con.execute("SELECT archetypes_json FROM capabilities WHERE team_id=?", (tid,)) for a in db.jl(r[0])})[:12]
    return ts


def team_overview(team_id: str) -> dict | None:
    with db.db() as con:
        t = db.rows(con, "SELECT * FROM teams WHERE id=?", (team_id,))
        if not t:
            return None
        ev = db.rows(con, "SELECT id,kind,title,url,date,venue,confidence,sources_json,archetypes_json FROM evidence WHERE team_id=? ORDER BY date DESC LIMIT 400", (team_id,))
        prof = db.rows(con, "SELECT as_of,n_items,n_recent,by_year_json,recent_archetypes_json,summary FROM team_profiles WHERE team_id=? ORDER BY as_of DESC LIMIT 12", (team_id,))
        src = db.rows(con, "SELECT kind,ref,verified,note FROM team_sources WHERE team_id=?", (team_id,))
        checks = db.rows(con, "SELECT source,last_checked,status,n_new,detail FROM team_checks WHERE team_id=?", (team_id,))
    for e in ev:
        e["sources"] = json.loads(e.pop("sources_json") or "[]")
        e["archetypes"] = json.loads(e.pop("archetypes_json") or "{}")
    for p in prof:
        p["by_year"] = json.loads(p.pop("by_year_json") or "{}")
        p["recent_archetypes"] = json.loads(p.pop("recent_archetypes_json") or "{}")
    from . import matchmaker
    return {"team": t[0], "evidence": ev, "profiles": prof, "sources": src, "checks": checks, "proposals": list_proposals(team_id),
            "matchmaking": matchmaker.pairs(team=team_id, limit=15)}


# ---------------------------------------------------------------------------------------------- runner
SOURCES = ("pages", "arxiv", "s2", "crossref", "openalex", "dblp", "scholar")


def _due(team_ids, source, recheck_days, limit=None):
    cutoff = db.now() - recheck_days * 86400
    with db.db() as con:
        ts = db.rows(con, "SELECT t.id FROM teams t LEFT JOIN team_checks k ON k.team_id=t.id AND k.source=? WHERE k.last_checked IS NULL OR k.last_checked<? "
                          "ORDER BY k.last_checked", (source, cutoff))  # never-checked first, then the stalest
    ids = [t["id"] for t in ts]
    ids = [i for i in ids if not team_ids or i in team_ids]
    return ids[:limit] if limit else ids


def recheck_days(source: str) -> float:
    return config.TEAM_PAGES_DAYS if source == "pages" else config.TEAM_RECHECK_DAYS


def run(sources: list[str] | None = None, team_ids: list[str] | None = None, force: bool = False, with_llm: bool = False, limit: int | None = None) -> dict:
    """Harvest -> snapshot -> propose, per team. One failing source/team never stops the run.
    `limit` caps the teams handled per source in this call (the scheduler uses small slices; the stalest teams go first)."""
    from . import store
    from .collectors import arxiv, scholarly, teampages
    t0 = db.now()
    sources = [s for s in (sources or list(SOURCES)) if s in SOURCES]
    out: dict = {s: {"teams": 0, "new": 0, "errors": [], "notes": []} for s in sources}
    touched: set[str] = set()
    from . import activity
    plan = {s: list(_due(team_ids, s, 0 if force else recheck_days(s), limit)) for s in sources}
    grand, seen = max(1, sum(len(v) for v in plan.values())), 0
    for s in sources:
        for k, tid in enumerate(plan[s]):
            activity.report(f"{s}: team {k + 1} of {len(plan[s])} ({tid})", done=seen, total=grand, expected_s=5)
            seen += 1
            try:
                if s == "pages":
                    r = teampages.ingest_team(tid)
                elif s == "arxiv":
                    r = arxiv.ingest_team(tid)
                elif s == "s2":
                    r = scholarly.ingest_s2(tid)
                elif s == "crossref":
                    r = scholarly.ingest_crossref(tid)
                elif s == "openalex":
                    if not config.OPENALEX_API_KEY:
                        out[s]["notes"].append("skipped: OPENALEX_API_KEY not set")
                        break
                    r = scholarly.ingest_openalex(tid)
                elif s == "dblp":
                    r = scholarly.ingest_dblp(tid)
                else:
                    r = scholarly.ingest_serpapi(tid)
                st = "error" if r.get("errors") and not r.get("new") else "ok"
                if st == "error" and any(netpolicy.is_wait(e) for e in r["errors"]):  # our own rate limit, not a failure: retry in hours, and stop hitting this host now
                    mark_check(tid, s, "waiting", 0, "; ".join(r["errors"]), stamp=netpolicy.retry_stamp(recheck_days(s)))
                    out[s]["notes"].append(f"{tid}: waiting for rate limit")
                    break
                mark_check(tid, s, st, r.get("new", 0), "; ".join(r.get("errors") or [r.get("note", "")]))
                out[s]["teams"] += 1
                out[s]["new"] += r.get("new", 0)
                out[s]["errors"] += r.get("errors") or []
                if r.get("note"):
                    out[s]["notes"].append(f"{tid}: {r['note']}")
                touched.add(tid)
            except Exception as e:
                mark_check(tid, s, "error", 0, f"{type(e).__name__}: {e}")
                out[s]["errors"].append(f"{tid}: {type(e).__name__}: {e}"[:200])
    props = 0
    for tid in touched:
        snapshot_team(tid, with_llm=with_llm)
        props += propose(tid)
    out["proposals_created"] = props
    errs = sum(len(v["errors"]) for v in out.values() if isinstance(v, dict))
    new = sum(v["new"] for v in out.values() if isinstance(v, dict))
    store.log_run("team_intel", "ok" if not errs else ("partial" if new else "failed"), json.dumps(out, ensure_ascii=False), t0)
    return out
