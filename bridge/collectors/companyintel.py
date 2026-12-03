"""Company enrichment: links, profile, financials and news for the company card.

Sources (each independent; a failing source never stops the others; every result records where it came from):
  gbizinfo  METI gBizINFO API (needs a free token): official URL, employees, capital, founding, business summary, patents, subsidies.
  wikidata  Wikidata SPARQL by TSE ticker: official website, founding year, employees, HQ, Wikipedia pages (CC0 data).
  wikipedia Wikipedia REST summary (ja, en fallback) as the descriptive paragraph (CC BY-SA 4.0: shown with attribution and link);
            if Wikidata has no entry, a keyless Wikipedia search by securities code finds the article and a probable official site.
  site      Official site home page: IR / sustainability / R&D / newsroom / careers / about links and the meta description.
            robots.txt honoured, public hosts only (SSRF guard), redirects re-checked, response size capped.
  search    Optional (SEARCH_PROVIDER): targeted queries for IR, R&D and (if still unknown) the official site. Budgeted like the need search.
  news      Google News RSS headlines, Bing News RSS as fallback (title, outlet, date and link only; never article text).
  EDINET    Financial statements (revenue, profit, assets, employees, R&D expense, 5 fiscal years per filing) are stored by
            collectors.edinet.ingest from the same XBRL-CSV it already downloads; use the backfill to fill past years.
Only http(s) links are ever stored or fetched. Live endpoints were NOT reachable from the build sandbox: parsing is fixture-tested.
"""
import ipaddress
import json
import re
import socket
import time
import urllib.robotparser
import xml.etree.ElementTree as ET
from datetime import date
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse

import httpx

from .. import netpolicy

from .. import config, db
from . import websearch

UA = websearch.UA
SOURCES = ("gbizinfo", "wikidata", "wikipedia", "site", "search", "news")
MARKET_HOSTS_SKIP = ("wikipedia.org", "wikimedia.org", "wikidata.org", "jpx.co.jp", "edinet-fsa.go.jp", "kabutan.jp", "yahoo.co.jp", "yahoo.com",
                     "google.com", "bloomberg.com", "reuters.com", "nikkei.com", "minkabu.jp", "irbank.net", "buffett-code.com", "facebook.com", "x.com",
                     "twitter.com", "linkedin.com", "youtube.com", "instagram.com")
LINK_KINDS = {"official": "Official site", "ir": "Investor relations", "sustainability": "Sustainability / CSR", "research": "R&D / technology",
              "newsroom": "News & press", "careers": "Careers", "about": "Company info", "wikipedia": "Wikipedia", "wikidata": "Wikidata",
              "market": "Market data", "registry": "Public registry", "social": "Social", "search": "Found by search", "other": "Other"}
_resolve = socket.getaddrinfo  # replaced in tests


# ---------------------------------------------------------------------------------------------- safe fetching
def public_http_url(url: str) -> bool:
    """True only for http(s) URLs whose host resolves exclusively to public addresses (no loopback/private/link-local)."""
    try:
        u = urlparse(url)
        if u.scheme not in ("http", "https") or not u.hostname:
            return False
        infos = _resolve(u.hostname, u.port or (443 if u.scheme == "https" else 80))
        return bool(infos) and all(ipaddress.ip_address(i[4][0].split("%")[0]).is_global for i in infos)
    except Exception:
        return False


def _decode(body: bytes, content_type: str) -> str:
    m = re.search(r"charset=([\w-]+)", content_type or "", re.I) or re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", body[:4096], re.I)
    names = [(m.group(1).decode() if isinstance(m.group(1), bytes) else m.group(1))] if m else []
    for enc in names + ["utf-8", "cp932", "euc_jp"]:
        try:
            return body.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return body.decode("utf-8", "replace")


def robots_ok(url: str, client: httpx.Client) -> bool:
    """robots.txt check, cached per client (one fetch per host per enrichment). Unreachable robots.txt = not allowed."""
    u = urlparse(url)
    cache = client.__dict__.setdefault("_rccs_robots", {})
    rp = cache.get(u.netloc)
    if rp is None:
        rp, target = urllib.robotparser.RobotFileParser(), f"{u.scheme}://{u.netloc}/robots.txt"
        try:
            for _ in range(3):
                if not public_http_url(target):
                    return False
                r = client.get(target, timeout=10, headers={"User-Agent": UA})
                if r.status_code in (301, 302, 307, 308) and r.headers.get("location"):
                    target = urljoin(target, r.headers["location"])
                    continue
                break
            rp.parse(r.text.splitlines() if r.status_code == 200 else [])
        except Exception:
            return False
        cache[u.netloc] = rp
    return rp.can_fetch(UA, url)


def safe_get(url: str, client: httpx.Client, max_bytes: int = 1_500_000, hops: int = 4, robots: bool = True) -> tuple[str, str] | None:
    """(final_url, text) for an HTML page, or None. Every hop is validated; robots.txt is honoured; the body is size-capped."""
    cur = url
    for _ in range(hops + 1):
        if not public_http_url(cur) or (robots and not robots_ok(cur, client)):
            return None
        with client.stream("GET", cur, headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml"}, timeout=15) as r:
            if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                cur = urljoin(cur, r.headers["location"])
                continue
            ct = r.headers.get("content-type", "")
            if r.status_code != 200 or ("html" not in ct and "xml" not in ct):
                return None
            buf = b""
            for chunk in r.iter_bytes():
                buf += chunk
                if len(buf) >= max_bytes:
                    break
            return cur, _decode(buf[:max_bytes], ct)
    return None


def _get_json(client: httpx.Client, url: str, **kw):
    r = client.get(url, timeout=25, **kw)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code} from {urlparse(url).netloc}")
    return r.json()


# ---------------------------------------------------------------------------------------------- helpers
def short_name(name: str) -> str:
    return re.sub(r"[\s　]|株式会社|\(株\)|（株）|㈱", "", name or "")


def registrable(host: str) -> str:
    parts = (host or "").lower().removeprefix("www.").split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "or", "ne", "ac", "go", "ad", "ed", "gr") and parts[-1] == "jp":
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def same_site(a: str, b: str) -> bool:
    return bool(a and b) and registrable(urlparse(a).hostname or "") == registrable(urlparse(b).hostname or "")


def clean_url(u: str) -> str | None:
    u = (u or "").strip()
    p = urlparse(u)
    return u if p.scheme in ("http", "https") and p.hostname and len(u) < 600 else None


def _year(s) -> str:
    m = re.match(r"(\d{4})", str(s or ""))
    return m.group(1) if m else ""


def _first_sentences(text: str, limit: int = 700) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    if len(text) <= limit:
        return text
    cut = max(text.rfind("。", 0, limit), text.rfind(". ", 0, limit))
    return text[:cut + 1] if cut > 200 else text[:limit].rstrip() + "…"


# ---------------------------------------------------------------------------------------------- storage
def save_links(cid: str, source: str, links: list[dict], replace: bool = False) -> int:
    """links: {kind,url,label,verified}. New URLs are added; existing auto links are refreshed; manual and hidden ones are left alone.
    replace=True also drops this source's earlier links that it no longer reports (a successful run is the new truth)."""
    n = 0
    with db.db() as con:
        if replace:
            keep = [u for u in (clean_url(l.get("url")) for l in links) if u]
            con.execute(f"DELETE FROM company_links WHERE company_id=? AND source=? AND hidden=0 AND url NOT IN ({','.join('?' * len(keep)) or 'NULL'})", (cid, source, *keep))
        for l in links:
            url = clean_url(l.get("url"))
            if not url:
                continue
            cur = con.execute("INSERT OR IGNORE INTO company_links(company_id,kind,url,label,source,verified,added_at) VALUES(?,?,?,?,?,?,?)",
                              (cid, l.get("kind") or "other", url, (l.get("label") or "")[:120], source, int(bool(l.get("verified"))), db.now()))
            if cur.rowcount:
                n += 1
            else:
                con.execute("UPDATE company_links SET label=COALESCE(NULLIF(?,''),label), verified=MAX(verified,?) WHERE company_id=? AND url=? AND source<>'manual'",
                            ((l.get("label") or "")[:120], int(bool(l.get("verified"))), cid, url))
    return n


def save_facts(cid: str, source: str, facts: list[dict], wipe: bool = True) -> int:
    with db.db() as con:
        if wipe:
            con.execute("DELETE FROM company_facts WHERE company_id=? AND source=?", (cid, source))
        for f in facts:
            con.execute("INSERT OR REPLACE INTO company_facts(company_id,key,period,value_num,value_text,unit,source,url,fetched_at) VALUES(?,?,?,?,?,?,?,?,?)",
                        (cid, f["key"], f.get("period") or "", f.get("num"), (f.get("text") or "")[:2000], f.get("unit"), source, f.get("url"), db.now()))
    return len(facts)


def set_website_if_empty(cid: str, url: str) -> None:
    with db.db() as con:
        con.execute("UPDATE companies SET website=? WHERE id=? AND (website IS NULL OR website='')", (url, cid))


def official_url(cid: str) -> str | None:
    with db.db() as con:
        r = con.execute("SELECT url FROM company_links WHERE company_id=? AND kind='official' AND hidden=0 ORDER BY verified DESC, id LIMIT 1", (cid,)).fetchone()
        if r:
            return r[0]
        w = con.execute("SELECT website FROM companies WHERE id=?", (cid,)).fetchone()
    return clean_url(w[0]) if w and w[0] else None


def _has_link(cid: str, kind: str, verified_only: bool = False) -> bool:
    with db.db() as con:
        return bool(con.execute("SELECT 1 FROM company_links WHERE company_id=? AND kind=? AND hidden=0" + (" AND verified=1" if verified_only else ""), (cid, kind)).fetchone())


def reference_links(c: dict) -> list[dict]:
    """Deterministic pages that exist for any listed company: no request is made, URL patterns only (not checked)."""
    out = []
    code = (c.get("sec_code") or "")[:4]
    if code:
        out += [{"kind": "market", "label": "JPX quote", "url": f"https://quote.jpx.co.jp/jpx/template/quote.cgi?F=tmp/stock_detail&MKTN=T&QCODE={code}"},
                {"kind": "market", "label": "Yahoo! Finance Japan", "url": f"https://finance.yahoo.co.jp/quote/{code}.T"},
                {"kind": "market", "label": "Kabutan", "url": f"https://kabutan.jp/stock/?code={code}"},
                {"kind": "market", "label": "Google Finance", "url": f"https://www.google.com/finance/quote/{code}:TYO"}]
    if c.get("corp_number"):
        n = c["corp_number"]
        out += [{"kind": "registry", "label": "gBizINFO page", "url": f"https://info.gbiz.go.jp/hojin/ichiran?hojinBango={n}"},
                {"kind": "registry", "label": "National Tax Agency corporate number", "url": f"https://www.houjin-bangou.nta.go.jp/henkorireki-johoto.html?selHouzinNo={n}"}]
    return out


# ---------------------------------------------------------------------------------------------- source: gBizINFO
def src_gbizinfo(c: dict, cl: httpx.Client, **_) -> dict:
    if not config.GBIZINFO_TOKEN:
        return {"status": "skipped", "detail": "no gBizINFO token (Settings > Company sources)"}
    if not c.get("corp_number"):
        return {"status": "skipped", "detail": "company has no corporate number in the registry"}
    base = f"https://info.gbiz.go.jp/hojin/v1/hojin/{c['corp_number']}"
    hd = {"X-hojinInfo-api-token": config.GBIZINFO_TOKEN, "Accept": "application/json"}

    def call(suffix: str = "") -> dict:
        r = cl.get(base + suffix, headers=hd, timeout=25)
        if r.status_code in (401, 403):
            raise RuntimeError(f"gBizINFO rejected the token (HTTP {r.status_code})")
        if r.status_code == 404:
            return {}
        if r.status_code != 200:
            raise RuntimeError(f"gBizINFO HTTP {r.status_code}")
        infos = r.json().get("hojin-infos") or []
        return infos[0] if infos else {}

    page = f"https://info.gbiz.go.jp/hojin/ichiran?hojinBango={c['corp_number']}"
    info = call()
    if not info:
        return {"status": "none", "detail": "not found in gBizINFO"}
    facts, links = [], []
    if info.get("business_summary"):
        facts.append({"key": "description", "text": _first_sentences(info["business_summary"], 600), "url": page})
    for key, field, unit in (("employees", "employee_number", "persons"), ("capital", "capital_stock", "JPY")):
        try:
            if info.get(field) not in (None, ""):
                facts.append({"key": key, "num": float(str(info[field]).replace(",", "")), "unit": unit, "url": page})
        except ValueError:
            pass
    for key, field in (("founded", "date_of_establishment"), ("representative", "representative_name"), ("hq", "location")):
        if info.get(field):
            facts.append({"key": key, "text": str(info[field])[:200], "url": page})
    url = clean_url(info.get("company_url"))
    if url:
        links.append({"kind": "official", "url": url, "label": "Official site (gBizINFO)", "verified": True})
    try:
        pats = (call("/patent").get("patent") or [])
        if pats:
            facts.append({"key": "patents_count", "num": len(pats), "unit": "patents", "url": page})
            for p in sorted(pats, key=lambda x: str(x.get("application_date") or ""), reverse=True)[:6]:
                if p.get("title"):
                    facts.append({"key": "patent", "period": _year(p.get("application_date")), "text": str(p["title"])[:200], "url": page})
        subs = (call("/subsidy").get("subsidy") or [])
        for s in sorted(subs, key=lambda x: str(x.get("date_of_approval") or ""), reverse=True)[:8]:
            title = str(s.get("title") or "").strip()
            if title:
                dept = s.get("government_departments") or s.get("subsidy_resource") or ""
                num = None
                try:
                    num = float(str(s.get("amount")).replace(",", "")) if s.get("amount") not in (None, "") else None
                except ValueError:
                    pass
                facts.append({"key": "subsidy", "period": _year(s.get("date_of_approval")), "num": num, "unit": "JPY", "text": f"{title}" + (f" ({dept})" if dept else ""), "url": page})
    except Exception as e:  # patents/subsidies are extras
        return {"status": "ok", "facts": facts, "links": links, "detail": f"basic data ok; patents/subsidies failed: {e}"[:200]}
    return {"status": "ok", "facts": facts, "links": links, "detail": f"{len(facts)} facts"}


# ---------------------------------------------------------------------------------------------- source: Wikidata
SPARQL = """SELECT ?item ?website ?inception ?employees ?hqLabel ?ja ?en WHERE {{
  ?item p:P414 ?st. ?st ps:P414 wd:Q217475; pq:P249 "{code}".
  OPTIONAL {{ ?item wdt:P856 ?website. }} OPTIONAL {{ ?item wdt:P571 ?inception. }} OPTIONAL {{ ?item wdt:P1128 ?employees. }}
  OPTIONAL {{ ?item wdt:P159 ?hq. }}
  OPTIONAL {{ ?ja schema:about ?item; schema:isPartOf <https://ja.wikipedia.org/>. }}
  OPTIONAL {{ ?en schema:about ?item; schema:isPartOf <https://en.wikipedia.org/>. }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "ja,en". }}
}} LIMIT 20"""


def parse_wikidata(js: dict) -> dict | None:
    rows = (js.get("results") or {}).get("bindings") or []
    if not rows:
        return None
    item = rows[0]["item"]["value"]
    rows = [r for r in rows if r["item"]["value"] == item]
    pick = lambda k: next((r[k]["value"] for r in rows if k in r and r[k].get("value")), None)  # noqa: E731
    emp = [float(r["employees"]["value"]) for r in rows if "employees" in r and re.match(r"^[\d.]+$", r["employees"]["value"])]
    return {"qid": item.rsplit("/", 1)[-1], "website": pick("website"), "founded": _year(pick("inception")), "employees": max(emp) if emp else None,
            "hq": pick("hqLabel"), "ja": pick("ja"), "en": pick("en")}


def src_wikidata(c: dict, cl: httpx.Client, **_) -> dict:
    code = (c.get("sec_code") or "")[:4]
    if not code:
        return {"status": "skipped", "detail": "no securities code"}
    d = parse_wikidata(_get_json(cl, "https://query.wikidata.org/sparql", params={"query": SPARQL.format(code=code), "format": "json"},
                                 headers={"Accept": "application/sparql-results+json", "User-Agent": UA}))
    if not d:
        return {"status": "none", "detail": "no Wikidata item with this TSE ticker"}
    page = f"https://www.wikidata.org/wiki/{d['qid']}"
    links = [{"kind": "wikidata", "url": page, "label": "Wikidata " + d["qid"], "verified": True}]
    facts = [{"key": "wikidata_id", "text": d["qid"], "url": page}]
    if clean_url(d["website"]):
        links.append({"kind": "official", "url": d["website"], "label": "Official site (Wikidata)", "verified": True})
    for k, label in (("ja", "Wikipedia (ja)"), ("en", "Wikipedia (en)")):
        if clean_url(d[k]):
            links.append({"kind": "wikipedia", "url": d[k], "label": label, "verified": True})
    if d["founded"]:
        facts.append({"key": "founded", "text": d["founded"], "url": page})
    if d["employees"]:
        facts.append({"key": "employees", "num": d["employees"], "unit": "persons", "url": page})
    if d["hq"]:
        facts.append({"key": "hq", "text": d["hq"], "url": page})
    return {"status": "ok", "links": links, "facts": facts, "detail": f"{d['qid']}: {len(links)} links"}


# ---------------------------------------------------------------------------------------------- source: Wikipedia
def wiki_title(url: str) -> tuple[str, str] | None:
    u = urlparse(url)
    m = re.match(r"^(\w+)\.wikipedia\.org$", u.hostname or "")
    if not m or not u.path.startswith("/wiki/"):
        return None
    return m.group(1), unquote(u.path[len("/wiki/"):])


def wiki_summary(lang: str, title: str, cl: httpx.Client) -> dict | None:
    r = cl.get(f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{quote(title.replace(' ', '_'), safe='')}", timeout=25, headers={"User-Agent": UA})
    if r.status_code != 200:
        return None
    js = r.json()
    if js.get("type") == "disambiguation" or not js.get("extract"):
        return None
    return {"text": _first_sentences(js["extract"]), "url": ((js.get("content_urls") or {}).get("desktop") or {}).get("page")
            or f"https://{lang}.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}", "title": js.get("title") or title}


def wiki_search_by_code(c: dict, cl: httpx.Client) -> dict | None:
    """Keyless fallback: ja.wikipedia full-text search for the securities code; accepts a hit only if code and name both match."""
    code, nm = (c.get("sec_code") or "")[:4], short_name(c.get("name_ja"))
    if not code or not nm:
        return None
    js = _get_json(cl, "https://ja.wikipedia.org/w/api.php", params={"action": "query", "list": "search", "srsearch": f'"{code}" 証券コード {nm}', "srlimit": 5,
                                                                   "format": "json", "formatversion": 2}, headers={"User-Agent": UA})
    for hit in (js.get("query") or {}).get("search") or []:
        snip = re.sub(r"<[^>]+>", "", hit.get("snippet") or "")
        if code in snip and (nm in hit.get("title", "") or nm in snip):
            ext = _get_json(cl, "https://ja.wikipedia.org/w/api.php", params={"action": "query", "prop": "extlinks", "titles": hit["title"], "ellimit": 40,
                                                                              "format": "json", "formatversion": 2}, headers={"User-Agent": UA})
            pages = (ext.get("query") or {}).get("pages") or []
            urls = [x.get("url") for p in pages for x in (p.get("extlinks") or [])]
            site = next((u for u in urls if clean_url(u) and not any((urlparse(u).hostname or "").endswith(b) for b in MARKET_HOSTS_SKIP)), None)
            return {"title": hit["title"], "site": site}
    return None


def src_wikipedia(c: dict, cl: httpx.Client, **_) -> dict:
    with db.db() as con:
        wl = [r["url"] for r in db.rows(con, "SELECT url FROM company_links WHERE company_id=? AND kind='wikipedia' ORDER BY label", (c["id"],))]
    links, facts = [], []
    pages = [t for t in (wiki_title(u) for u in wl) if t]
    if not pages:
        found = wiki_search_by_code(c, cl)
        if not found:
            return {"status": "none", "detail": "no Wikipedia article found (by Wikidata or by securities code)"}
        pages = [("ja", found["title"])]
        links.append({"kind": "wikipedia", "url": f"https://ja.wikipedia.org/wiki/{quote(found['title'].replace(' ', '_'))}", "label": "Wikipedia (ja)", "verified": False})
        if found["site"]:
            links.append({"kind": "official", "url": found["site"], "label": "Official site (from Wikipedia, check)", "verified": False})
    pages.sort(key=lambda p: p[0] != "ja")
    for lang, title in pages:
        s = wiki_summary(lang, title, cl)
        if s:
            facts.append({"key": "description", "text": s["text"], "url": s["url"]})
            break
    if not facts:
        return {"status": "none", "links": links, "detail": "article has no usable summary"}
    return {"status": "ok", "facts": facts, "links": links, "detail": "summary from Wikipedia (CC BY-SA 4.0)"}


# ---------------------------------------------------------------------------------------------- source: official site
class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self.meta: dict[str, str] = {}
        self._href, self._txt = None, []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a" and a.get("href"):
            self._href, self._txt = a["href"], []
        elif tag == "meta":
            k = (a.get("name") or a.get("property") or "").lower()
            if k and a.get("content"):
                self.meta.setdefault(k, a["content"])
        elif tag == "img" and self._href is not None and a.get("alt"):
            self._txt.append(a["alt"])

    def handle_data(self, data):
        if self._href is not None:
            self._txt.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.links.append((self._href, re.sub(r"\s+", " ", "".join(self._txt)).strip()))
            self._href = None


_RULES = [
    ("ir", r"(?:^|[/._-])(?:ir|investors?|stock)(?:[/._-]|$)", r"投資家|株主|IR情報|IR・|ＩＲ|Investor|^IR$|\bIR\b"),
    ("sustainability", r"sustainab|(?:^|[/._-])(?:csr|esg)(?:[/._-]|$)", r"サステナ|サステイナ|CSR|ＣＳＲ|ESG|ＥＳＧ|Sustainab"),
    ("research", r"research|(?:^|[/._-])(?:rd|r-d)(?:[/._-]|$)|technolog|innovation", r"研究開発|研究所|技術|テクノロジー|イノベーション|R&D|Technolog|Innovation|Research"),
    ("newsroom", r"newsroom|press|(?:^|[/._-])news(?:[/._-]|$)", r"プレスリリース|ニュースリリース|ニュース|お知らせ|Press|News"),
    ("careers", r"recruit|career|saiyo", r"採用|キャリア|Recruit|Career"),
    ("about", r"about|corporate|company|profile", r"企業情報|会社情報|会社概要|企業概要|About|Company"),
]


def classify_link(href: str, text: str) -> str | None:
    h, t = href.lower(), text or ""
    use_text = len(t) <= 30          # long anchor text is a headline or ticker item, not a navigation label
    for kind, hre, tre in _RULES:
        if re.search(hre, h) or (use_text and re.search(tre, t, re.I)):
            return kind
    return None


def parse_site(html: str, base: str) -> dict:
    p = _Page()
    try:
        p.feed(html)
    except Exception:
        pass
    best: dict[str, tuple[int, str, str]] = {}
    for href, text in p.links:
        if href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        url = clean_url(urljoin(base, href))
        kind = classify_link(href, text) if url else None
        if not kind:
            continue
        url = url.split("#")[0]
        score = ((0 if same_site(url, base) else 5) + urlparse(url).path.count("/") + (0 if text else 2)
                 + (3 if re.search(r"ライブラリ|資料|決算|library|report|pdf|download", text + " " + href, re.I) else 0))  # prefer a section's landing page
        if kind != "ir" and not same_site(url, base):
            continue  # IR pages are often hosted elsewhere; for the other kinds stay on the company's own domain
        if kind not in best or score < best[kind][0]:
            best[kind] = (score, url, text)
    desc = p.meta.get("description") or p.meta.get("og:description") or ""
    return {"links": {k: (v[1], v[2]) for k, v in best.items()}, "description": re.sub(r"\s+", " ", desc).strip(), "site_name": p.meta.get("og:site_name", "")}


PROBES = {"ir": ["/ir/", "/investors/", "/investor/", "/ir/index.html"], "research": ["/rd/", "/research/", "/technology/"], "careers": ["/recruit/", "/careers/"],
          "about": ["/company/", "/about/"]}


def probe_sections(c: dict, final: str, have: set, cl: httpx.Client, cap: int = 10) -> list[dict]:
    """Single-page sites list their sections in JavaScript menus the link parser cannot see: try the usual paths for the kinds still missing.
    A hit is an existing public HTML page whose address was not redirected away; it is marked unverified (a guess)."""
    u = urlparse(final)
    prefix = "/" + u.path.strip("/").split("/")[0] if u.path.strip("/") and "." not in u.path.strip("/").split("/")[0] else ""
    out, n = [], 0
    for kind, paths in PROBES.items():
        if kind in have:
            continue
        for path in paths:
            for base in dict.fromkeys([prefix + path, path]):
                if n >= cap:
                    return out
                n += 1
                url = f"{u.scheme}://{u.netloc}{base}"
                got = safe_get(url, cl, max_bytes=4000, hops=2)
                if got and urlparse(got[0]).path.rstrip("/") == urlparse(url).path.rstrip("/"):   # not redirected to the home page (soft 404)
                    out.append({"kind": kind, "url": got[0], "label": LINK_KINDS[kind], "verified": False})
                    break
            else:
                continue
            break
    return out


def src_site(c: dict, cl: httpx.Client, **_) -> dict:
    site = official_url(c["id"])
    if not site:
        return {"status": "skipped", "detail": "official site not known yet (Wikidata / gBizINFO / search did not find one; add it manually)"}
    got = safe_get(site, cl)
    if not got:
        return {"status": "none", "detail": f"could not read {urlparse(site).netloc} (blocked by robots.txt, not public, or not HTML)"}
    final, html = got
    try:
        from .. import media
        media.register_company_html(c["id"], final, html)  # logo address from the page we already hold
    except Exception:
        pass
    d = parse_site(html, final)
    links = [{"kind": k, "url": u, "label": (t if t and len(t) <= 25 else LINK_KINDS[k]), "verified": True} for k, (u, t) in d["links"].items()]
    links += probe_sections(c, final, {x["kind"] for x in links}, cl)
    facts = [{"key": "description", "text": _first_sentences(d["description"], 500), "url": final}] if len(d["description"]) > 30 else []
    return {"status": "ok" if links or facts else "none", "links": links, "facts": facts, "detail": f"{len(links)} section links" + (", meta description" if facts else "")}


# ---------------------------------------------------------------------------------------------- source: web search (optional)
INTENTS = (("ir", "{n} IR 投資家情報"), ("research", "{n} 研究開発 技術"))


def src_search(c: dict, cl: httpx.Client, search_fn=None, **_) -> dict:
    if search_fn is None and config.SEARCH_PROVIDER == "none":
        return {"status": "skipped", "detail": "no web search provider (Settings > Company sources)"}
    nm = short_name(c["name_ja"])
    site = official_url(c["id"])
    todo = ([("official", f"{nm} 公式サイト")] if not site else []) + [(k, q.format(n=nm)) for k, q in INTENTS if not _has_link(c["id"], k, verified_only=True)]
    if not todo:
        return {"status": "none", "detail": "nothing missing"}
    fn = search_fn or websearch.search
    links, used = [], 0
    for kind, q in todo[:3]:
        if search_fn is None and websearch.budget_left() <= 0:
            return {"status": "ok" if links else "none", "links": links, "detail": "daily search budget exhausted"}
        res = fn(q)
        used += 1
        with db.db() as con:
            con.execute("INSERT INTO search_log(day,provider,query,n_results,created_at) VALUES(?,?,?,?,?)", (date.today().isoformat(), config.SEARCH_PROVIDER, q, len(res), db.now()))
        for h in res:
            u = clean_url(h.get("url"))
            host = (urlparse(u).hostname or "") if u else ""
            if not u or any(host.endswith(b) for b in MARKET_HOSTS_SKIP):
                continue
            blob = f'{h.get("title","")} {h.get("snippet","")}'
            if kind == "official":
                if nm in blob or (c.get("name_en") and c["name_en"].lower() in blob.lower()):
                    root = f"{urlparse(u).scheme}://{host}/"
                    links.append({"kind": "official", "url": root, "label": "Official site (search result, check)", "verified": False})
                    site = root
                    break
            elif site and same_site(u, site):
                links.append({"kind": kind, "url": u, "label": (h.get("title") or "")[:80], "verified": False})
                break
        time.sleep(0 if search_fn else 0.2)
    return {"status": "ok" if links else "none", "links": links, "detail": f"{used} queries, {len(links)} links"}


# ---------------------------------------------------------------------------------------------- source: news (Google News RSS)
def _item_date(raw: str | None) -> str:
    try:
        return parsedate_to_datetime(raw).date().isoformat()
    except Exception:
        return ""


def parse_news(xml_text: str, names: list[str]) -> list[dict]:
    """Google News or Bing News RSS -> [{title,url,published,outlet}] for headlines that actually name the company."""
    out = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    for it in root.iter("item"):
        title, link = (it.findtext("title") or "").strip(), (it.findtext("link") or "").strip()
        if "bing.com/news/apiclick" in link:  # Bing wraps the article address in a redirect: unwrap it
            link = (parse_qs(urlparse(link).query).get("url") or [link])[0]
        link = clean_url(link)
        if not title or not link:
            continue
        outlet = (it.findtext("source") or next((e.text for e in it if e.tag.endswith("Source") and e.text), "") or "").strip()
        if outlet and title.endswith(" - " + outlet):
            title = title[: -len(outlet) - 3]
        if names and not any(n and n.lower() in title.lower() for n in names):
            continue  # headline does not name the company
        out.append({"title": title[:300], "url": link, "published": _item_date(it.findtext("pubDate")), "outlet": outlet[:80]})
    return sorted(out, key=lambda x: x["published"], reverse=True)[:20]


def src_news(c: dict, cl: httpx.Client, **_) -> dict:
    nm = short_name(c["name_ja"])
    names, errs = [nm, c.get("name_en") or ""], []
    feeds = [("google-news", "https://news.google.com/rss/search", {"q": f'"{nm}" when:90d', "hl": "ja", "gl": "JP", "ceid": "JP:ja"}),
             ("bing-news", "https://www.bing.com/news/search", {"q": f'"{nm}"', "format": "rss", "setlang": "ja", "cc": "JP"})]
    for name, url, params in feeds:
        try:
            r = cl.get(url, params=params, timeout=25, headers={"User-Agent": UA})
            if r.status_code != 200:
                errs.append(f"{name} HTTP {r.status_code}")
                continue
            items = parse_news(r.text, names)
            if items:
                for it in items:
                    it["feed"] = name
                return {"status": "ok", "news": items, "detail": f"{len(items)} headlines ({name})" + (f"; {'; '.join(errs)}" if errs else "")}
            errs.append(f"{name}: no headline names the company")
        except Exception as e:
            errs.append(f"{name}: {type(e).__name__}")
    return {"status": "error" if any("HTTP" in e or "Error" in e for e in errs) and not any("no headline" in e for e in errs) else "none", "detail": "; ".join(errs)[:300]}


# ---------------------------------------------------------------------------------------------- orchestration
FUNCS = {"gbizinfo": src_gbizinfo, "wikidata": src_wikidata, "wikipedia": src_wikipedia, "site": src_site, "search": src_search, "news": src_news}


def enrich(c: dict, sources: list[str] | None = None, client: httpx.Client | None = None, search_fn=None, pause: float = 0.3) -> dict:
    """Run the requested sources for one company row; returns {source: {status, detail, links, facts, news}} (status ok|none|skipped|error)."""
    sources = [s for s in (sources or config.ENRICH_SOURCES) if s in FUNCS]
    cl = client or netpolicy.Client(timeout=25, follow_redirects=False, headers={"User-Agent": UA})
    res: dict = {}
    try:
        save_links(c["id"], "generated", reference_links(c))
        for s in sources:
            try:
                r = FUNCS[s](c, cl, search_fn=search_fn)
            except Exception as e:  # one failing source must not stop the others
                r = {"status": "error", "detail": f"{type(e).__name__}: {e}"[:300]}
            n_l = save_links(c["id"], s, r.pop("links", []) or [], replace=(r["status"] == "ok" and s in ("gbizinfo", "wikidata", "wikipedia", "site")))
            facts = r.pop("facts", []) or []
            n_f = save_facts(c["id"], s, facts) if (facts or r["status"] == "ok") else 0
            news = r.pop("news", []) or []
            n_n = save_news(c["id"], news) if news else 0
            off = next((l for l in (official_url(c["id"]),) if l), None)
            if off:
                set_website_if_empty(c["id"], off)
            r.update(new_links=n_l, facts=n_f, news=n_n)
            res[s] = r
            if s not in ("search", "news"):
                time.sleep(pause)
        prof = {k: v for k, v in res.items() if k != "news"}
        with db.db() as con:
            if prof:
                waiting = not any(v["status"] == "ok" for v in prof.values()) and any(v["status"] == "error" and netpolicy.is_wait(v.get("detail", "")) for v in prof.values())
                con.execute("INSERT OR REPLACE INTO company_checks(company_id,source,last_checked,status,n_new,detail) VALUES(?,?,?,?,?,?)",
                            (c["id"], "intel", netpolicy.retry_stamp(config.ENRICH_RECHECK_DAYS) if waiting else db.now(),
                             "waiting" if waiting else ("ok" if any(v["status"] == "ok" for v in prof.values()) else "none"),
                             sum(v["new_links"] for v in prof.values()), ", ".join(f'{k}:{v["status"]}' for k, v in prof.items())[:400]))
            if "news" in res:
                nw = res["news"]["status"] == "error" and netpolicy.is_wait(res["news"].get("detail", ""))
                con.execute("INSERT OR REPLACE INTO company_checks(company_id,source,last_checked,status,n_new,detail) VALUES(?,?,?,?,?,?)",
                            (c["id"], "news", netpolicy.retry_stamp(config.NEWS_RECHECK_DAYS) if nw else db.now(), "waiting" if nw else res["news"]["status"],
                             res["news"]["news"], res["news"]["detail"][:200]))
        if prof:
            save_facts(c["id"], "enrich", [{"key": "last_result", "text": json.dumps({k: {x: v[x] for x in ("status", "detail", "new_links", "facts", "news")} for k, v in res.items()}, ensure_ascii=False)}])
    finally:
        if client is None:
            cl.close()
    return res


def save_news(cid: str, items: list[dict]) -> int:
    n = 0
    with db.db() as con:
        for it in items:
            n += con.execute("INSERT OR IGNORE INTO company_news(company_id,title,url,published,outlet,source,fetched_at) VALUES(?,?,?,?,?,?,?)",
                             (cid, it["title"], it["url"], it.get("published"), it.get("outlet"), it.get("feed", "news"), db.now())).rowcount
    return n


def run_cycle(per_day: int | None = None, client: httpx.Client | None = None, search_fn=None, pause: float = 0.3) -> dict:
    """Daily budgeted cycle: profile sources for the least recently enriched tracked companies, then news for the stalest ones."""
    from .. import discovery, store
    t0 = db.now()
    n = per_day or config.ENRICH_PER_DAY
    out = {"profiles": 0, "news": 0, "errors": []}
    prof = [s for s in config.ENRICH_SOURCES if s in FUNCS and s != "news"]
    from .. import activity
    todo = list(discovery._due("intel", n, config.ENRICH_RECHECK_DAYS))
    news_todo = list(discovery._due("news", n * 2, config.NEWS_RECHECK_DAYS))
    grand = max(1, len(todo) + len(news_todo))
    activity.report("Reading company sites and profiles", done=0, total=grand, expected_s=6)
    for i, c in enumerate(todo):
        activity.report(f"Profile {i + 1} of {len(todo)}: {c.get('name_ja') or c.get('id')}", done=i, total=grand, expected_s=6)
        try:
            r = enrich(c, prof, client=client, search_fn=search_fn, pause=pause)
            out["profiles"] += 1
            out["errors"] += [f'{c["name_ja"]}/{k}: {v["detail"]}' for k, v in r.items() if v["status"] == "error"][:2]
        except Exception as e:
            out["errors"].append(f'{c["name_ja"]}: {type(e).__name__}: {e}'[:200])
    for j, c in enumerate(news_todo):
        activity.report(f"News {j + 1} of {len(news_todo)}: {c.get('name_ja') or c.get('id')}", done=len(todo) + j, total=grand, expected_s=3)
        try:
            enrich(c, ["news"], client=client, pause=0)
            out["news"] += 1
        except Exception as e:
            out["errors"].append(f'{c["name_ja"]}/news: {type(e).__name__}: {e}'[:200])
        time.sleep(0 if client is not None else 0.3)
    store.log_run("enrich", "ok" if not out["errors"] else ("partial" if out["profiles"] + out["news"] else "failed"), json.dumps(out, ensure_ascii=False)[:1500], t0)
    out["errors"] = out["errors"][:10]
    return out


# ---------------------------------------------------------------------------------------------- read side
def profile(cid: str) -> dict:
    with db.db() as con:
        links = db.rows(con, "SELECT id,kind,url,label,source,verified FROM company_links WHERE company_id=? AND hidden=0 ORDER BY id", (cid,))
        facts = db.rows(con, "SELECT key,period,value_num,value_text,unit,source,url,fetched_at FROM company_facts WHERE company_id=? ORDER BY period", (cid,))
        news = db.rows(con, "SELECT title,url,published,outlet FROM company_news WHERE company_id=? ORDER BY COALESCE(published,'') DESC, id DESC LIMIT 20", (cid,))
    order = {k: i for i, k in enumerate(LINK_KINDS)}
    links.sort(key=lambda l: (order.get(l["kind"], 99), -l["verified"], l["id"]))
    fin: dict[str, dict[str, float]] = {}
    desc, attrs, patents, subsidies, last, fetched = [], {}, [], [], None, 0.0
    for f in facts:
        fetched = max(fetched, f["fetched_at"] or 0)
        k = f["key"]
        if k == "description":
            desc.append({"text": f["value_text"], "source": f["source"], "url": f["url"]})
        elif k == "last_result":
            try:
                last = json.loads(f["value_text"])
            except ValueError:
                pass
        elif k in ("revenue", "operating_income", "ordinary_income", "net_income", "total_assets", "net_assets", "rd_expense") or (k == "employees" and f["period"]):
            fin.setdefault(k, {})[f["period"]] = f["value_num"]
        elif k == "patent":
            patents.append({"title": f["value_text"], "year": f["period"]})
        elif k == "subsidy":
            subsidies.append({"title": f["value_text"], "year": f["period"], "amount": f["value_num"], "url": f["url"]})
        else:
            attrs.setdefault(k, {"value": f["value_num"] if f["value_num"] is not None else f["value_text"], "unit": f["unit"], "source": f["source"], "url": f["url"]})
    patents.sort(key=lambda x: x["year"], reverse=True)
    subsidies.sort(key=lambda x: x["year"], reverse=True)
    pri = {"wikipedia": 0, "site": 1, "gbizinfo": 2}
    desc.sort(key=lambda d: pri.get(d["source"], 9))
    return {"links": links, "description": desc, "attrs": attrs, "financials": fin, "patents": patents, "subsidies": subsidies, "news": news,
            "last_refresh": last, "fetched_at": fetched or None}


def add_manual_link(cid: str, url: str, label: str = "", kind: str = "other") -> dict:
    u = clean_url(url)
    if not u:
        raise ValueError("URL must start with http:// or https://")
    kind = kind if kind in LINK_KINDS else "other"
    with db.db() as con:
        con.execute("INSERT INTO company_links(company_id,kind,url,label,source,verified,hidden,added_at) VALUES(?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(company_id,url) DO UPDATE SET kind=excluded.kind,label=excluded.label,source='manual',verified=1,hidden=0",
                    (cid, kind, u, (label or "")[:120], "manual", 1, 0, db.now()))
        if kind == "official":
            con.execute("UPDATE companies SET website=? WHERE id=? AND (website IS NULL OR website='')", (u, cid))
    return {"ok": True}


def remove_link(cid: str, link_id: int) -> bool:
    with db.db() as con:
        r = con.execute("SELECT source FROM company_links WHERE id=? AND company_id=?", (link_id, cid)).fetchone()
        if not r:
            return False
        if r[0] == "manual":
            con.execute("DELETE FROM company_links WHERE id=?", (link_id,))
        else:  # keep a tombstone so the next refresh does not bring it back
            con.execute("UPDATE company_links SET hidden=1 WHERE id=?", (link_id,))
    return True


def status() -> dict:
    with db.db() as con:
        q = lambda s: con.execute(s).fetchone()[0]  # noqa: E731
        return {"companies_with_links": q("SELECT COUNT(DISTINCT company_id) FROM company_links WHERE source NOT IN ('generated') AND hidden=0"),
                "companies_with_site": q("SELECT COUNT(DISTINCT company_id) FROM company_links WHERE kind='official' AND hidden=0"),
                "companies_with_financials": q("SELECT COUNT(DISTINCT company_id) FROM company_facts WHERE key='revenue'"),
                "companies_with_news": q("SELECT COUNT(DISTINCT company_id) FROM company_news"),
                "enriched": q("SELECT COUNT(*) FROM company_checks WHERE source='intel'"),
                "gbizinfo_token": bool(config.GBIZINFO_TOKEN), "search_provider": config.SEARCH_PROVIDER}
