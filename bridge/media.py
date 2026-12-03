"""Pictures for the UI: the R-CCS home-page banners and logo, a portrait of each team's principal, and a logo for each company.

Nothing is hot-linked. The worker finds image addresses in pages it reads anyway (team pages, company home pages, the R-CCS home page), downloads
each image once through `netpolicy.Client` (per-host spacing, daily caps, 429/503 back-off; robots.txt honoured, public hosts only, size capped,
content sniffed so only real images are kept) and stores it in the `media` table. The UI shows them from `/api/media/...`; where there is no picture it
falls back to the coloured initial. Team pages carry only the principal's portrait and one research figure (members are listed as text), so that is what
is shown. Pictures belong to RIKEN and the companies: they are used inside this tool for orientation, not republished.

Roles: team -> portrait, figure; company -> logo; site -> logo, hero1..heroN; news -> hero (the entry's own picture, found by newsroom.py).
"""
import json
import re
import time
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import httpx
import yaml

from . import config, db, netpolicy
from .collectors import websearch

MAX_BYTES = 700_000
KINDS = ("team", "company", "site", "news")
RECHECK = {"ok": 60, "none": 30, "nosite": 7, "error": 3}  # days before a company/team is looked at again, by the outcome of the last look


# ------------------------------------------------------------------------------------------------------------------- html
class _P(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.imgs, self.icons, self.metas = [], [], {}

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag == "img":
            src = a.get("src") or a.get("data-src") or a.get("data-lazy-src") or ""
            if src and not src.startswith("data:"):
                self.imgs.append({"src": src, "alt": a.get("alt", ""), "cls": f'{a.get("class", "")} {a.get("id", "")}'})
        elif tag == "link" and "icon" in a.get("rel", "").lower() and a.get("href"):
            self.icons.append({"href": a["href"], "rel": a["rel"].lower(), "sizes": a.get("sizes", "")})
        elif tag == "meta":
            key = (a.get("property") or a.get("name") or "").lower()
            if key in ("og:image", "twitter:image") and a.get("content"):
                self.metas.setdefault(key, a["content"])


def _parse(html: str) -> _P:
    p = _P()
    try:
        p.feed(html[:1_500_000])
    except Exception:
        pass
    return p


def _abs(base: str, u: str) -> str | None:
    if not (u or "").strip():
        return None
    try:
        full = urljoin(base, u.strip())
    except Exception:
        return None
    u = urlparse(full)
    return full if u.scheme in ("http", "https") and u.path not in ("", "/") else None  # a bare site root is a page, never a picture


JUNK = re.compile(r"(/common/|icon[_-]|sprite|arrow|spacer|blank|pixel|tracking|/ads?/|facebook|twitter|instagram|youtube|line_|share|banner_)", re.I)


def team_images(html: str, base: str) -> dict[str, str]:
    """From a team page: the principal's portrait (`profile_*` image, else the `thumb_*` og:image) and the first captioned research figure."""
    p = _parse(html)
    out: dict[str, str] = {}
    for i in p.imgs:
        u = _abs(base, i["src"])
        if not u or JUNK.search(u) or u.lower().endswith(".svg"):
            continue
        name = urlparse(u).path.rsplit("/", 1)[-1].lower()
        if "portrait" not in out and re.search(r"(profile|portrait|leader|director)[_-]", name):
            out["portrait"] = u
        elif "figure" not in out and "uploads" in u and len(i["alt"].strip()) > 3:
            out["figure"] = u
    if "portrait" not in out:
        og = _abs(base, p.metas.get("og:image", "") or "")
        if og and re.search(r"thumb[_-]|profile[_-]", og.rsplit("/", 1)[-1].lower()):
            out["portrait"] = og
    return out


def company_logos(html: str, base: str) -> list[str]:
    """Candidate logo addresses of a company home page, best first: an image called logo, apple-touch-icon, large icon, og:image, favicon."""
    p = _parse(html)
    scored: list[tuple[int, str]] = []
    for n, i in enumerate(p.imgs[:40]):
        u = _abs(base, i["src"])
        blob = f'{i["src"]} {i["alt"]} {i["cls"]}'.lower()
        if u and "logo" in blob and not re.search(r"(sns|icon_|facebook|twitter|instagram|youtube|banner|bnr|partner|footer|group)", blob):
            scored.append((100 - n + (20 if n < 10 else 0), u))
    for ic in p.icons:
        u = _abs(base, ic["href"])
        if not u:
            continue
        size = max([int(x) for x in re.findall(r"\d+", ic["sizes"])] or [0])
        if "apple-touch" in ic["rel"]:
            scored.append((80, u))
        elif size >= 96:
            scored.append((70, u))
        elif u.lower().endswith(".svg"):
            scored.append((60, u))
        else:
            scored.append((30, u))
    og = _abs(base, p.metas.get("og:image", "") or p.metas.get("twitter:image", "") or "")
    if og:
        scored.append((40, og))
    u = urlparse(base)
    scored.append((10, f"{u.scheme}://{u.netloc}/favicon.ico"))
    seen, out = set(), []
    for _, url in sorted(scored, key=lambda x: -x[0]):
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out[:4]


def sniff(b: bytes) -> str | None:
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if b[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if b[:4] == b"GIF8":
        return "image/gif"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "image/webp"
    if b[:4] == b"\x00\x00\x01\x00":
        return "image/x-icon"
    head = b.lstrip()[:600].lower()
    if (head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in b[:2000].lower())) and b"<script" not in b.lower() and b"onload" not in b.lower():
        return "image/svg+xml"
    return None


# --------------------------------------------------------------------------------------------------------------- registry
def register(kind: str, oid: str, role: str, url: str, page_url: str = "", label: str = "", alts: list[str] | None = None) -> bool:
    """Remember where a picture is. A new address replaces the old picture (which is dropped until the new one is downloaded)."""
    assert kind in KINDS
    alts_j = json.dumps([a for a in (alts or []) if a != url][:3])
    with db.db() as con:
        r = con.execute("SELECT src_url FROM media WHERE owner_kind=? AND owner_id=? AND role=?", (kind, oid, role)).fetchone()
        if r and r["src_url"] == url:
            con.execute("UPDATE media SET label=COALESCE(NULLIF(?,''),label), alts_json=COALESCE(?,alts_json) WHERE owner_kind=? AND owner_id=? AND role=?",
                        (label, alts_j if alts is not None else None, kind, oid, role))
            return False
        con.execute("""INSERT OR REPLACE INTO media(owner_kind,owner_id,role,src_url,page_url,label,alts_json,status,found_at)
                       VALUES(?,?,?,?,?,?,?, 'new', ?)""", (kind, oid, role, url, page_url, label, alts_j, db.now()))
        return True


def register_team_html(team_id: str, page_url: str, html: str) -> dict[str, str]:
    found = team_images(html, page_url)
    for role, u in found.items():
        register("team", team_id, role, u, page_url)
    mark_check("team", team_id, "ok" if found else "none", ", ".join(found) or "no portrait on the page")
    return found


def register_company_html(cid: str, page_url: str, html: str) -> list[str]:
    cands = company_logos(html, page_url)
    if cands:
        register("company", cid, "logo", cands[0], page_url, alts=cands[1:])
    mark_check("company", cid, "ok" if cands else "none", cands[0] if cands else "")
    return cands


def mark_check(kind: str, oid: str, status: str, detail: str = "") -> None:
    with db.db() as con:
        con.execute("INSERT OR REPLACE INTO media_checks(owner_kind,owner_id,checked_at,status,detail) VALUES(?,?,?,?,?)", (kind, oid, db.now(), status, detail[:300]))


def seed_site() -> int:
    """Register the R-CCS home-page pictures listed in data/media_seed.yaml (no network)."""
    p = config.DATA_DIR / "media_seed.yaml"
    if not p.exists():
        return 0
    n = 0
    for s in (yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}).get("site", []):
        with db.db() as con:
            have = con.execute("SELECT 1 FROM media WHERE owner_kind='site' AND owner_id='rccs' AND role=?", (s["role"],)).fetchone()
        if not have:
            n += register("site", "rccs", s["role"], s["url"], label=s.get("label", ""))
    return n


def refresh_site(client: httpx.Client) -> dict:
    """Read the live R-CCS home page and register its slider pictures as hero1..N (so the banner follows the site). Falls back to the seed list."""
    from .collectors.companyintel import safe_get
    seed = yaml.safe_load((config.DATA_DIR / "media_seed.yaml").read_text(encoding="utf-8-sig")) if (config.DATA_DIR / "media_seed.yaml").exists() else {}
    home = seed.get("home", "https://www.r-ccs.riken.jp/en/")
    got = safe_get(home, client)
    if not got:
        mark_check("site", "rccs", "error", "home page not readable (robots.txt / network)")
        return {"heroes": 0, "detail": "home page not readable"}
    final, html = got
    heroes = []
    for i in _parse(html).imgs:
        u = _abs(final, i["src"])
        if u and "pict_mv_slider" in u and u not in [h[0] for h in heroes] and not re.search(r"[-_]sp[-_.]", u):
            heroes.append((u, i["alt"].strip()))
    for n, (u, alt) in enumerate(heroes[:8], 1):
        register("site", "rccs", f"hero{n}", u, final, label=alt)
    if heroes:
        with db.db() as con:
            con.execute("DELETE FROM media WHERE owner_kind='site' AND owner_id='rccs' AND role LIKE 'hero%' AND CAST(substr(role,5) AS INTEGER)>?", (min(len(heroes), 8),))
    mark_check("site", "rccs", "ok" if heroes else "none", f"{len(heroes)} slider pictures")
    return {"heroes": len(heroes)}


GALLERY = "https://www.r-ccs.riken.jp/en/outreach/photos/"
GALLERY_MAX = 16


def gallery_images(html: str, base: str) -> list[tuple[str, str]]:
    """(url, alt) of the photographs on the R-CCS photo-gallery page: uploads only, no logos, icons or navigation graphics."""
    out: list[tuple[str, str]] = []
    for i in _parse(html).imgs:
        u = _abs(base, i["src"])
        path = urlparse(u).path if u else ""
        if not u or not ("/assets/uploads/" in path or "/outreach/thumb_" in path) or re.search(r"(?i)logo|icon|banner|ogp|/common/|[-_]sp[-_.]", path):
            continue
        if u not in [x[0] for x in out]:
            out.append((u, i["alt"].strip()))
    out.sort(key=lambda x: "thumb_" not in x[0])  # the gallery's own thumbnails are small; full-size photographs may exceed the size cap, so they come after
    return out[:GALLERY_MAX]


def refresh_gallery(client: httpx.Client) -> dict:
    """Weekly: register the photographs of the R-CCS photo gallery as site/rccs photo1..N. RIKEN asks for permission before photos are used or
    reproduced, so they are shown inside the tool only, always beside a link to the gallery."""
    from .collectors.companyintel import safe_get
    with db.db() as con:
        last = con.execute("SELECT checked_at, status FROM media_checks WHERE owner_kind='site' AND owner_id='gallery'").fetchone()
    if last and db.now() - last["checked_at"] < (7 if last["status"] == "ok" else 1) * 86400:
        return {}
    got = safe_get(GALLERY, client)
    if not got:
        mark_check("site", "gallery", "error", "gallery page not readable (robots.txt / network)")
        return {"photos": 0}
    imgs = gallery_images(got[1], got[0])
    for n, (u, alt) in enumerate(imgs, 1):
        register("site", "rccs", f"photo{n}", u, got[0], label=alt)
    mark_check("site", "gallery", "ok" if imgs else "none", f"{len(imgs)} photographs")
    return {"photos": len(imgs)}


# ------------------------------------------------------------------------------------------------------------------ fetch
def download(url: str, client: httpx.Client, hops: int = 3) -> tuple[tuple[bytes, str] | None, str]:
    """((bytes, content_type) | None, reason). Public hosts only, robots.txt honoured, every redirect re-checked, size capped, content sniffed."""
    from .collectors.companyintel import UA, public_http_url, robots_ok
    cur = url
    for _ in range(hops + 1):
        if not public_http_url(cur):
            return None, "not a public http(s) address"
        if not robots_ok(cur, client):
            return None, "disallowed by robots.txt (or robots.txt unreachable)"
        with client.stream("GET", cur, headers={"User-Agent": UA, "Accept": "image/*,*/*;q=0.5"}, timeout=20) as r:
            if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                cur = urljoin(cur, r.headers["location"])
                continue
            if r.status_code != 200:
                return None, f"HTTP {r.status_code}"
            buf = b""
            for chunk in r.iter_bytes():
                buf += chunk
                if len(buf) > MAX_BYTES:
                    return None, "larger than 700 kB"
        ct = sniff(buf)
        if not ct or len(buf) < 120:
            return None, "not an image"
        return (buf, ct), ""
    return None, "too many redirects"


def _pending(limit: int) -> list[dict]:
    retry = db.now() - RECHECK["error"] * 86400
    with db.db() as con:
        return db.rows(con, """SELECT owner_kind, owner_id, role, src_url, alts_json FROM media
                               WHERE data IS NULL AND (status='new' OR (status='error' AND COALESCE(fetched_at,0)<?))
                               ORDER BY CASE owner_kind WHEN 'site' THEN 0 WHEN 'team' THEN 1 ELSE 2 END, found_at LIMIT ?""", (retry, limit))


def fetch_pending(client: httpx.Client, limit: int) -> dict:
    ok = bad = 0
    for r in _pending(limit):
        urls = [r["src_url"]] + json.loads(r["alts_json"] or "[]")
        reason, got = "", None
        for u in urls:
            got, reason = download(u, client)  # RateLimited propagates: the picture stays 'new' and is retried by the next cycle
            if got:
                break
        with db.db() as con:
            if got:
                con.execute("UPDATE media SET data=?, content_type=?, bytes=?, status='ok', detail='', fetched_at=? WHERE owner_kind=? AND owner_id=? AND role=?",
                            (got[0], got[1], len(got[0]), db.now(), r["owner_kind"], r["owner_id"], r["role"]))
            else:
                con.execute("UPDATE media SET status='error', detail=?, fetched_at=? WHERE owner_kind=? AND owner_id=? AND role=?",
                            (reason[:200], db.now(), r["owner_kind"], r["owner_id"], r["role"]))
        ok += bool(got)
        bad += not got
    return {"downloaded": ok, "failed": bad}


def _due_clause(kind: str) -> str:
    return (f"NOT EXISTS(SELECT 1 FROM media_checks m WHERE m.owner_kind='{kind}' AND m.owner_id=x.id AND m.checked_at > "
            "? - CASE m.status WHEN 'ok' THEN 60 WHEN 'none' THEN 30 WHEN 'nosite' THEN 7 ELSE 3 END * 86400)")


def discover_teams(client: httpx.Client, limit: int) -> dict:
    from . import teamintel
    from .collectors.companyintel import safe_get
    with db.db() as con:
        rows = db.rows(con, f"SELECT x.id, x.url FROM teams x WHERE {_due_clause('team')} ORDER BY x.id", (db.now(),))
        srcs = {r["id"]: [s["ref"] for s in teamintel.team_sources(con, r["id"], "page")] for r in rows[:limit]}
    done = 0
    for r in rows[:limit]:
        url = (srcs.get(r["id"]) or [r["url"]])[0] if (srcs.get(r["id"]) or r["url"]) else ""
        if not url:
            mark_check("team", r["id"], "nosite", "no page registered")
            continue
        got = safe_get(url, client)
        if not got:
            mark_check("team", r["id"], "error", "page not readable")
            continue
        register_team_html(r["id"], got[0], got[1])
        done += 1
    return {"teams_checked": done}


def discover_companies(client: httpx.Client, limit: int) -> dict:
    from .collectors.companyintel import official_url, safe_get
    with db.db() as con:
        rows = db.rows(con, f"""SELECT x.id, x.tracked, (SELECT COUNT(*) FROM needs n WHERE n.company_id=x.id AND n.synthetic=0) AS sig FROM companies x
                                WHERE (x.tracked=1 OR EXISTS(SELECT 1 FROM needs n WHERE n.company_id=x.id AND n.synthetic=0)) AND {_due_clause('company')}
                                ORDER BY x.tracked DESC, sig DESC, x.id LIMIT ?""", (db.now(), limit * 4))
    done = 0
    for r in rows:
        if done >= limit:
            break
        site = official_url(r["id"])
        if not site:
            mark_check("company", r["id"], "nosite", "official site not known yet")
            continue
        got = safe_get(site, client)
        if not got:
            mark_check("company", r["id"], "error", "home page not readable")
            done += 1
            continue
        register_company_html(r["id"], got[0], got[1])
        done += 1
    return {"companies_checked": done}


def run_cycle(client: httpx.Client | None = None) -> dict:
    """One scheduler slice: seed, refresh the R-CCS banners weekly, look for team portraits and company logos, download what is pending."""
    with db.db() as con:  # v0.5.3 first run accepted a bare site root as a logo address once: forget such rows so they are looked up again
        bad = [r for r in con.execute("SELECT owner_kind, owner_id FROM media WHERE owner_kind!='site'") if urlparse(con.execute(
            "SELECT src_url FROM media WHERE owner_kind=? AND owner_id=?", (r["owner_kind"], r["owner_id"])).fetchone()[0] or "").path in ("", "/")]
        for r in bad:
            con.execute("DELETE FROM media WHERE owner_kind=? AND owner_id=?", (r["owner_kind"], r["owner_id"]))
            con.execute("DELETE FROM media_checks WHERE owner_kind=? AND owner_id=?", (r["owner_kind"], r["owner_id"]))
    out: dict = {"seeded": seed_site()}
    if not config.MEDIA_FETCH:
        return {**out, "detail": "pictures are switched off (Settings)"}
    c = client or netpolicy.Client(timeout=30, headers={"User-Agent": websearch.UA}, follow_redirects=False)
    try:
        with db.db() as con:
            last = con.execute("SELECT checked_at, status FROM media_checks WHERE owner_kind='site' AND owner_id='rccs'").fetchone()
        if not last or db.now() - last["checked_at"] > (7 if last["status"] == "ok" else 1) * 86400:
            out.update(refresh_site(c))
        from . import activity
        activity.report("Refreshing the R-CCS photo gallery", pct=10, pct_to=30, expected_s=20)
        out.update(refresh_gallery(c))
        activity.report("Looking for team portraits", pct=30, pct_to=55, expected_s=30)
        out.update(discover_teams(c, config.MEDIA_TEAMS_PER_CYCLE))
        activity.report("Looking for company logos", pct=55, pct_to=80, expected_s=30)
        out.update(discover_companies(c, config.MEDIA_COMPANIES_PER_CYCLE))
        activity.report("Downloading pictures", pct=80, pct_to=97, expected_s=30)
        out.update(fetch_pending(c, config.MEDIA_FETCH_PER_CYCLE))
    finally:
        if client is None:
            c.close()
    return out


# ------------------------------------------------------------------------------------------------------------------- read
def index() -> dict:
    """{kind: {id: {role: fetched_at}}} of the pictures that are available, plus labels of the site pictures."""
    out: dict = {k: {} for k in KINDS}
    with db.db() as con:
        for r in con.execute("SELECT owner_kind, owner_id, role, fetched_at, label FROM media WHERE data IS NOT NULL"):
            out[r["owner_kind"]].setdefault(r["owner_id"], {})[r["role"]] = {"v": int(r["fetched_at"] or 0), **({"label": r["label"]} if r["label"] else {})}
    return out


def get(kind: str, oid: str, role: str) -> tuple[bytes, str, float] | None:
    with db.db() as con:
        r = con.execute("SELECT data, content_type, fetched_at FROM media WHERE owner_kind=? AND owner_id=? AND role=? AND data IS NOT NULL", (kind, oid, role)).fetchone()
    return (bytes(r["data"]), r["content_type"], r["fetched_at"]) if r else None


def status() -> dict:
    with db.db() as con:
        n = {r["owner_kind"]: r["n"] for r in con.execute("SELECT owner_kind, COUNT(*) n FROM media WHERE data IS NOT NULL GROUP BY owner_kind")}
        pend = con.execute("SELECT COUNT(*) FROM media WHERE data IS NULL AND status='new'").fetchone()[0]
        err = [dict(r) for r in con.execute("SELECT owner_kind, owner_id, role, detail FROM media WHERE status='error' ORDER BY fetched_at DESC LIMIT 8")]
    return {"have": n, "pending": pend, "errors": err}
