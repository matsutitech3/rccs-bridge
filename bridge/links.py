"""Shortcut links for the UI: where to look next for a team, a company or a pair. Pure string building: nothing is fetched here.

Fugaku results: the "Supercomputer Report Navigator" is R-CCS's generative-AI (RAG) service for exploring research outcomes produced on Japan's
supercomputers including Fugaku. It documents no query parameters, so the link opens its front page and the UI offers the team/PI name to copy and
paste into it. The other result pages are R-CCS's own lists and the HPCI publications database.
"""
from urllib.parse import quote

RCCS = "https://www.r-ccs.riken.jp"
GLOBAL = [
    {"id": "navigator", "label": "Fugaku results navigator (AI)", "url": "https://fugaku2nd.zendesk.com/hc/en-us/p/report_viewer_top",
     "hint": "R-CCS Supercomputer Report Navigator: ask in plain language about research outcomes on Fugaku and other Japanese supercomputers"},
    {"id": "achievements", "label": "Fugaku major achievements", "url": RCCS + "/en/fugaku/research/"},
    {"id": "highlights", "label": "Fugaku research highlights", "url": RCCS + "/en/fugaku/research/press/", "hint": "press releases of results obtained with Fugaku"},
    {"id": "hpci", "label": "HPCI publications database", "url": "https://www.hpci-office.jp/hpcidatabase/publications/search.html?parent_folder=15",
     "hint": "all results published from HPCI systems, including those without a press release"},
    {"id": "press", "label": "R-CCS press releases", "url": RCCS + "/en/research/press/"},
    {"id": "news", "label": "R-CCS news", "url": RCCS + "/en/outreach/topics/"},
    {"id": "photos", "label": "R-CCS photo gallery", "url": RCCS + "/en/outreach/photos/", "hint": "use of the photos needs RIKEN's permission; they are only linked here"},
    {"id": "teams", "label": "R-CCS teams and units", "url": RCCS + "/en/research/teams/"},
    {"id": "collab", "label": "Research and industrial collaboration", "url": RCCS + "/en/research/collab/"},
    {"id": "assistant", "label": "R-CCS AI assistant", "url": RCCS + "/en/ai-assistant/index.html"},
]


def _q(s: str) -> str:
    return quote(" ".join((s or "").split()))


def team_links(team: dict) -> dict:
    name, pi = team.get("name_en") or "", team.get("pi") or ""
    query = " ".join(x for x in [name, pi] if x)
    links = []
    if team.get("url"):
        links.append({"label": "R-CCS team page", "url": team["url"]})
    links += [
        {"label": "Fugaku results navigator", "url": GLOBAL[0]["url"], "copy": query, "hint": "opens the navigator; the team/principal name is copied so you can paste it in"},
        {"label": "Fugaku research highlights", "url": GLOBAL[2]["url"]},
        {"label": "HPCI publications", "url": GLOBAL[3]["url"]},
        {"label": "Scholar: principal", "url": f"https://scholar.google.com/scholar?q={_q(pi)}"} if pi else None,
        {"label": "dblp: principal", "url": f"https://dblp.org/search?q={_q(pi)}"} if pi else None,
        {"label": "R-CCS site: this team", "url": f"https://www.google.com/search?q={_q(name)}+site:r-ccs.riken.jp"} if name else None,
    ]
    return {"query": query, "links": [x for x in links if x]}


def company_links(c: dict) -> dict:
    name = c.get("name_ja") or c.get("name_en") or ""
    code = (c.get("sec_code") or "").strip()
    links = []
    if c.get("website"):
        links.append({"label": "Company site", "url": c["website"]})
    if code:
        links += [{"label": "Kabutan", "url": f"https://kabutan.jp/stock/?code={_q(code[:4])}"},
                  {"label": "Yahoo! Finance JP", "url": f"https://finance.yahoo.co.jp/quote/{_q(code[:4])}.T"}]
    links += [
        {"label": "News search", "url": f"https://news.google.com/search?q={_q(name)}"} if name else None,
        {"label": "IR / press search", "url": f"https://www.google.com/search?q={_q(name)}+IR+プレスリリース"} if name else None,
        {"label": "Mentions on R-CCS site", "url": f"https://www.google.com/search?q={_q(name)}+site:r-ccs.riken.jp"} if name else None,
        {"label": "HPC / AI search", "url": f"https://www.google.com/search?q={_q(name)}+スーパーコンピュータ+OR+HPC+OR+生成AI"} if name else None,
    ]
    return {"links": [x for x in links if x]}
