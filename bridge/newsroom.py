"""R-CCS newsroom: news, press releases and Fugaku research highlights, linked to the teams they are about.

Sources (public pages, read through `netpolicy.Client` + `companyintel.safe_get`: robots.txt honoured, public hosts only, size capped, r-ccs.riken.jp
spaced 5 s and capped per day):
  * https://www.r-ccs.riken.jp/en/outreach/topics/            News & Announcements (includes Press Releases); entries /en/outreach/topics/YYYYMMDD-N/
  * https://www.r-ccs.riken.jp/en/fugaku/research/press/      "Research Highlights": press releases of research done with Fugaku
Year pages linked from a listing are followed for the last NEWS_ARCHIVE_YEARS years. Each new entry page is read once for its title, summary, first
paragraphs and own picture (og:image, cached through media.py as news/<id>/hero; generic site pictures are ignored). An entry is linked to a team when
the text names the team, its principal or one of its listed members (`rccs_news_teams.why` says which). Nothing here contacts anyone.
"""
import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import httpx

from . import config, db, media, netpolicy
from .collectors import websearch

LISTS = (("https://www.r-ccs.riken.jp/en/outreach/topics/", "News"),
         ("https://www.r-ccs.riken.jp/en/fugaku/research/press/", "Research using Fugaku"))
ENTRY_RE = re.compile(r"/en/outreach/topics/(\d{8})-(\d+)/")
RIKEN_PR_RE = re.compile(r"^https?://(?:www\.)?riken\.jp/(?:en/)?pr/(?:press|news)/(\d{4})/(\d{8})_(\d+)/")
DEFAULT_IMG = re.compile(r"/outreach-\d+\.jpg|ogp_default|noimage|no_image|/common/|logo", re.I)
HOME_HOSTS = ("r-ccs.riken.jp", "riken.jp")


class _Links(HTMLParser):
    """Anchors (href + text) and <option value> / <a> year links of a listing page."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.a: list[tuple[str, str]] = []
        self.opts: list[str] = []
        self._href, self._txt = None, []

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if tag == "a" and d.get("href"):
            self._href, self._txt = d["href"], []
        elif tag == "option" and d.get("value"):
            self.opts.append(d["value"])

    def handle_data(self, data):
        if self._href is not None:
            self._txt.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.a.append((self._href, " ".join("".join(self._txt).split())))
            self._href = None


def _entry_id(url: str) -> str | None:
    m = ENTRY_RE.search(url)
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    m = RIKEN_PR_RE.match(url)
    return f"riken-{m.group(2)}_{m.group(3)}" if m else None


def parse_list(html: str, base: str, source: str) -> tuple[list[dict], list[str]]:
    """(entries, year-page urls) found in a listing page. Entries carry id, url, date (ISO), title, source."""
    p = _Links()
    p.feed(html)
    out: dict[str, dict] = {}
    for href, text in p.a:
        url = urljoin(base, href.split("#")[0])
        eid = _entry_id(url)
        if not eid:
            continue
        m = re.search(r"(\d{4})(\d{2})(\d{2})", eid)
        date = f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else ""
        e = out.setdefault(eid, {"id": eid, "url": url, "date": date, "title": "", "source": source})
        if len(text) > len(e["title"]) and not re.fullmatch(r"(?i)(more|read more|詳細|details?)", text):
            e["title"] = text
    years: list[str] = []
    for ref in [h for h, _ in p.a] + p.opts:
        u = urljoin(base, ref.split("#")[0])
        up = urlparse(u)
        if up.netloc.endswith("r-ccs.riken.jp") and u.rstrip("/") != base.rstrip("/") and re.search(r"(^|[^0-9])20[12]\d([^0-9]|$)", up.path + "?" + up.query) \
                and not _entry_id(u) and urlparse(base).path.rstrip("/") in up.path:
            years.append(u)
    return list(out.values()), sorted(set(years), reverse=True)


class _Entry(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.title = ""
        self.h1 = ""
        self.paras: list[str] = []
        self.imgs: list[str] = []
        self._in = None
        self._buf: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if tag == "meta" and (d.get("property") or d.get("name")) and d.get("content"):
            self.meta[(d.get("property") or d.get("name")).lower()] = d["content"]
        elif tag in ("script", "style", "nav", "header", "footer"):
            self._skip += 1
        elif tag in ("title", "h1", "p") and not self._skip:
            self._in, self._buf = tag, []
        elif tag == "img" and d.get("src") and not self._skip:
            self.imgs.append(d["src"])

    def handle_data(self, data):
        if self._in:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag in ("script", "style", "nav", "header", "footer") and self._skip:
            self._skip -= 1
        elif tag == self._in:
            t = " ".join("".join(self._buf).split())
            if tag == "title":
                self.title = self.title or t
            elif tag == "h1":
                self.h1 = self.h1 or t
            elif len(t) > 40:
                self.paras.append(t)
            self._in = None


def parse_entry(html: str, base: str) -> dict:
    p = _Entry()
    p.feed(html)
    title = p.h1 or p.meta.get("og:title") or p.title
    summary = p.meta.get("og:description") or p.meta.get("description") or ""
    body = " ".join(p.paras)[:1500]
    img = ""
    for cand in [p.meta.get("og:image", "")] + [i for i in p.imgs if "/assets/uploads/" in i]:
        if not cand:
            continue
        u = urljoin(base, cand)
        if DEFAULT_IMG.search(urlparse(u).path) or urlparse(u).path in ("", "/"):
            continue
        img = u
        break
    return {"title": title.strip(), "summary": summary.strip()[:600], "body": body, "image_url": img}


# ------------------------------------------------------------------------------------------------------ team linking
def _norm(s: str) -> str:
    import unicodedata
    return " " + re.sub(r"[^a-z0-9ぁ-んァ-ヶ一-鿿]+", " ", unicodedata.normalize("NFKC", s or "").lower()).strip() + " "


def _core(team_name: str) -> str:
    return re.sub(r"\b(research|team|unit|laboratory|lab|group|division|center)\b", " ", team_name, flags=re.I)


def link_teams(con, news_id: str | None = None) -> int:
    """(Re)compute team links for one entry or all entries: team name, principal, listed members. No network."""
    import json
    teams = db.rows(con, "SELECT id, name_en, name_ja, pi, members_json FROM teams")
    rows = db.rows(con, "SELECT id, title, summary, body FROM rccs_news" + (" WHERE id=?" if news_id else ""), (news_id,) if news_id else ())
    n = 0
    for r in rows:
        text = _norm(" ".join([r["title"] or "", r["summary"] or "", r["body"] or ""]))
        con.execute("DELETE FROM rccs_news_teams WHERE news_id=?", (r["id"],))
        for t in teams:
            why = ""
            nm = _norm(t["name_en"]).strip()
            core = _norm(_core(t["name_en"] or "")).strip()
            if nm and _norm(nm) in text or (len(core.split()) >= 2 and len(core) >= 10 and _norm(core) in text):
                why = "team name"
            elif t["name_ja"] and _norm(t["name_ja"]) in text and len(t["name_ja"]) >= 4:
                why = "team name"
            if not why:
                for who, label in [(t["pi"], "principal")] + [(m if isinstance(m, str) else (m or {}).get("name", ""), "member") for m in json.loads(t["members_json"] or "[]")]:
                    toks = _norm(who).split()
                    if len(toks) >= 2 and (_norm(" ".join(toks)) in text or _norm(" ".join(reversed(toks))) in text):
                        why = f"{label}: {who}"
                        break
            if why:
                con.execute("INSERT OR REPLACE INTO rccs_news_teams(news_id,team_id,why) VALUES(?,?,?)", (r["id"], t["id"], why[:120]))
                n += 1
    return n


# ----------------------------------------------------------------------------------------------------------- collect
def _upsert(con, e: dict) -> bool:
    ex = con.execute("SELECT title, source FROM rccs_news WHERE id=?", (e["id"],)).fetchone()
    if ex:
        con.execute("UPDATE rccs_news SET title=COALESCE(NULLIF(?,''),title), source=CASE WHEN source='News' THEN ? ELSE source END WHERE id=?",
                    (e["title"], e["source"], e["id"]))
        return False
    con.execute("INSERT INTO rccs_news(id,url,date,title,source,status,found_at) VALUES(?,?,?,?,?,'new',?)", (e["id"], e["url"], e["date"], e["title"], e["source"], db.now()))
    return True


def collect_lists(client: httpx.Client) -> dict:
    from .collectors.companyintel import safe_get
    new = seen = 0
    pages = 0
    import datetime
    cutoff_year = datetime.date.today().year - max(0, config.NEWS_ARCHIVE_YEARS)
    for base, source in LISTS:
        got = safe_get(base, client)
        if not got:
            continue
        ents, years = parse_list(got[1], got[0], source)
        pages += 1
        todo = [(u, source) for u in years if _year_ok(u, cutoff_year)]
        with db.db() as con:
            for e in ents:
                new += _upsert(con, e)
                seen += 1
        for u, src in todo[:max(0, config.NEWS_ARCHIVE_YEARS)]:
            g2 = safe_get(u, client)
            if not g2:
                continue
            e2, _ = parse_list(g2[1], g2[0], src)
            pages += 1
            with db.db() as con:
                for e in e2:
                    new += _upsert(con, e)
                    seen += 1
    return {"list_pages": pages, "entries_seen": seen, "entries_new": new}


def _year_ok(url: str, cutoff_year: int) -> bool:
    m = re.findall(r"20[12]\d", url)
    return bool(m) and (not cutoff_year or int(m[-1]) >= cutoff_year)


def read_entries(client: httpx.Client, limit: int) -> dict:
    from .collectors.companyintel import safe_get
    retry = db.now() - 3 * 86400
    with db.db() as con:
        rows = db.rows(con, "SELECT id, url FROM rccs_news WHERE status='new' OR (status='error' AND COALESCE(fetched_at,0)<?) ORDER BY date DESC LIMIT ?", (retry, limit))
    ok = bad = 0
    for r in rows:
        got = safe_get(r["url"], client)  # RateLimited propagates: the entry stays 'new' and the next slice continues
        if not got:
            with db.db() as con:
                con.execute("UPDATE rccs_news SET status='error', detail='page not readable (robots.txt, status or size)', fetched_at=? WHERE id=?", (db.now(), r["id"]))
            bad += 1
            continue
        d = parse_entry(got[1], got[0])
        with db.db() as con:
            con.execute("UPDATE rccs_news SET title=COALESCE(NULLIF(?,''),title), summary=?, body=?, image_url=?, status='ok', detail='', fetched_at=? WHERE id=?",
                        (d["title"], d["summary"], d["body"], d["image_url"], db.now(), r["id"]))
            link_teams(con, r["id"])
        if d["image_url"]:
            media.register("news", r["id"], "hero", d["image_url"], page_url=r["url"], label=d["title"][:120])
        ok += 1
    return {"entries_read": ok, "entries_failed": bad}


def run_cycle(client: httpx.Client | None = None) -> dict:
    if not config.NEWS_FETCH:
        return {"detail": "news collection is switched off (Settings)"}
    c = client or netpolicy.Client(timeout=30, headers={"User-Agent": websearch.UA}, follow_redirects=False)
    out: dict = {}
    from . import activity
    try:
        activity.report("Reading the R-CCS news and Fugaku highlight lists", pct=2, pct_to=30, expected_s=30)
        out.update(collect_lists(c))
        activity.report("Reading new entry pages", pct=30, pct_to=80, expected_s=max(10, 5 * config.NEWS_PER_CYCLE))
        out.update(read_entries(c, config.NEWS_PER_CYCLE))
        activity.report("Downloading entry pictures", pct=80, pct_to=95, expected_s=15)
        out.update(media.fetch_pending(c, config.MEDIA_FETCH_PER_CYCLE) if config.MEDIA_FETCH else {})
    finally:
        if client is None:
            c.close()
    with db.db() as con:
        out["links"] = link_teams(con)
    return out


# --------------------------------------------------------------------------------------------------------------- read
def items(team: str = "", q: str = "", source: str = "", limit: int = 60) -> list[dict]:
    w, a = ["1=1"], []
    if team:
        w.append("n.id IN (SELECT news_id FROM rccs_news_teams WHERE team_id=?)")
        a.append(team)
    if source:
        w.append("n.source=?")
        a.append(source)
    if q.strip():
        w.append("(n.title LIKE ? OR n.summary LIKE ? OR n.body LIKE ?)")
        a += [f"%{q.strip()}%"] * 3
    with db.db() as con:
        rows = db.rows(con, f"SELECT n.id,n.url,n.date,n.title,n.summary,n.source,n.status,(SELECT 1 FROM media m WHERE m.owner_kind='news' AND m.owner_id=n.id AND m.data IS NOT NULL) AS has_img "
                            f"FROM rccs_news n WHERE {' AND '.join(w)} ORDER BY n.date DESC, n.id DESC LIMIT ?", tuple(a) + (min(limit, 300),))
        for r in rows:
            r["teams"] = db.rows(con, "SELECT t.team_id AS id, x.name_en AS name, t.why FROM rccs_news_teams t LEFT JOIN teams x ON x.id=t.team_id WHERE t.news_id=?", (r["id"],))
            r["has_img"] = bool(r["has_img"])
    return rows


def status() -> dict:
    with db.db() as con:
        c = {r["status"]: r["n"] for r in con.execute("SELECT status, COUNT(*) n FROM rccs_news GROUP BY status")}
        last = con.execute("SELECT MAX(fetched_at) FROM rccs_news").fetchone()[0]
        newest = con.execute("SELECT MAX(date) FROM rccs_news").fetchone()[0]
        linked = con.execute("SELECT COUNT(DISTINCT news_id) FROM rccs_news_teams").fetchone()[0]
    return {"entries": sum(c.values()), "by_status": c, "linked_to_teams": linked, "newest": newest, "last_read": last}
