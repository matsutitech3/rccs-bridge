"""Full-text search over everything the system knows: R-CCS teams/units, capability cards, research items, companies, company needs/signals and news.

SQLite FTS5 does the matching. Text is pre-tokenised by us (English words, Japanese as overlapping character pairs) so the same code finds
"気候モデル" inside a longer Japanese sentence and "co-design" or a securities code. The index lives in the same database, is rebuilt per kind
only when that kind's rows changed (cheap signature check), and every hit carries a timestamp of when its record was last updated.
"""
import json
import re
import time
import unicodedata

from . import db

KINDS = ("team", "capability", "paper", "company", "need", "news", "press")
KIND_LABEL = {"team": "Research teams / units", "capability": "Capability cards", "paper": "Research items", "company": "Companies",
              "need": "Company needs & signals", "news": "News", "press": "R-CCS news & press"}
_WORD = re.compile(r"[a-z0-9]+")
_CJK_RUN = re.compile(r"[぀-ヿ㐀-䶿一-鿿ｦ-ﾟー]+")
_SPLIT = re.compile(r"([぀-ヿ㐀-䶿一-鿿ｦ-ﾟー]+)")


def norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "").lower()


def tokenize(text: str) -> list[str]:
    """Index-side tokens: ASCII alphanumeric words, and every adjacent pair of characters inside a Japanese/Chinese run."""
    t = norm(text)
    out: list[str] = []
    for part in _SPLIT.split(t):
        if not part:
            continue
        if _CJK_RUN.fullmatch(part):
            run = part.replace("ー", "")
            out.extend(run[i:i + 2] for i in range(len(run) - 1)) if len(run) > 1 else out.append(run)
        else:
            out.extend(_WORD.findall(part))
    return out


def fts_query(q: str, mode: str = "all") -> tuple[str, list[str]]:
    """Turn what the person typed into an FTS5 MATCH string plus the plain terms (for highlighting)."""
    t = norm(q).strip()
    terms: list[str] = []
    clauses: list[str] = []
    for part in _SPLIT.split(t):
        if not part.strip():
            continue
        if _CJK_RUN.fullmatch(part):
            run = part.replace("ー", "")
            if len(run) >= 2:
                clauses.append('"' + " ".join(run[i:i + 2] for i in range(len(run) - 1)) + '"')  # adjacent pairs = the substring
            elif run:
                clauses.append(f'"{run}"')
            terms.append(part)
        else:
            for w in re.findall(r"[a-z0-9][a-z0-9\-\+\.]*[a-z0-9]|[a-z0-9]", part):
                words = _WORD.findall(w)
                if not words:
                    continue
                clauses.append('"' + " ".join(words) + '"' + ("*" if len(w) >= 2 else ""))
                terms.append(w)
    if not clauses:
        return "", []
    return (" AND " if mode == "all" else " OR ").join(clauses), terms


# ------------------------------------------------------------------------------------------------------ documents
def _stamp(*vals) -> float | None:
    v = [x for x in vals if x]
    return max(v) if v else None


def _docs_team(con):
    for t in db.rows(con, "SELECT * FROM teams"):
        caps = db.rows(con, "SELECT title,title_ja,summary,summary_ja FROM capabilities WHERE team_id=?", (t["id"],))
        prof = con.execute("SELECT summary FROM team_profiles WHERE team_id=? ORDER BY as_of DESC LIMIT 1", (t["id"],)).fetchone()
        page = con.execute("SELECT abstract FROM evidence WHERE team_id=? AND kind='team_page' ORDER BY id DESC LIMIT 1", (t["id"],)).fetchone()
        chk = con.execute("SELECT MAX(last_checked) m FROM team_checks WHERE team_id=?", (t["id"],)).fetchone()["m"]
        body = " ".join(x for x in [t["pi"], t["division"], t["sub_en"], t["name_ja"], " ".join(f'{c["title"]} {c["title_ja"]} {c["summary"]} {c["summary_ja"]}' for c in caps),
                                    prof["summary"] if prof else "", (page["abstract"] or "")[:2500] if page else ""] if x)
        yield {"ref": t["id"], "title": t["name_en"] + (f' ({t["sub_en"]})' if t["sub_en"] else ""), "title_ja": t["name_ja"] or "", "body": body,
               "url": t["url"] or "", "stamp": chk}


def _docs_capability(con):
    for c in db.rows(con, "SELECT c.*, t.name_en AS tn, t.name_ja AS tnj, t.pi AS pi FROM capabilities c JOIN teams t ON t.id=c.team_id"):
        yield {"ref": c["id"], "title": c["title"], "title_ja": c["title_ja"] or "",
               "body": " ".join(x for x in [c["summary"], c["summary_ja"], c["demonstrated_scale"], c["constraints"], c["tn"], c["tnj"], c["pi"]] if x),
               "url": "", "stamp": c["updated_at"], "extra": {"team_id": c["team_id"], "status": c["status"]}}


def _docs_paper(con):
    for e in db.rows(con, "SELECT e.id,e.team_id,e.title,e.abstract,e.venue,e.authors_json,e.url,e.date,e.created_at,t.name_en tn FROM evidence e "
                          "JOIN teams t ON t.id=e.team_id WHERE e.kind<>'team_page'"):
        au = ", ".join(json.loads(e["authors_json"] or "[]")[:12]) if e["authors_json"] else ""
        yield {"ref": str(e["id"]), "title": e["title"], "title_ja": "", "body": " ".join(x for x in [e["abstract"] or "", e["venue"] or "", au, e["tn"], e["date"] or ""] if x),
               "url": e["url"] if (e["url"] or "").startswith("http") else "", "stamp": e["created_at"], "extra": {"team_id": e["team_id"]}}


def _docs_company(con):
    facts: dict[str, list[str]] = {}
    for r in con.execute("SELECT company_id, key, value_text, value_num FROM company_facts WHERE key IN ('blurb','description','business','summary','industry','hq','founded') "
                         "OR key LIKE 'wikipedia%' OR key LIKE 'wikidata%'"):
        facts.setdefault(r["company_id"], []).append(f'{r["value_text"] or ""}')
    checks = {r["company_id"]: r["m"] for r in con.execute("SELECT company_id, MAX(last_checked) m FROM company_checks GROUP BY company_id")}
    for c in con.execute("SELECT * FROM companies"):
        body = " ".join(x for x in [c["name_en"], c["sec_code"], c["edinet_code"], c["market"], c["industry33"], c["industry17"], c["address"], c["website"],
                                    " ".join(facts.get(c["id"], [])[:6])] if x)
        yield {"ref": c["id"], "title": c["name_ja"] or c["name_en"] or c["id"], "title_ja": c["name_en"] or "", "body": body, "url": c["website"] or "",
               "stamp": _stamp(checks.get(c["id"]), c["updated_at"]), "extra": {"sec_code": c["sec_code"], "tracked": c["tracked"]}}


def _docs_need(con):
    for n in con.execute("SELECT id,company,title,text,url,created_at,source,kind,synthetic FROM needs"):
        yield {"ref": str(n["id"]), "title": n["title"] or (n["text"] or "")[:80], "title_ja": "", "body": " ".join(x for x in [n["text"], n["company"], n["kind"] or n["source"]] if x),
               "url": n["url"] or "", "stamp": n["created_at"], "extra": {"synthetic": n["synthetic"]}}


def _docs_news(con):
    for n in con.execute("SELECT n.id,n.company_id,n.title,n.url,n.outlet,n.published,n.fetched_at,c.name_ja,c.name_en FROM company_news n "
                         "LEFT JOIN companies c ON c.id=n.company_id"):
        yield {"ref": n["company_id"], "title": n["title"] or "", "title_ja": "", "body": " ".join(x for x in [n["name_ja"], n["name_en"], n["outlet"], n["published"]] if x),
               "url": n["url"], "stamp": n["fetched_at"], "extra": {"published": n["published"]}}


def _docs_press(con):
    for n in con.execute("SELECT id,url,date,title,summary,body,fetched_at,found_at FROM rccs_news"):
        yield {"ref": n["id"], "title": n["title"] or "", "title_ja": "", "body": " ".join(x for x in [n["summary"], n["body"], n["date"]] if x),
               "url": n["url"], "stamp": n["fetched_at"] or n["found_at"], "extra": {"published": n["date"]}}


DOCS = {"team": _docs_team, "capability": _docs_capability, "paper": _docs_paper, "company": _docs_company, "need": _docs_need, "news": _docs_news, "press": _docs_press}
SIG = {
    "team": "SELECT (SELECT COUNT(*) FROM teams)||'|'||COALESCE((SELECT MAX(last_checked) FROM team_checks),0)||'|'||(SELECT COUNT(*) FROM capabilities)"
            "||'|'||COALESCE((SELECT MAX(updated_at) FROM capabilities),0)||'|'||COALESCE((SELECT MAX(id) FROM team_profiles),0)||'|'||(SELECT COUNT(*) FROM evidence WHERE kind='team_page')",
    "capability": "SELECT COUNT(*)||'|'||COALESCE(MAX(updated_at),0)||'|'||SUM(status='approved') FROM capabilities",
    "paper": "SELECT COUNT(*)||'|'||COALESCE(MAX(id),0)||'|'||COALESCE(SUM(LENGTH(COALESCE(abstract,''))),0) FROM evidence WHERE kind<>'team_page'",
    "company": "SELECT (SELECT COUNT(*) FROM companies)||'|'||COALESCE((SELECT MAX(updated_at) FROM companies),0)||'|'||COALESCE((SELECT MAX(last_checked) FROM company_checks),0)"
               "||'|'||(SELECT COUNT(*) FROM company_facts)",
    "need": "SELECT COUNT(*)||'|'||COALESCE(MAX(id),0) FROM needs",
    "news": "SELECT COUNT(*)||'|'||COALESCE(MAX(id),0) FROM company_news",
    "press": "SELECT COUNT(*)||'|'||COALESCE(MAX(fetched_at),0) FROM rccs_news",
}


def _build(con, kind: str) -> int:
    con.execute("DELETE FROM search_idx WHERE kind=?", (kind,))
    n = 0
    rows = []
    for d in DOCS[kind](con):
        title = d["title"] or ""
        tok = " ".join(tokenize(f'{title} {d.get("title_ja","")}') * 2 + tokenize(d["body"]))  # title counts double
        rows.append((kind, d["ref"], title, d["body"][:4000], d.get("url", ""), json.dumps({"t": d.get("stamp"), **(d.get("extra") or {})}), tok))
        n += 1
    con.executemany("INSERT INTO search_idx(kind,ref,title,body,url,stamp,tok) VALUES(?,?,?,?,?,?,?)", rows)
    return n


def ensure_fresh(kinds: tuple[str, ...] | None = None, force: bool = False) -> dict:
    """Rebuild the kinds whose source rows changed. Returns {kind: rows} for the rebuilt ones."""
    built = {}
    with db.db() as con:
        for k in kinds or KINDS:
            sig = con.execute(SIG[k]).fetchone()[0]
            cur = con.execute("SELECT signature FROM search_state WHERE kind=?", (k,)).fetchone()
            if force or not cur or cur["signature"] != sig:
                n = _build(con, k)
                con.execute("INSERT OR REPLACE INTO search_state(kind,signature,n,built_at) VALUES(?,?,?,?)", (k, sig, n, db.now()))
                built[k] = n
    return built


def _snippet(body: str, terms: list[str], width: int = 90) -> list[list]:
    """[[text, is_hit], ...] around the first hit, from the original (untokenised) text."""
    nb = unicodedata.normalize("NFKC", body or "")
    low = nb.lower()
    pos, hit = -1, ""
    for t in terms:
        i = low.find(t.lower())
        if i >= 0 and (pos < 0 or i < pos):
            pos, hit = i, t
    if pos < 0:
        return [[nb[: width * 2], False]] if nb else []
    a, b = max(0, pos - width // 2), min(len(nb), pos + len(hit) + width * 3 // 2)
    seg = nb[a:b]
    parts, i, low_seg = [], 0, seg.lower()
    spans = sorted({(m.start(), m.end()) for t in terms for m in re.finditer(re.escape(t.lower()), low_seg)})
    for s, e in spans:
        if s < i:
            continue
        if s > i:
            parts.append([seg[i:s], False])
        parts.append([seg[s:e], True])
        i = e
    if i < len(seg):
        parts.append([seg[i:], False])
    if a > 0:
        parts.insert(0, ["… ", False])
    if b < len(nb):
        parts.append([" …", False])
    return parts


def search(q: str, kinds: list[str] | None = None, limit: int = 40, per_kind: int = 10, tracked_only: bool = False) -> dict:
    t0 = time.time()
    ensure_fresh()
    kinds = [k for k in (kinds or KINDS) if k in KINDS]
    out = {"q": q, "relaxed": False, "groups": [], "total": 0, "terms": []}
    for mode in ("all", "any"):
        match, terms = fts_query(q, mode)
        out["terms"] = terms
        if not match:
            break
        groups = []
        with db.db() as con:
            for k in kinds:
                try:
                    cnt = con.execute("SELECT COUNT(*) FROM search_idx WHERE search_idx MATCH ? AND kind=?", (match, k)).fetchone()[0]
                    rows = con.execute("SELECT kind,ref,title,body,url,stamp,bm25(search_idx,0,0,0,0,0,0,1.0) AS r FROM search_idx WHERE search_idx MATCH ? AND kind=? "
                                       "ORDER BY r LIMIT ?", (match, k, per_kind if len(kinds) > 1 else limit)).fetchall()
                except Exception:
                    continue
                if not cnt:
                    continue
                items = []
                for r in rows:
                    st = json.loads(r["stamp"] or "{}")
                    items.append({"kind": k, "ref": r["ref"], "title": r["title"], "snippet": _snippet(r["body"], terms), "url": r["url"], "updated": st.pop("t", None),
                                  "score": round(-r["r"], 3), "extra": st})
                groups.append({"kind": k, "label": KIND_LABEL[k], "n": cnt, "items": items})
        if groups or mode == "any" or len(terms) < 2:
            out["groups"], out["relaxed"] = groups, (mode == "any" and bool(groups))
            break
    out["total"] = sum(g["n"] for g in out["groups"])
    out["took_ms"] = round((time.time() - t0) * 1000)
    return out


def status() -> dict:
    with db.db() as con:
        return {r["kind"]: {"n": r["n"], "built_at": r["built_at"]} for r in con.execute("SELECT * FROM search_state")}
