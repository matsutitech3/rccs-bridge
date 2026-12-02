"""Seeding and CRUD helpers shared by API, MCP, worker and CLI."""
import csv
import hashlib
import json
import os
from datetime import date

import yaml

from . import archetypes, config, db

# Evidence grade by signal kind: A direct company inquiry/meeting; B company's own stated challenge (IR/securities report issues);
# C indirect (stated R&D direction, patents, corporate publications); D web/news/job postings/manual notes; E synthesized (priors, LLM hypotheses).
GRADE_BY_SOURCE = {"company_inquiry": "A", "meeting": "A", "edinet_issues": "B", "edinet_rd": "C", "edinet": "C", "patent": "C",
                   "publication": "C", "arxiv_corp": "C", "use_case": "C", "web": "D", "job_posting": "D", "manual": "D",
                   "prior": "E", "llm_hypothesis": "E", "synthetic": "E"}
SYNTHESIZED_KINDS = ("prior", "llm_hypothesis", "synthetic")


def seed(force: bool = False) -> dict:
    """Load teams/capabilities (and synthetic demo needs) from data/. Existing DB edits survive unless force."""
    db.init()
    archetypes.reload()
    n_t = n_c = n_n = 0
    with db.db() as con:
        for f in sorted((config.DATA_DIR / "capabilities").glob("*.yaml")):
            doc = yaml.safe_load(f.read_text(encoding="utf-8-sig"))
            t = doc["team"]
            exists = con.execute("SELECT 1 FROM teams WHERE id=?", (t["id"],)).fetchone()
            if force or not exists:
                con.execute("INSERT OR REPLACE INTO teams(id,name_en,name_ja,pi,division,url,members_json) VALUES(?,?,?,?,?,?,?)",
                            (t["id"], t["name_en"], t.get("name_ja", ""), t["pi"], t.get("division", ""), t.get("url", ""),
                             json.dumps(t.get("members", []))))
                n_t += 1
            for c in doc.get("capabilities", []):
                ex = con.execute("SELECT status FROM capabilities WHERE id=?", (c["id"],)).fetchone()
                if ex and not force:
                    continue
                con.execute(
                    """INSERT OR REPLACE INTO capabilities(id,team_id,title,title_ja,summary,summary_ja,archetypes_json,
                       demonstrated_scale,trl,constraints,evidence_json,status,approved_by,last_verified,needs_pi_input,updated_at)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (c["id"], t["id"], c["title"], c.get("title_ja", ""), c["summary"], c.get("summary_ja", ""),
                     json.dumps(c.get("archetypes", [])), c.get("demonstrated_scale", ""), int(c.get("trl", 4)),
                     c.get("constraints", ""), json.dumps(c.get("evidence", [])), "draft", None, None,
                     c.get("needs_pi_input", ""), db.now()))
                n_c += 1
        ts = config.DATA_DIR / "team_sources.yaml"
        if ts.exists():
            for tid, spec in (yaml.safe_load(ts.read_text(encoding="utf-8-sig")).get("teams") or {}).items():
                if not con.execute("SELECT 1 FROM teams WHERE id=?", (tid,)).fetchone():
                    continue
                for kind, refs in (("page", spec.get("pages") or []), ("alias", spec.get("aliases") or []), ("openalex_author", [spec["openalex_author"]] if spec.get("openalex_author") else []),
                                   ("orcid", [spec["orcid"]] if spec.get("orcid") else []), ("dblp_pid", [spec["dblp_pid"]] if spec.get("dblp_pid") else []),
                                   ("scholar_user", [spec["scholar_user"]] if spec.get("scholar_user") else [])):
                    for ref in refs:
                        con.execute("INSERT OR IGNORE INTO team_sources(team_id,kind,ref,verified,note,created_at) VALUES(?,?,?,?,?,?)",
                                    (tid, kind, ref, int(bool(spec.get("verified", kind in ("page", "alias")))), "from data/team_sources.yaml", db.now()))
        if config.LOAD_SYNTHETIC:
            p = config.DATA_DIR / "needs_synthetic.yaml"
            if p.exists():
                for n in yaml.safe_load(p.read_text(encoding="utf-8-sig"))["needs"]:
                    n_n += add_need(con, source="synthetic", synthetic=True, **n) is not None
    from . import org, teamintel
    o = org.seed(force)
    teamintel.backfill_evidence()
    return {"teams": n_t, "capabilities": n_c, "synthetic_needs": n_n, "org": o}


def add_need(con, *, source="manual", company="", sector="", title="", text="", url="", published="",
             grade=None, rd_spend_jpy_m=None, synthetic=False, source_key=None, company_id=None, kind=None,
             signal_date=None, provenance=None, tags_extra=None) -> int | None:
    """Insert one observation (immutable; dedup by source_key). `kind` defaults to `source`; synthesized kinds are flagged synthetic."""
    text = (text or "").strip()
    if not (title or text):
        raise ValueError("need requires title or text")
    kind = kind or source
    if kind in SYNTHESIZED_KINDS:
        synthetic = True
    key = source_key or hashlib.sha1(f"{source}|{company_id or company}|{title}|{text[:300]}".encode()).hexdigest()
    if con.execute("SELECT 1 FROM needs WHERE source_key=?", (key,)).fetchone():
        return None
    tags = archetypes.tag(f"{title}\n{text}")
    for a, w in (tags_extra or {}).items():  # curated/prior archetype hints merge in (never lower an existing score)
        tags[a] = max(tags.get(a, 0.0), float(w))
    cur = con.execute(
        """INSERT INTO needs(source,source_key,company,sector,title,text,url,published,grade,rd_spend_jpy_m,archetypes_json,synthetic,created_at,
                             company_id,kind,signal_date,provenance_json)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (source, key, company, sector, title, text, url, published, grade or GRADE_BY_SOURCE.get(kind, GRADE_BY_SOURCE.get(source, "D")),
         rd_spend_jpy_m, json.dumps(tags), int(synthetic), db.now(), company_id, kind, signal_date or published or None,
         json.dumps(provenance or {}, ensure_ascii=False)))
    return cur.lastrowid


def import_needs_csv(path: str, source: str = "manual") -> int:
    """CSV columns: company,sec_code(optional, links to the registry),sector,title,text,url,published,grade,kind(optional: use_case, patent, ...).
    Use for JPO patents, published use cases, meeting notes, any manual intake."""
    n = 0
    with db.db() as con, open(path, newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            cid = None
            if r.get("sec_code"):
                row = con.execute("SELECT id FROM companies WHERE sec_code=?", (r["sec_code"].strip(),)).fetchone()
                cid = row[0] if row else None
            n += add_need(con, source=source, company=r.get("company", ""), sector=r.get("sector", ""),
                          title=r.get("title", ""), text=r.get("text", ""), url=r.get("url", ""),
                          published=r.get("published", ""), grade=r.get("grade") or None, company_id=cid,
                          kind=r.get("kind") or source, provenance={"import": os.path.basename(path)}) is not None
    return n


def approve(cap_id: str, by: str) -> bool:
    with db.db() as con:
        cur = con.execute("UPDATE capabilities SET status='approved', approved_by=?, last_verified=?, updated_at=? WHERE id=?",
                          (by, date.today().isoformat(), db.now(), cap_id))
        return cur.rowcount > 0


def load_capabilities(con, status: str | None = None) -> list[dict]:
    q = ("SELECT c.*, t.name_en AS team_name, t.name_ja AS team_name_ja, t.pi AS pi, t.url AS team_url "
         "FROM capabilities c JOIN teams t ON t.id=c.team_id")
    args = ()
    if status:
        q += " WHERE c.status=?"
        args = (status,)
    out = db.rows(con, q, args)
    for r in out:
        r["archetypes"] = db.jl(r.pop("archetypes_json"))
        r["evidence"] = db.jl(r.pop("evidence_json"))
    return out


def load_needs(con, limit: int = 5000, synthetic: bool | None = None) -> list[dict]:
    q, args = "SELECT * FROM needs", ()
    if synthetic is not None:
        q += " WHERE synthetic=?"
        args = (int(synthetic),)
    q += " ORDER BY id DESC LIMIT ?"
    out = db.rows(con, q, args + (limit,))
    for r in out:
        r["archetypes"] = json.loads(r.pop("archetypes_json") or "{}")
    return out


def log_run(kind: str, status: str, detail: str, started: float) -> None:
    with db.db() as con:
        con.execute("INSERT INTO runs(kind,started,finished,status,detail) VALUES(?,?,?,?,?)",
                    (kind, started, db.now(), status, detail[:2000]))
