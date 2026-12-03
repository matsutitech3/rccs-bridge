"""Runtime settings: API keys and collector options editable in the UI, stored in SQLite, overriding environment values.

Precedence: value saved in the UI (settings table) > environment/.env > built-in default. Changes take effect without a restart:
the API applies them immediately and the worker re-applies them on every loop. Secret values are never returned by the API,
only whether they are set and their last four characters.
"""
import httpx

from . import config, db

# kind: str | int | bool | choice
FIELDS: list[dict] = [
    dict(key="OPENALEX_API_KEY", group="Research sources", label="OpenAlex API key", kind="str", secret=True, test="openalex",
         help="Free. Required since 2026-02 for the OpenAlex collectors (team publications, company publications). "
              "Create a free account at openalex.org, open Settings, copy the API key.", url="https://openalex.org/settings/api"),
    dict(key="OPENALEX_MAILTO", group="Research sources", label="Contact e-mail for OpenAlex / Crossref", kind="str",
         help="Polite-pool identification sent with requests (no mail is ever sent to it)."),
    dict(key="S2_API_KEY", group="Research sources", label="Semantic Scholar API key (optional)", kind="str", secret=True, test="s2",
         help="Works without a key but is rate limited. A free key raises the limits.", url="https://www.semanticscholar.org/product/api#api-key-form"),
    dict(key="SERPAPI_KEY", group="Research sources", label="SerpAPI key (Google Scholar author profiles)", kind="str", secret=True, test="serpapi",
         help="Google Scholar has no official API. SerpAPI (paid third party) returns an author profile's articles as JSON, one call per researcher. "
              "Put the researcher's Scholar user id in the team's Sources.", url="https://serpapi.com/manage-api-key"),
    dict(key="EDINET_API_KEY", group="Company sources", label="EDINET API key", kind="str", secret=True, test="edinet",
         help="Free. Register at the EDINET API site (FSA Japan) to obtain a subscription key.", url="https://api.edinet-fsa.go.jp/api/auth/index.aspx?mode=1"),
    dict(key="SEARCH_PROVIDER", group="Company sources", label="Web search provider", kind="choice", choices=["none", "brave", "tavily", "google", "searxng"],
         help="Used by the web-search need collector. 'none' disables it."),
    dict(key="SEARCH_API_KEY", group="Company sources", label="Web search API key", kind="str", secret=True, test="search",
         help="Key for Brave Search / Tavily / Google Programmable Search."),
    dict(key="SEARCH_CX", group="Company sources", label="Google Programmable Search engine id (cx)", kind="str"),
    dict(key="SEARCH_URL", group="Company sources", label="SearXNG base URL", kind="str", help="e.g. http://host.docker.internal:8888"),
    dict(key="WEB_DAILY_BUDGET", group="Company sources", label="Web searches per day", kind="int"),
    dict(key="WEB_FETCH_PAGES", group="Company sources", label="Fetch result pages (robots.txt respected)", kind="bool"),
    dict(key="OPENALEX_DAILY_BUDGET", group="Company sources", label="OpenAlex calls per day (company publications)", kind="int"),
    dict(key="GBIZINFO_TOKEN", group="Company sources", label="gBizINFO API token (optional)", kind="str", secret=True, test="gbizinfo",
         help="Free (METI). Adds official company URL, employees, capital, patents and subsidies to the company card. Apply for an API token at the gBizINFO site.",
         url="https://info.gbiz.go.jp/api/index.html"),
    dict(key="ENRICH_PER_DAY", group="Schedule", label="Companies enriched per day (links, profile, news)", kind="int"),
    dict(key="ENRICH_RECHECK_DAYS", group="Schedule", label="Profile re-check interval (days)", kind="int"),
    dict(key="NEWS_RECHECK_DAYS", group="Schedule", label="News re-check interval (days)", kind="int"),
    dict(key="DISCOVERY_COMPANIES_PER_DAY", group="Schedule", label="Companies checked per day", kind="int"),
    dict(key="DISCOVERY_RECHECK_DAYS", group="Schedule", label="Company re-check interval (days)", kind="int"),
    dict(key="TEAM_RECHECK_DAYS", group="Schedule", label="Team re-check interval (days)", kind="int"),
    dict(key="TEAM_PAGES_DAYS", group="Schedule", label="Team page re-read interval (days)", kind="float"),
    dict(key="TEAMS_PER_CYCLE", group="Schedule", label="Teams refreshed per hourly slice", kind="int"),
    dict(key="MEDIA_FETCH", group="Schedule", label="Fetch pictures (R-CCS banners, team portraits, company logos)", kind="bool",
         help="The worker downloads each picture once from the page it appears on (robots.txt and the rate limits respected) and keeps it in the database."),
    dict(key="MEDIA_TEAMS_PER_CYCLE", group="Schedule", label="Team pages read for portraits per hourly slice", kind="int"),
    dict(key="MEDIA_COMPANIES_PER_CYCLE", group="Schedule", label="Company home pages read for logos per hourly slice", kind="int"),
    dict(key="MEDIA_FETCH_PER_CYCLE", group="Schedule", label="Pictures downloaded per hourly slice", kind="int"),
    dict(key="NEWS_FETCH", group="Schedule", label="Collect R-CCS news, press releases and Fugaku research highlights", kind="bool",
         help="Reads the public R-CCS news and research-highlight lists and each entry page (robots.txt and the rate limits respected), links entries to teams by team, principal and member names."),
    dict(key="NEWS_PER_CYCLE", group="Schedule", label="News entry pages read per slice", kind="int"),
    dict(key="NEWS_ARCHIVE_YEARS", group="Schedule", label="Older years of news followed from the lists (0 = current year only)", kind="int"),
    dict(key="NET_POLICY", group="Schedule", label="Rate-limit external services (strongly recommended)", kind="bool",
         help="Per-host spacing, daily caps and back-off after 429/503 for every outgoing request. Switch off only for testing."),
    dict(key="MATCH_LIGHT_HOURS", group="Matchmaking", label="Lightweight matching interval (hours)", kind="float"),
    dict(key="MATCH_PROMISING", group="Matchmaking", label="Promising threshold (light score 0-1)", kind="float",
         help="A team-company pair at or above this score is escalated to an AI deep-dive automatically. Placeholder value: calibrate with replay evidence."),
    dict(key="MATCH_DEEP_INTERVAL", group="Matchmaking", label="Deep-dive job runs every", kind="choice", choices=list(config.DEEP_INTERVALS),
         help="How often the deep-diver wakes up and works through promising pairs. Each wake-up does at most one quarter of an hour's budget (8 per hour = 2 per 15 min)."),
    dict(key="MATCH_DEEP_PER_HOUR", group="Matchmaking", label="AI deep-dives per hour (upper bound)", kind="int",
         help="Rolling one-hour budget for automatic deep-dives (each may call the AI model). 0 pauses them."),
    dict(key="MATCH_DEEP_RECHECK_DAYS", group="Matchmaking", label="Skip an unchanged pair for (days)", kind="int",
         help="A pair already dug whose team and company inputs have not changed significantly is skipped this long. A significant change re-opens it at once."),
    dict(key="MATCH_DEEP_RETRY_HOURS", group="Matchmaking", label="Retry a failed deep-dive after (hours)", kind="float"),
    dict(key="MATCH_DEEP_CHANGE_GAP_HOURS", group="Matchmaking", label="Re-dig a changed pair at most every (hours)", kind="float",
         help="Stops a pair whose inputs keep changing from being re-dug on every wake-up."),
    dict(key="MATCH_FP_SIGNALS", group="Matchmaking", label="Company change counts when it touches its N strongest signals", kind="int",
         help="'Significant change' of a company = a different set of its N strongest signals (new, dropped or re-graded). Weak stray signals are ignored."),
    dict(key="MATCH_FP_ARCH_MIN", group="Matchmaking", label="Team change counts for archetype weights from", kind="float",
         help="'Significant change' of a team = a card added, removed, re-summarised or re-graded, or an archetype at or above this weight appearing or disappearing."),
    dict(key="MATCH_TOP_TEAMS", group="Matchmaking", label="Teams kept per company", kind="int"),
    dict(key="CONTACT", group="Schedule", label="Contact string in crawler User-Agent", kind="str",
         help="Put a real mailbox so site operators can reach you."),
]
BY_KEY = {f["key"]: f for f in FIELDS}
_DEFAULTS = {k: getattr(config, k) for k in BY_KEY}  # environment values at import time


def _cast(f: dict, raw: str):
    k = f["kind"]
    if k == "int":
        return int(str(raw).strip())
    if k == "float":
        return float(str(raw).strip())
    if k == "bool":
        return str(raw).strip().lower() in ("1", "true", "yes", "on")
    if k == "choice":
        v = str(raw).strip()
        v = next((c for c in f["choices"] if c.lower() == v.lower()), v)
        if v not in f["choices"]:
            raise ValueError(f'{f["key"]}: must be one of {", ".join(f["choices"])}')
        return v
    return str(raw).strip()


def stored() -> dict[str, str]:
    with db.db() as con:
        return {r["key"]: r["value"] for r in con.execute("SELECT key, value FROM settings")}


def apply() -> None:
    """Copy stored values into the config module (call on start-up and on every worker loop)."""
    st = stored()
    for k, f in BY_KEY.items():
        if k in st:
            try:
                setattr(config, k, _cast(f, st[k]))
                continue
            except ValueError:
                pass
        setattr(config, k, _DEFAULTS[k])


def view() -> list[dict]:
    st = stored()
    out = []
    for f in FIELDS:
        k = f["key"]
        cur = getattr(config, k)
        item = {x: f.get(x) for x in ("key", "group", "label", "kind", "secret", "help", "url", "choices", "test")}
        item["source"] = "ui" if k in st else ("env" if _DEFAULTS[k] not in ("", None, "none", False) else "unset")
        if f.get("secret"):
            item.update(set=bool(cur), hint=("…" + str(cur)[-4:]) if cur else "")
        else:
            item.update(set=cur not in ("", None), value=cur)
        out.append(item)
    return out


def save(values: dict) -> dict:
    """values: {key: new value}. '' clears the UI override (falls back to the environment value). Unknown keys are rejected."""
    bad = [k for k in values if k not in BY_KEY]
    if bad:
        raise ValueError("unknown setting: " + ", ".join(bad))
    changed = []
    with db.db() as con:
        for k, v in values.items():
            if v is None:
                continue
            if isinstance(v, bool):
                v = "true" if v else "false"
            v = str(v).strip()
            if v == "":
                con.execute("DELETE FROM settings WHERE key=?", (k,))
            else:
                _cast(BY_KEY[k], v)  # validate
                con.execute("INSERT OR REPLACE INTO settings(key,value,updated_at) VALUES(?,?,?)", (k, v, db.now()))
            changed.append(k)
    apply()
    return {"changed": changed}


# ---------------------------------------------------------------------------------------------- connection tests
NOKEY = "no key saved yet: paste it in the box and press Test again (the box is tested), then Save"
def test(key: str, client: httpx.Client | None = None, value: str | None = None) -> dict:
    """One cheap authenticated call per service. Reports the HTTP status honestly; never echoes the key.
    `value` = what is typed in the box but not saved yet: it is tested instead of the saved one (and never stored)."""
    from datetime import date, timedelta
    f = BY_KEY.get(key)
    if not f or not f.get("test"):
        return {"ok": False, "detail": "no test available for this setting"}
    typed = (value or "").strip()
    cur = lambda k: typed if (typed and k == key) else getattr(config, k)  # noqa: E731
    c = client or httpx.Client(timeout=25, headers={"User-Agent": f"RCCSBridge/0.4 ({config.CONTACT})"})
    try:
        t = f["test"]
        if t == "openalex":
            if not cur("OPENALEX_API_KEY"):
                return {"ok": False, "detail": NOKEY}
            r = c.get("https://api.openalex.org/works", params={"per-page": 1, "api_key": cur("OPENALEX_API_KEY")})
        elif t == "edinet":
            if not cur("EDINET_API_KEY"):
                return {"ok": False, "detail": NOKEY}
            r = c.get("https://api.edinet-fsa.go.jp/api/v2/documents.json",
                      params={"date": (date.today() - timedelta(days=3)).isoformat(), "type": 1, "Subscription-Key": cur("EDINET_API_KEY")})
        elif t == "s2":
            r = c.get("https://api.semanticscholar.org/graph/v1/author/search", params={"query": "Jens Domke", "limit": 1},
                      headers={"x-api-key": cur("S2_API_KEY")} if cur("S2_API_KEY") else {})
        elif t == "gbizinfo":
            if not cur("GBIZINFO_TOKEN"):
                return {"ok": False, "detail": NOKEY}
            r = c.get("https://info.gbiz.go.jp/hojin/v1/hojin/1180301018771", headers={"X-hojinInfo-api-token": cur("GBIZINFO_TOKEN"), "Accept": "application/json"})
        elif t == "serpapi":
            if not cur("SERPAPI_KEY"):
                return {"ok": False, "detail": NOKEY}
            r = c.get("https://serpapi.com/account", params={"api_key": cur("SERPAPI_KEY")})
        elif t == "search":
            from .collectors import websearch
            res = websearch.search("理化学研究所 計算科学研究センター", n=3, client=c)
            return {"ok": True, "detail": f"{len(res)} result(s) from {config.SEARCH_PROVIDER}"}
        else:
            return {"ok": False, "detail": "unknown test"}
        ok = r.status_code == 200
        detail = f"HTTP {r.status_code}" + ("" if ok else {401: " - key rejected", 403: " - key rejected or not allowed", 429: " - rate limited"}.get(r.status_code, ""))
        return {"ok": ok, "detail": detail, "typed": bool(typed)}
    except Exception as e:  # network errors, provider config errors
        return {"ok": False, "detail": f"{type(e).__name__}: {e}"[:300]}
    finally:
        if client is None:
            c.close()
