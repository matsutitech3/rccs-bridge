"""SQLite store (WAL). Plain relational schema so a later move to PostgreSQL+pgvector is mechanical.

IMPORTANT on Docker for Windows: keep the DB on a Docker *named volume* (Linux ext4), never on a
bind mount of an NTFS folder - SQLite locking is unreliable over the Windows file share.
"""
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS teams(
  id TEXT PRIMARY KEY, name_en TEXT, name_ja TEXT, pi TEXT, division TEXT, url TEXT, members_json TEXT DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS capabilities(
  id TEXT PRIMARY KEY, team_id TEXT, title TEXT, title_ja TEXT, summary TEXT, summary_ja TEXT,
  archetypes_json TEXT DEFAULT '[]', demonstrated_scale TEXT, trl INTEGER DEFAULT 4,
  constraints TEXT, evidence_json TEXT DEFAULT '[]', status TEXT DEFAULT 'draft',
  approved_by TEXT, last_verified TEXT, needs_pi_input TEXT, updated_at REAL
);
CREATE TABLE IF NOT EXISTS needs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT, source_key TEXT UNIQUE, company TEXT, sector TEXT,
  title TEXT, text TEXT, url TEXT, published TEXT, grade TEXT DEFAULT 'D', rd_spend_jpy_m REAL,
  archetypes_json TEXT, synthetic INTEGER DEFAULT 0, created_at REAL
);
CREATE TABLE IF NOT EXISTS evidence(
  id INTEGER PRIMARY KEY AUTOINCREMENT, team_id TEXT, kind TEXT, title TEXT, url TEXT UNIQUE, date TEXT,
  authors_json TEXT, confidence TEXT DEFAULT 'low', created_at REAL
);
CREATE TABLE IF NOT EXISTS matches(
  id INTEGER PRIMARY KEY AUTOINCREMENT, need_id INTEGER, need_text TEXT, mode TEXT, result_json TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS feedback(
  id INTEGER PRIMARY KEY AUTOINCREMENT, match_id INTEGER, team_id TEXT, rating INTEGER, rater TEXT, note TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, started REAL, finished REAL, status TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS companies(
  id TEXT PRIMARY KEY, country TEXT DEFAULT 'JP', name_ja TEXT, name_en TEXT, name_norm TEXT, sec_code TEXT, edinet_code TEXT,
  corp_number TEXT, market TEXT, industry33_code TEXT, industry33 TEXT, industry17 TEXT, size_class TEXT, capital_jpy REAL,
  fiscal_year_end TEXT, address TEXT, website TEXT, openalex_id TEXT, tracked INTEGER DEFAULT 0,
  source TEXT, source_detail TEXT, first_seen REAL, updated_at REAL
);
CREATE TABLE IF NOT EXISTS company_checks(
  company_id TEXT, source TEXT, last_checked REAL, status TEXT, n_new INTEGER DEFAULT 0, detail TEXT,
  PRIMARY KEY(company_id, source)
);
CREATE TABLE IF NOT EXISTS company_profiles(
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id TEXT, as_of TEXT, n_signals INTEGER, n_real INTEGER, best_grade TEXT,
  archetypes_json TEXT, basis TEXT, UNIQUE(company_id, as_of)
);
CREATE TABLE IF NOT EXISTS company_links(
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id TEXT NOT NULL, kind TEXT NOT NULL, url TEXT NOT NULL, label TEXT, source TEXT,
  verified INTEGER DEFAULT 0, hidden INTEGER DEFAULT 0, added_at REAL, UNIQUE(company_id, url)
);
CREATE INDEX IF NOT EXISTS idx_links_company ON company_links(company_id);
CREATE TABLE IF NOT EXISTS company_facts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id TEXT NOT NULL, key TEXT NOT NULL, period TEXT NOT NULL DEFAULT '',
  value_num REAL, value_text TEXT NOT NULL DEFAULT '', unit TEXT, source TEXT NOT NULL, url TEXT, fetched_at REAL,
  UNIQUE(company_id, key, period, source, value_text)
);
CREATE INDEX IF NOT EXISTS idx_facts_company ON company_facts(company_id, key);
CREATE TABLE IF NOT EXISTS company_news(
  id INTEGER PRIMARY KEY AUTOINCREMENT, company_id TEXT NOT NULL, title TEXT, url TEXT NOT NULL, published TEXT, outlet TEXT,
  source TEXT, fetched_at REAL, UNIQUE(company_id, url)
);
CREATE INDEX IF NOT EXISTS idx_news_company ON company_news(company_id, published);
CREATE TABLE IF NOT EXISTS search_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT, provider TEXT, query TEXT, n_results INTEGER, created_at REAL
);
CREATE TABLE IF NOT EXISTS team_sources(
  id INTEGER PRIMARY KEY AUTOINCREMENT, team_id TEXT, kind TEXT, ref TEXT, verified INTEGER DEFAULT 0, note TEXT, created_at REAL,
  UNIQUE(team_id, kind, ref)
);
CREATE TABLE IF NOT EXISTS team_checks(
  team_id TEXT, source TEXT, last_checked REAL, status TEXT, n_new INTEGER DEFAULT 0, detail TEXT, PRIMARY KEY(team_id, source)
);
CREATE TABLE IF NOT EXISTS team_profiles(
  id INTEGER PRIMARY KEY AUTOINCREMENT, team_id TEXT, as_of TEXT, n_items INTEGER, n_recent INTEGER, by_year_json TEXT,
  recent_archetypes_json TEXT, summary TEXT, UNIQUE(team_id, as_of)
);
CREATE TABLE IF NOT EXISTS card_proposals(
  id INTEGER PRIMARY KEY AUTOINCREMENT, team_id TEXT, capability_id TEXT, kind TEXT, key TEXT, payload_json TEXT, rationale TEXT,
  evidence_ids_json TEXT, status TEXT DEFAULT 'pending', decided_by TEXT, decided_at REAL, created_at REAL, UNIQUE(team_id, kind, key)
);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT, updated_at REAL);
CREATE TABLE IF NOT EXISTS ai_providers(
  id TEXT PRIMARY KEY, label TEXT, kind TEXT, base_url TEXT, model TEXT, api_key TEXT, enabled INTEGER DEFAULT 1, notes TEXT, created_at REAL
);
CREATE TABLE IF NOT EXISTS ai_routing(task TEXT PRIMARY KEY, provider_id TEXT);
CREATE TABLE IF NOT EXISTS divisions(id TEXT PRIMARY KEY, name_en TEXT, name_ja TEXT, url TEXT, sort INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS host_limits(
  host TEXT PRIMARY KEY, last_request REAL DEFAULT 0, day TEXT, n_today INTEGER DEFAULT 0, backoff_until REAL DEFAULT 0,
  n_429 INTEGER DEFAULT 0, last_status INTEGER, updated_at REAL
);
CREATE TABLE IF NOT EXISTS schedule(
  job TEXT PRIMARY KEY, interval_s REAL, last_start REAL, last_end REAL, last_status TEXT, last_detail TEXT, enabled INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS pair_scores(
  company_id TEXT NOT NULL, team_id TEXT NOT NULL, light_score REAL, coverage REAL, text_sim REAL, shared_json TEXT, n_signals INTEGER DEFAULT 0,
  best_need_id INTEGER, promising INTEGER DEFAULT 0, light_at REAL, deep_status TEXT, deep_match_id INTEGER, deep_at REAL, deep_detail TEXT,
  deep_score REAL, review TEXT DEFAULT 'new', PRIMARY KEY(company_id, team_id)
);
CREATE INDEX IF NOT EXISTS idx_pair_score ON pair_scores(light_score);
CREATE INDEX IF NOT EXISTS idx_pair_team ON pair_scores(team_id, light_score);
CREATE TABLE IF NOT EXISTS match_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, started REAL, finished REAL, status TEXT, n_companies INTEGER DEFAULT 0, n_teams INTEGER DEFAULT 0,
  n_pairs INTEGER DEFAULT 0, n_promising INTEGER DEFAULT 0, n_deep INTEGER DEFAULT 0, detail TEXT
);
CREATE TABLE IF NOT EXISTS media(
  owner_kind TEXT NOT NULL, owner_id TEXT NOT NULL, role TEXT NOT NULL, src_url TEXT, page_url TEXT, label TEXT, alts_json TEXT, content_type TEXT, data BLOB,
  bytes INTEGER DEFAULT 0, status TEXT DEFAULT 'new', detail TEXT, found_at REAL, fetched_at REAL, PRIMARY KEY(owner_kind, owner_id, role)
);
CREATE TABLE IF NOT EXISTS media_checks(owner_kind TEXT NOT NULL, owner_id TEXT NOT NULL, checked_at REAL, status TEXT, detail TEXT, PRIMARY KEY(owner_kind, owner_id));
CREATE TABLE IF NOT EXISTS rccs_news(
  id TEXT PRIMARY KEY, url TEXT, date TEXT, title TEXT, categories TEXT DEFAULT '', summary TEXT DEFAULT '', body TEXT DEFAULT '', image_url TEXT DEFAULT '',
  source TEXT, status TEXT DEFAULT 'new', detail TEXT DEFAULT '', found_at REAL, fetched_at REAL
);
CREATE TABLE IF NOT EXISTS rccs_news_teams(news_id TEXT NOT NULL, team_id TEXT NOT NULL, why TEXT, PRIMARY KEY(news_id, team_id));
CREATE INDEX IF NOT EXISTS idx_rccs_news_date ON rccs_news(date);
CREATE INDEX IF NOT EXISTS idx_rccs_news_team ON rccs_news_teams(team_id);
CREATE VIRTUAL TABLE IF NOT EXISTS search_idx USING fts5(
  kind UNINDEXED, ref UNINDEXED, title UNINDEXED, body UNINDEXED, url UNINDEXED, stamp UNINDEXED, tok, tokenize='unicode61'
);
CREATE TABLE IF NOT EXISTS search_state(kind TEXT PRIMARY KEY, signature TEXT, n INTEGER, built_at REAL);
CREATE INDEX IF NOT EXISTS idx_cap_team ON capabilities(team_id);
CREATE INDEX IF NOT EXISTS idx_comp_sec ON companies(sec_code);
CREATE INDEX IF NOT EXISTS idx_comp_tracked ON companies(tracked);
CREATE INDEX IF NOT EXISTS idx_prof_comp ON company_profiles(company_id, as_of);
CREATE INDEX IF NOT EXISTS idx_need_src ON needs(source);
"""


def connect() -> sqlite3.Connection:
    Path(config.DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(config.DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=30000")
    con.execute("PRAGMA foreign_keys=ON")
    return con


@contextmanager
def db():
    con = connect()
    try:
        yield con
        con.commit()
    finally:
        con.close()


NEEDS_EXTRA_COLUMNS = {"company_id": "TEXT", "kind": "TEXT", "signal_date": "TEXT", "provenance_json": "TEXT"}


EVIDENCE_EXTRA_COLUMNS = {"abstract": "TEXT", "venue": "TEXT", "doi": "TEXT", "sources_json": "TEXT", "archetypes_json": "TEXT", "title_norm": "TEXT"}


TEAMS_EXTRA_COLUMNS = {"kind": "TEXT DEFAULT 'team'", "division_id": "TEXT", "sub_en": "TEXT", "org_seen": "REAL"}
PAIR_EXTRA_COLUMNS = {"deep_fp": "TEXT"}
CAP_EXTRA_COLUMNS = {"origin": "TEXT DEFAULT 'curated'", "source_url": "TEXT", "page_hash": "TEXT"}


def _migrate(con) -> None:
    have = {r[1] for r in con.execute("PRAGMA table_info(teams)")}
    for col, typ in TEAMS_EXTRA_COLUMNS.items():
        if col not in have:
            con.execute(f"ALTER TABLE teams ADD COLUMN {col} {typ}")
    have = {r[1] for r in con.execute("PRAGMA table_info(capabilities)")}
    for col, typ in CAP_EXTRA_COLUMNS.items():
        if col not in have:
            con.execute(f"ALTER TABLE capabilities ADD COLUMN {col} {typ}")
    have = {r[1] for r in con.execute("PRAGMA table_info(pair_scores)")}
    for col, typ in PAIR_EXTRA_COLUMNS.items():
        if col not in have:
            con.execute(f"ALTER TABLE pair_scores ADD COLUMN {col} {typ}")
    have = {r[1] for r in con.execute("PRAGMA table_info(needs)")}
    for col, typ in NEEDS_EXTRA_COLUMNS.items():
        if col not in have:
            con.execute(f"ALTER TABLE needs ADD COLUMN {col} {typ}")
    have = {r[1] for r in con.execute("PRAGMA table_info(evidence)")}
    for col, typ in EVIDENCE_EXTRA_COLUMNS.items():
        if col not in have:
            con.execute(f"ALTER TABLE evidence ADD COLUMN {col} {typ}")
    try:  # one item per team per normalised title, whichever source delivered it first
        con.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_evidence_title ON evidence(team_id, title_norm) WHERE title_norm IS NOT NULL")
    except Exception:
        pass
    con.execute("CREATE INDEX IF NOT EXISTS idx_need_company ON needs(company_id)")
    # v0.4.7: the EDINET code list gives capital in millions of yen; earlier versions stored it unscaled. Fix once.
    if not con.execute("SELECT 1 FROM settings WHERE key='migrate.capital_x1e6'").fetchone():
        con.execute("UPDATE companies SET capital_jpy=capital_jpy*1000000 WHERE capital_jpy IS NOT NULL AND capital_jpy<10000000")
        con.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES('migrate.capital_x1e6','done',?)", (now(),))


def init() -> None:
    with db() as con:
        con.executescript(SCHEMA)
        _migrate(con)


def rows(con, sql: str, args=()) -> list[dict]:
    return [dict(r) for r in con.execute(sql, args).fetchall()]


def jl(s):
    try:
        return json.loads(s) if s else []
    except Exception:
        return []


def now() -> float:
    return time.time()
