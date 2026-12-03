"""All configuration comes from environment variables (see .env.example)."""
import os
from pathlib import Path


def _b(name: str, default: bool) -> bool:
    v = os.getenv(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "on")


DATA_DIR = Path(os.getenv("BRIDGE_DATA_DIR", str(Path(__file__).resolve().parent.parent / "data")))
DB_PATH = os.getenv("BRIDGE_DB", "/var/lib/bridge/bridge.db")

# LLM: provider "none" runs the whole system in deterministic heuristic mode.
LLM_PROVIDER = os.getenv("BRIDGE_LLM_PROVIDER", "none").lower()  # none | openai | anthropic
LLM_BASE_URL = os.getenv("BRIDGE_LLM_BASE_URL", "")  # openai-compatible base, e.g. llama.cpp: http://host.docker.internal:8082/v1
LLM_API_KEY = os.getenv("BRIDGE_LLM_API_KEY", "")
LLM_MODEL = os.getenv("BRIDGE_LLM_MODEL", "")
LLM_JUDGE_MODEL = os.getenv("BRIDGE_LLM_JUDGE_MODEL", "") or LLM_MODEL
LLM_TIMEOUT = float(os.getenv("BRIDGE_LLM_TIMEOUT", "600"))  # local CPU/NPU models are slow; seconds
LLM_MAX_TOKENS = int(os.getenv("BRIDGE_LLM_MAX_TOKENS", "4096"))  # reasoning models spend tokens on thinking
LLM_JSON_MODE = os.getenv("BRIDGE_LLM_JSON_MODE", "true").strip().lower() in ("1", "true", "yes", "on")  # response_format=json_object
LLM_EXTRA_BODY = os.getenv("BRIDGE_LLM_EXTRA_BODY", "")  # JSON merged into every request, e.g. {"chat_template_kwargs":{"enable_thinking":false}}

EDINET_API_KEY = os.getenv("EDINET_API_KEY", "")
ARXIV_ENABLED = _b("BRIDGE_ARXIV_ENABLED", True)
WORKER_ARXIV_HOURS = float(os.getenv("WORKER_ARXIV_HOURS", "24"))
WORKER_EDINET_HOURS = float(os.getenv("WORKER_EDINET_HOURS", "24"))
WORKER_POLL_SECONDS = float(os.getenv("WORKER_POLL_SECONDS", "60"))

LOAD_SYNTHETIC = _b("BRIDGE_LOAD_SYNTHETIC", True)

# Scoring weights (design paper: S 0.30, I 0.30, F 0.25, St 0.15)
WEIGHTS = {"S": 0.30, "I": 0.30, "F": 0.25, "St": 0.15}
FRESHNESS_MONTHS = 12  # capability cards decay after this many months without verification

# ---- Need discovery ------------------------------------------------------------------------
CONTACT = os.getenv("BRIDGE_CONTACT", "rccs-bridge@example.invalid")  # put a real contact in the crawler User-Agent
SEARCH_PROVIDER = os.getenv("SEARCH_PROVIDER", "none").lower()  # none | brave | tavily | google | searxng
SEARCH_API_KEY = os.getenv("SEARCH_API_KEY", "")
SEARCH_CX = os.getenv("SEARCH_CX", "")      # Google Programmable Search engine id
SEARCH_URL = os.getenv("SEARCH_URL", "")    # SearXNG base URL, e.g. http://host.docker.internal:8888
WEB_DAILY_BUDGET = int(os.getenv("WEB_DAILY_BUDGET", "100"))   # search queries per day
WEB_FETCH_PAGES = os.getenv("WEB_FETCH_PAGES", "false").strip().lower() in ("1", "true", "yes", "on")
OPENALEX_API_KEY = os.getenv("OPENALEX_API_KEY", "")
OPENALEX_MAILTO = os.getenv("OPENALEX_MAILTO", "")
OPENALEX_QUERY = os.getenv("OPENALEX_QUERY", 'simulation OR computational OR numerical OR "machine learning" OR molecular')
DISCOVERY_SOURCES = [x.strip() for x in os.getenv("DISCOVERY_SOURCES", "edinet,openalex,web,prior").split(",") if x.strip()]
DISCOVERY_COMPANIES_PER_DAY = int(os.getenv("DISCOVERY_COMPANIES_PER_DAY", "25"))
DISCOVERY_RECHECK_DAYS = int(os.getenv("DISCOVERY_RECHECK_DAYS", "30"))
UNIVERSE_REFRESH_DAYS = int(os.getenv("UNIVERSE_REFRESH_DAYS", "30"))
JPX_URL = os.getenv("JPX_URL", "https://www.jpx.co.jp/markets/statistics-equities/misc/tvdivq0000001vg2-att/data_j.xlsx")
EDINET_CODELIST_URL = os.getenv("EDINET_CODELIST_URL", "https://disclosure2dl.edinet-fsa.go.jp/searchdocument/codelist/Edinetcode.zip")
OPENALEX_DAILY_BUDGET = int(os.getenv("OPENALEX_DAILY_BUDGET", "300"))  # API calls per day
# ---- Company enrichment (links, profile, financials, news) ----------------------------------------
GBIZINFO_TOKEN = os.getenv("GBIZINFO_TOKEN", "")               # free token for the METI gBizINFO API (corporate facts, patents, subsidies)
ENRICH_PER_DAY = int(os.getenv("ENRICH_PER_DAY", "40"))         # tracked companies enriched per daily cycle
ENRICH_RECHECK_DAYS = int(os.getenv("ENRICH_RECHECK_DAYS", "30"))
NEWS_RECHECK_DAYS = int(os.getenv("NEWS_RECHECK_DAYS", "7"))
ENRICH_SOURCES = [x.strip() for x in os.getenv("ENRICH_SOURCES", "gbizinfo,wikidata,wikipedia,site,search").split(",") if x.strip()]

# ---- Team intelligence ------------------------------------------------------------------------
SERPAPI_KEY = os.getenv("SERPAPI_KEY", "")                  # optional: Google Scholar author profiles via SerpAPI (paid third party)
TEAM_RECHECK_DAYS = int(os.getenv("TEAM_RECHECK_DAYS", "14"))
TEAM_RECENT_MONTHS = int(os.getenv("TEAM_RECENT_MONTHS", "24"))
S2_API_KEY = os.getenv("S2_API_KEY", "")  # optional free Semantic Scholar key (raises rate limits)

# ---- Politeness towards external services (bridge/netpolicy.py) ----------------------------------------------
NET_POLICY = _b("BRIDGE_NET_POLICY", True)               # per-host spacing + daily caps + back-off; switch off only in tests
NET_MAX_WAIT_S = float(os.getenv("BRIDGE_NET_MAX_WAIT_S", "90"))   # a request that would have to wait longer than this is skipped until the next cycle

# ---- Scheduler and matchmaking ----------------------------------------------------------------------------------
TEAM_PAGES_DAYS = float(os.getenv("TEAM_PAGES_DAYS", "7"))          # re-read each team's own page
TEAMS_PER_CYCLE = int(os.getenv("TEAMS_PER_CYCLE", "6"))            # teams refreshed per scheduler tick (spreads load over the day)
MATCH_LIGHT_HOURS = float(os.getenv("MATCH_LIGHT_HOURS", "24"))     # lightweight all-pairs matching
MATCH_PROMISING = float(os.getenv("MATCH_PROMISING", "0.35"))       # light score at or above which a pair is escalated (PLACEHOLDER: calibrate with replay)
MATCH_DEEP_PER_HOUR = int(os.getenv("MATCH_DEEP_PER_HOUR", "8"))    # AI deep-dives started per rolling hour
MATCH_DEEP_RECHECK_DAYS = int(os.getenv("MATCH_DEEP_RECHECK_DAYS", "14"))  # a pair whose inputs did not change is skipped for this long
MEDIA_FETCH = os.getenv("MEDIA_FETCH", "1").lower() in ("1", "true", "yes", "on")   # pictures: R-CCS banners, team portraits, company logos
MEDIA_TEAMS_PER_CYCLE = int(os.getenv("MEDIA_TEAMS_PER_CYCLE", "10"))        # team pages read for portraits per hourly slice
MEDIA_COMPANIES_PER_CYCLE = int(os.getenv("MEDIA_COMPANIES_PER_CYCLE", "6"))  # company home pages read for logos per hourly slice
MEDIA_FETCH_PER_CYCLE = int(os.getenv("MEDIA_FETCH_PER_CYCLE", "20"))         # pictures downloaded per hourly slice
NEWS_FETCH = os.getenv("NEWS_FETCH", "1").lower() in ("1", "true", "yes", "on")  # R-CCS news / press releases / Fugaku research highlights
NEWS_PER_CYCLE = int(os.getenv("NEWS_PER_CYCLE", "15"))                       # entry pages read per slice (each spaced by the host policy)
NEWS_ARCHIVE_YEARS = int(os.getenv("NEWS_ARCHIVE_YEARS", "2"))               # older year pages followed from the listings (0 = current year only)
MATCH_DEEP_RETRY_HOURS = float(os.getenv("MATCH_DEEP_RETRY_HOURS", "6"))      # a failed deep-dive is retried after this long
MATCH_DEEP_CHANGE_GAP_HOURS = float(os.getenv("MATCH_DEEP_CHANGE_GAP_HOURS", "6"))  # a pair is re-dug for a change at most this often
MATCH_FP_SIGNALS = int(os.getenv("MATCH_FP_SIGNALS", "8"))                # a company change counts when it touches its N strongest signals
MATCH_FP_ARCH_MIN = float(os.getenv("MATCH_FP_ARCH_MIN", "0.3"))          # a team change counts when it moves an archetype weighted at least this
MATCH_DEEP_INTERVAL = os.getenv("MATCH_DEEP_INTERVAL", "15 min")        # how often the deep-dive job wakes up (choice, see settings.DEEP_INTERVALS)


DEEP_INTERVALS = {"15 min": 0.25, "30 min": 0.5, "1 h": 1.0, "2 h": 2.0, "3 h": 3.0, "6 h": 6.0, "12 h": 12.0, "24 h": 24.0}


def deep_interval_hours() -> float:
    return DEEP_INTERVALS.get(str(MATCH_DEEP_INTERVAL).strip().lower(), 0.25)
MATCH_TOP_TEAMS = int(os.getenv("MATCH_TOP_TEAMS", "5"))            # light pairs kept per company
