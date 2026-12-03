# R-CCS Bridge — Operating manual (v0.5.10, 2026-12-03)

R-CCS Bridge matches R-CCS research assets (capability cards of each team) with industry needs and scores proposals. It runs on this PC in Docker and is used in the browser at **http://127.0.0.1:8080**. Nothing is ever sent to a company or a person; every external-facing output ends at a human decision.

## 1. The one command

Where it lives: the install folder, `C:\Users\matsu\OneDrive\お気に入り\ドキュメント\rccs-bridge` on your PC, which holds `rccs.bat` (Windows) and `rccs.sh` (macOS/Linux). `rccs` only works from inside that folder unless you run the one-time step below. Open a terminal there (or double-click `rccs.bat`) and run:

```
rccs
```

That is the same as `rccs refresh`: it rebuilds the image from the files in the folder, restarts the API and the worker, waits until the service is healthy and opens the browser. Your data (database, saved keys, AI providers) lives in a Docker volume and is **kept**; your `.env` is **kept**.

| Command | What it does |
|---|---|
| `rccs` or `rccs refresh` | Rebuild and restart everything, wait until healthy, open the browser. |
| `rccs restart` | Restart without rebuilding (use after editing `.env` or `data\*.yaml`). |
| `rccs update C:\path\rccs-bridge-v0.4.zip` | Unpack a new version over this folder (keeps `.env`, backs up your `data\*.yaml`), then refresh. |
| `rccs harvest` | Collect now: refresh all teams from public sources and run a company-discovery cycle. |
| `rccs enrich` | Start company enrichment now (links, profile, news for the least recently enriched tracked companies) in the background. `rccs harvest` does this too. |
| `rccs match` | Start team × company matchmaking now (light pass, then AI deep-dive of promising pairs) in the background. |
| `rccs schedule` | Print every periodic job (last run, result, next due) and today's request count per external service. |
| `rccs status` | Show health, counts and which keys are set. |
| `rccs logs` | Last 80 log lines of the API and worker. |
| `rccs backup` | Copy the database to `backup\bridge-YYYYMMDD-HHMM.db`. |
| `rccs stop` | Stop the service (data is kept). |
| `rccs path` | One time only: make `rccs` work from any folder (adds the install folder to your user PATH). Same as double-clicking `rccs-path.bat`. Then open a **new** terminal. |

On macOS/Linux use `./rccs.sh` with the same commands (`./rccs.sh path` links `~/.local/bin/rccs`).

**Typing `rccs` says "not recognized"?** (1) You are not inside the install folder: run `cd` to it first, or run `rccs path` once. (2) In PowerShell the current folder is not searched: type `.\rccs` (or `.\rccs.bat`), or run `rccs path`.

> Requirement: Docker Desktop must be running. The first build takes a few minutes; later ones are quick.

## 2. Keys and options (Settings tab)

Open **Settings**. Values saved there are stored in the local database, applied immediately (**no restart**) and override `.env`. Secrets are never shown again, only their last four characters. **Reset** returns a field to its `.env` value. Every key has a **Test** button.

### 2.1 Set the OpenAlex key

1. Create a free account at https://openalex.org and open https://openalex.org/settings/api. Copy the key.
2. Settings → Research sources → **OpenAlex API key**: paste the key, press **Test** (it tests what you pasted; expect `HTTP 200`), then press the blue **Save Research sources** button at the bottom of that group. Test alone does not save. The badge next to the field changes to *set …1234* once saved.
3. Research teams → pick a team → **Refresh from public sources**. OpenAlex now resolves the author by name; the result is marked *unverified* until you press **Confirm** in the team's **Sources** tab.

Alternative without the UI: add `OPENALEX_API_KEY=...` to `.env`, then run `rccs restart`.

### 2.2 Other keys

| Key | Needed for | Cost |
|---|---|---|
| EDINET API key | Real company signals (issues text, R&D expense) from Japanese securities reports | free |
| Semantic Scholar key | Higher rate limits for team publications (works without) | free |
| SerpAPI key | Google Scholar author profiles, one call per researcher | paid third party |
| gBizINFO token | Official company URL, employees, capital, patents and public subsidies on the company card (METI, apply for a free token) | free |
| Web search provider + key | Web-search company signals (Brave, Tavily, Google PSE, SearXNG) | provider-dependent |

### 2.3 Is there a Google Scholar API?

No. Google offers no official Scholar API, and scraping it violates its terms and is blocked quickly. Options, best first:

1. **Do not depend on Scholar.** For each researcher the system already collects publications from the team page, arXiv, Semantic Scholar, Crossref and OpenAlex without any Scholar access. This covers most of what Scholar shows.
2. **SerpAPI (paid)** has a "Google Scholar Author" endpoint that returns a profile's articles as JSON, one request per researcher; looping over all teams is the "batch". Set the SerpAPI key in Settings and add the researcher's `scholar_user` (the id after `user=` in their profile URL) in the team's Sources tab.
3. **The researcher exports their own profile** (Scholar profile → select all → Export → CSV or BibTeX) and you paste it into Research teams → Sources → *Import from Google Scholar*.

DBLP currently answers automated clients with a bot-check page, so it cannot be used; the system reports this instead of failing silently.

## 3. AI models (AI models tab)

Register as many AI services as you like and use them in three ways.

1. **Register.** Choose a provider (Anthropic, OpenAI, Google Gemini, Mistral, xAI, DeepSeek, Groq, OpenRouter, llama.cpp or Ollama on this PC, or any OpenAI-compatible URL). The form fills the endpoint and shows where to get a key. Paste the key (or `env:NAME` to read an environment variable) and **Save**.
2. **Pick the model from the provider's own list.** As soon as the endpoint (and key, where one is needed) is entered, the form asks the provider which models it offers and fills the **Model** drop-down: chat models first, newest first, with the provider's display name where it gives one. Under the drop-down you see what the provider reports about the selected model: display name, context size, release date, price (OpenRouter), and description. Embedding, audio and image models are listed in a separate group. **↻ Fetch models** reloads the list. If you save without choosing, the app picks the only chat model (typical for llama.cpp/Ollama) or the newest one and tells you which; change it later on the card. If a provider offers no list, choose **Other…** and type the name. Lists are cached; **↻ Models** on a card refreshes them.
   - **Several models from one service:** press **+ Another model** on a card. The new entry reuses that card's key; give it a name and pick a different model. Each entry can be tested, routed and asked separately.
   - **Change a model later:** use the drop-down on the card; it saves immediately.
   - **Test:** press **Test** on a card to send a one-word prompt.
3. **Use.**
   - **Ask panels** (on every company, team and match result): tick one or more providers, optionally choose a different model for each from its drop-down (for this question only), review and edit the prompt that will be sent, press **Send**. Answers appear side by side with the model used.
   - **Task routing**: send an internal task to a chosen model — match topic/plan, match scoring, team direction summary, company hypotheses. Default is the `.env` model, otherwise the deterministic heuristic.

Privacy: keys are stored in the local database on this PC, never in the browser. A provider tagged **external** receives data only when you press Send or when you route a task to it (routed tasks also run in the daily background jobs). Public data only — do not put confidential company information into prompts.

## 4. Companies

- **Registry**: JPX listed companies + EDINET code list (Status → *Download & load JPX + EDINET lists*, then *Re-apply tracking rules*). Tracking rules are in `data\universe.yaml`.
- **Browse** (Companies): search by name or code, filter by industry, size, signal status; sort by code, name, signals or revenue. Each list card shows the company's website (↗), revenue and headcount (when known), a one-paragraph description and link count. Select a company for **Profile**, **Overview** (evidence mix, problem archetypes, R&D expense by year, best-fitting R-CCS teams), **Signals** (timeline with grade, source link and snippet), **History & checks**.
- **Profile** (the company card). Press **Refresh info** to collect, from public sources, in one go (about 10-30 s):
  - **Links**: official site, investor relations, sustainability, R&D / technology, news & press, careers, company info, Wikipedia, Wikidata, plus market and registry pages (JPX, Yahoo! Finance Japan, Kabutan, Google Finance, gBizINFO, National Tax Agency). Chips marked **?** were found by a heuristic (web search, a Wikipedia external link, a URL pattern) - check before relying on them; **✕** removes a link and a refresh will not bring it back; **Add link** stores your own.
  - **About**: a description with its source (Wikipedia text is CC BY-SA 4.0 and is shown with a link to the article; also the site's own meta description and the gBizINFO business summary).
  - **Facts**: founded, employees, capital, headquarters, representative, patent count.
  - **Financials**: revenue, operating income, net income, total assets, R&D expense and employees per fiscal year (consolidated, from EDINET securities reports; five fiscal years per filing) and a monthly .
  - **Public R&D funding and patents** (needs the gBizINFO token) and **Recent news** (Google News headlines and links only).
  - **Last refresh by source**: what each source returned (ok / none / skipped / error) and why.
- **Where the data comes from**: gBizINFO API (free token) · Wikidata (by TSE ticker) · Wikipedia · the company's own website (robots.txt respected; only public hosts are contacted; at most 1.5 MB read) · your web-search provider (optional; budgeted like the need search) · Google News RSS with Bing News RSS as fallback · EDINET. Nothing is scraped from login-protected or paywalled pages, and no article text is stored.
- **Financials need EDINET**: set the EDINET key, then Companies → *Data tools* → **Backfill financials (12 months)** (scans the daily filing lists, about 5 minutes, runs in the background; or `docker compose exec api python -m bridge.cli edinet-backfill --months 12`). After that the daily job keeps them current. The same pass also stores the R&D and issues text as company signals.
- **Daily enrichment**: the worker enriches `ENRICH_PER_DAY` (default 40) tracked companies per day, least recently enriched first and larger companies first, re-checking profiles every 30 days and news every 7 days. All three numbers are in Settings → Schedule. Raise the daily number to cover the whole tracked universe faster (each company costs about 10 requests to public sites). *Data tools → Enrich now* or `rccs enrich` starts a cycle immediately.
- **Evidence grades**: A direct inquiry or meeting · B company's own stated challenge (IR) · C indirect (R&D direction, patents, publications) · D web/news/manual · E synthesized hypothesis. **E is never evidence.** Real evidence always outranks E in Prospects.
- **Prospects** ranks tracked companies by capability fit (45 %), evidence strength (35 %) and R&D scale (20 %).
- A company becomes interesting only when it has real signals: set the EDINET key, run discovery (Status → *Run discovery cycle*), or let the worker do it daily.

## 5. Research teams and assets

- **Overview**: counts, current research direction (archetype weights from the last 24 months), publications per year, attribution confidence.
- **Assets**: the team's capability cards. Cards are *draft* until the PI approves them (**Approve**); **Edit** changes a card and returns it to draft. Never edit approved claims without the PI.
- **Publications**: every harvested item with source, venue and confidence. Filter by year, source, confidence.
- **Proposals**: card updates suggested from new publications. Nothing changes without **Accept** or **Reject** by a named person.
- **Sources**: the pages and author ids used. **Confirm** an auto-resolved author id once you have checked it. Add ids manually (`s2_author`, `openalex_author`, `orcid`, `scholar_user`, `alias`).
- **Refresh from public sources** shows what each source did (new items, errors, notes such as "no dblp_pid configured").

Confidence: *high* = confirmed author or RIKEN affiliation in the record; *medium* = single plausible namesake or merged from several sources; *low* = name match only.

## 6. Search, periodic updates and matchmaking (new in v0.5)

### The whole centre
All 7 divisions and 43 teams and units of R-CCS are registered (`data\org.yaml`: one line per team or unit with leader, English name, page address). The eight teams with curated capability cards keep them. Every other team gets a **draft card built only from what its own R-CCS page says** (keywords and research summary); TRL, demonstrated scale and constraints are unknown and listed under *Needs PI input*. Draft cards are marked *draft from page* in the team list, never count as approved, and are never overwritten once a PI has approved or edited them. Japanese names are blank until you add them in `data\org.yaml` (`name_ja`). The "Other Teams and Units" and "Past" pages of the R-CCS site are not covered yet.

### Search
Type in the box at the top (or open **Search**). It searches teams and units, capability cards, harvested papers, companies, needs and company news, in English and Japanese. Words match as prefixes (`quant` finds *quantum*), Japanese is matched by pairs of characters (`気候` finds `気候モデル`), all words must appear; if no item contains them all, items with any word are shown and the page says so. The kind buttons narrow the search. Every hit shows **when that item was last updated**. CLI: `rccs` folder → `docker compose exec api python -m bridge.cli search "tensor network"`.

### Periodic updates (worker)
The worker runs these jobs by itself; **Status → Periodic updates** shows each one's last run time, result and next due time, lets you change the interval, disable it or **Run now**:

| Job | Default | What it does |
|---|---|---|
| teams | every 1 h | A few teams per slice: team page (first run reads all pages once), then arXiv, Semantic Scholar, Crossref, OpenAlex, DBLP. The stalest teams go first; pages are re-read every 7 days, other sources every 14 days. |
| companies | every 6 h | Company links, profile, financial reference data and news for the least recently updated tracked companies. |
| news | every 6 h | R-CCS news, press releases and Fugaku research highlights: reads the two public lists and up to 15 new entry pages per run (one page per 5 s), links entries to teams, caches each entry's own picture. |
| discovery | every 6 h | Company need discovery (EDINET text, OpenAlex, web search). |
| edinet | every 24 h | New EDINET filings (needs the key). |
| universe | every 30 days | JPX and EDINET company lists. |
| match_light / match_deep | every 24 h / every 15 min | Matchmaking, see below. The deep-dive interval is chosen in Settings → Matchmaking. |
| media | every 1 h | Pictures: the R-CCS home-page banners and logo, each team principal's portrait, company logos (see *Pictures* below). |
| reindex | every 1 h | Rebuilds the search index of whatever changed. |

Team and company cards show **updated … ago** (hover for the exact time); the team page lists the time of every source under *Sources → Per-source status*.

### Not getting banned: rate limits
Every request to an outside service passes a shared gate: a minimum gap between requests per host, a daily cap per host, and an automatic back-off after *429 / 503* (it honours the service's Retry-After, then waits 2, 4, 8 … minutes, up to 6 hours). Examples: arXiv one request per 3.2 s (400 a day), RIKEN pages one per 5 s (600 a day), Google/Bing news one per 15 s (150 a day), company websites one per 6 s. A job that reaches a cap or a back-off stops, is shown as **waiting**, and the affected items are retried within hours, not after their full re-check period. **Status → External services** shows today's use of every host and any back-off. Adjust a host in `data\ratelimits.yaml` (`hosts: {example.com: {min_interval: 10, daily: 100}}`), then `rccs restart`; the switch *Rate-limit external services* is in Settings → Schedule and should stay on.

### Matchmaking: teams and units × companies
- **Light pass** (daily, no AI, no network, seconds): every company that has real signals is scored against every team and unit: how much of the company's need profile the team's cards cover, text similarity, scaled by the strength of the company's best evidence. The best 5 teams per company are kept.
- **Deep-dive** (wakes every 15 minutes, at most **8 an hour**): a pair at or above the promising threshold (default 0.35 of 1) that shares at least one problem archetype automatically gets the full match: the AI model you routed to the match tasks (heuristic if none is configured, upgraded automatically later), with proposed topic, quadrant and priority. Each wake-up starts at most its share of the hourly budget (8 an hour with a 15-minute wake-up = 2 per wake-up); the budget is a rolling hour, so a manual *Deep-dive only* counts against it too. Order of work: pairs never dug, then pairs whose inputs changed, then failed ones, then heuristic digs now upgradable to AI, then pairs older than the refresh interval.
- **Redundant pairs are skipped for 14 days.** A pair already dug whose inputs have not changed *significantly* is not dug again until 14 days have passed. "Significant" means: the **team** gained, lost, retitled, re-summarised, re-graded or had approved a capability card, or an archetype of weight 0.3 or more appeared or disappeared; the **company** got a different set among its 8 strongest signals (a new strong signal, a dropped or re-graded one; stray weak signals do not count). A significant change re-opens the pair at once, but never more often than every 6 hours (so a pair whose inputs keep flipping does not eat the budget). Re-harvesting a page or a refreshed timestamp is not a change. Pairs dug before v0.5.3 take today's inputs as their baseline and are not re-dug for it. The Matchmaking tab shows the queue ("n waiting · n redundant").
- **Every one of these numbers is in Settings → Matchmaking**: *Deep-dive job runs every* (15 min, 30 min, 1 h, 2 h, 3 h, 6 h, 12 h, 24 h), *AI deep-dives per hour* (0 pauses them), *Skip an unchanged pair for (days)* (14), *Retry a failed deep-dive after (hours)* (6), *Re-dig a changed pair at most every (hours)* (6), *Company change counts when it touches its N strongest signals* (8), *Team change counts for archetype weights from* (0.3), plus the promising threshold and the teams kept per company. The interval box on Status → Periodic updates for this job writes the same setting (it takes the nearest menu entry).
- The **Matchmaking** tab shows when the last light pass and deep-dive ran, the promising pairs, and each pair's own times. Star, mark *seen* or *dismiss* a pair: that is the human gate. The same pairs appear in each team's *Matchmaking* tab and each company's *Matching teams* tab.
- Nothing here contacts a company or a PI. Scores, the threshold and the budget (Settings → Matchmaking) are placeholders until calibrated with replay evidence. Draft-only teams match on page text alone, so treat those pairs as weaker leads.
- Matchmaking needs companies with **real** signals, which come from the EDINET key (Settings → Company sources) and the company discovery jobs. Until then the tab says no matches yet.

### Shortcuts and on-demand matching (new in v0.5.4, photo gallery in v0.5.5)
- **AI match now** on every pair in the Matchmaking tab runs the full match for that one pair immediately with the AI model routed to the match tasks (heuristic if none is configured). It ignores the 14-day skip and the hourly budget because a person asked for it, but it is counted in "dives this hour". It runs as a background job with a **progress bar** under the row (step, the AI model working on it, seconds elapsed, time left for the step); with an external model such as Claude it takes about 20 seconds, a local model can take minutes. The row refreshes with quadrant, priority, team rank and topic when it ends. **Open full match** shows the stored ranking, composition and proposal.
- **Re-score company** re-runs the light pass for that company (instant, no AI). **AI match company's top 5** runs the full match on its best five pairs in the background. The same buttons (*AI match best pairs*, *Re-score*) sit under the header of every team and every company page.
- Each pair row has links: team, company, the need it was matched on (opens the Match tab with it), the team's news, the R-CCS team page, the company site, the Fugaku results navigator and the principal's Scholar search. Team and company pages have a **Shortcuts** card with more (dblp, Kabutan, Yahoo! Finance JP, news search, mentions on the R-CCS site, and the latest R-CCS news about the team).
- The **Quick actions** bar (Match and Matchmaking tabs) runs matching now and links to the Fugaku results navigator, major achievements, research highlights, the HPCI publications database, R-CCS press releases and the photo gallery.
- **Fugaku results (AI)** is R-CCS's *Supercomputer Report Navigator*, the generative-AI (RAG) service for exploring research outcomes on Fugaku and other Japanese supercomputers. It documents no query parameters, so the link opens its front page and the team and principal name is copied to your clipboard to paste into it. Research without a press release is in the HPCI publications database.
- **R-CCS news tab**: news, press releases and Fugaku research highlights collected from the public R-CCS lists, each linked to the teams, principals and members it names, with the entry's own picture where it has one. Filter by text, team or kind; *Update now* starts a collection run (Settings → Schedule: switch it off, entry pages per run, years of archive followed). The pictures belong to RIKEN, and R-CCS asks for permission before photos are used or reproduced: they are cached for display inside this tool only, so link to the entry rather than copying the picture. Search also covers these entries ("R-CCS news"). Most R-CCS news pages carry no picture of their own (only the generic site logo, which is ignored), so entries without a thumbnail are normal. The **R-CCS photo gallery** strip (News tab and front page) shows photographs from the gallery page, refreshed weekly by the *media* job; each links to the gallery.

### Progress bars and the activity panel (v0.5.8)
- Every background action has a progress bar: the **AI match** buttons (inline, under the row or the Shortcuts card), and a panel in the **bottom-left corner** ("Running in the background: n") that lists *everything* running in the web service **and in the worker**: the 15-minute AI deep-dive (pair 3 of 8, the model working on it), the light pass, news and picture runs, team and company updates, discovery, EDINET, the search index. Finished actions stay for 90 seconds with their result or error; click the header to fold the panel, *dismiss* to remove a line.
- The bar fills at the speed the step usually takes (the system learns the typical duration of each AI step) and waits at 97% until the step really ends; "taking longer than usual…" appears when it overruns; "no sign of life for N min" means nothing has reported for 10 minutes (an AI call ends by itself at its time-out: 3 minutes for external providers, 10 for a local model).
- The header chip now names the model that really does the matching. If the match tasks are routed to Claude in the *AI models* tab it reads **AI matching: Anthropic Claude · <model>**; before 0.5.8 it always showed the .env (local) model even when Claude was selected, which was only a wrong label. Hover for the model of every task.
- If an AI model answers in a wrong shape (missing fields, not JSON) the match no longer fails: that step falls back to the heuristic and the row says so in its warning.

### Pictures
The front page (**Match** tab) has a banner with the live R-CCS home-page pictures, a few figures, the best matches drawn as a network (teams with their principal's portrait on the left, companies with their logo on the right; line width is the score, blue lines have an AI deep-dive; click a node to open it) and a mosaic of the divisions with their principals. Portraits and logos also appear in the team and company lists and pages and on the matchmaking cards; the team page shows its research figure under *Overview*.
- Pictures are **not hot-linked**. The hourly *media* job reads the page a picture lives on (R-CCS team pages, company home pages, the R-CCS home page, one request per host gap as always), downloads each picture once (robots.txt honoured, public hosts only, 700 kB cap, content checked to be a real image) and keeps it in the database. Until a picture is there the coloured initial is shown. The banner list is refreshed from the live home page weekly; `data\media_seed.yaml` holds the starting list.
- What R-CCS team pages offer is the **team principal's portrait** and one research figure; members are listed as text only, so there are no member photos to show. Company logos are taken from the company's own home page (a logo image, else the touch icon, the share image or the favicon), so quality varies; a company without a known official site gets no logo until enrichment finds one.
- The pictures belong to RIKEN and the companies; they are shown inside this tool only and are never sent anywhere. Switch the whole thing off with Settings → Schedule → *Fetch pictures*; the per-slice counts are there too. **Status → Periodic updates → media** shows the last run; `rccs harvest` is not needed.

## 7. Matching

Match → choose a need (or write one) → **Run match**. You get the detected problem archetypes, a proposed R&D topic, composition of teams, plan, scores S/I/F/St and ranked teams. Rate each team 0–3 (this feeds evaluation). **Ask other models** gives second opinions. A company's *Match latest signal* button jumps here.

## 8. Files and data

| Path | Purpose |
|---|---|
| `.env` | Settings that need a restart (port, default LLM). Never overwritten by updates. |
| `data\*.yaml` | Teams and units (`org.yaml`), capability cards, archetypes, tracking rules, search queries, rate limits (`ratelimits.yaml`). Safe to edit; `rccs restart` to reload. `rccs update` backs them up to `data\_backup\<time>`. |
| Docker volume `bridge-data` | The database (and saved keys). Use `rccs backup` before big changes. |
| `docs\MANUAL.md` | This manual (also shown in the Manual tab). |

## 9. Troubleshooting

| Symptom | Fix |
|---|---|
| `rccs` says Docker is not running | Start Docker Desktop, wait for the whale icon to settle, retry. |
| Page does not load | `rccs status`, then `rccs logs`. Port in use: set `BRIDGE_PORT` in `.env`, `rccs restart`. |
| Team refresh finds nothing | Read the result table under the button. *Not yet confirmed* is normal; *429* means rate limit (set a Semantic Scholar key, retry later). |
| Test shows `HTTP 401/403` | The key was rejected: re-copy it; check it is the API key, not a password. |
| AI provider `HTTP 404` | Wrong model name or base URL: press **↻ Fetch models** and choose from the list. |
| Model drop-down says *Could not list models* | The key or URL is wrong, or the provider has no list endpoint. Check the message under the drop-down; choose **Other…** to type a name. |
| Local LLM unreachable | Use `http://host.docker.internal:<port>/v1`; start llama-server with `--host 0.0.0.0`. |
| Status shows a job as *waiting* | A service's daily cap or back-off was reached; nothing is wrong. It resumes by itself (see External services for the time). |
| No pictures yet | They arrive over the first few hours (10 team pages, 6 company pages, 20 downloads per hour). Press *Run now* on the *media* job in Status; a *waiting* result means a host cap or back-off, nothing is wrong. |
| Matchmaking tab is empty | No company has real signals yet: set the EDINET key, run *Backfill financials* / discovery, then `rccs match`. |
| Companies tab is empty | Status → *Download & load JPX + EDINET lists*. |

## 10. What changed

### v0.5.10
- **Fix**: after a dozen actions the progress bars froze or showed only a sliding animation without text. Every click had started another polling loop in the browser, and the loops used up the browser's connections. There is now one poller for the whole page; all bars (floating and embedded) are fed from it, once a second while something runs, every 6 s otherwise.
- **Fix**: a job could be asked about before it was recorded ("no such activity"); it is now recorded before it starts.
- **AI match on a company without data** (for example 東亜道路工業, which has only an industry hypothesis): *AI match best pairs* / *AI match company's top 5* used to finish in zero seconds with nothing. Now the job fetches that company's data first (profile, financial reference, news, industry prior, and OpenAlex / web search when their keys are set), scores it against every team, and AI-matches the best pairs, with progress for each phase. When the company still has no real signal, the match is made on the industry hypothesis, the pair row is tagged **hypothesis only**, and the message says what is missing (OpenAlex key, web-search provider, EDINET key). If not even a hypothesis exists it says so instead of finishing silently.
- Completion messages of the background buttons stay on screen long enough to read.

### v0.5.9
- **Fix**: the **Prospects** tab (and every match) was very slow on a real database: each of the 52 capability cards was re-tagged by regular expressions for every company, so the page took 14 s (50 s with *include hypothesis-only companies*) and looked dead. Tags and keyword patterns are now cached and the capability index is built once: the same page is about 30 times faster, and so are AI matches and the light matchmaking pass.
- **Fix**: finished progress bars kept sliding (the "unknown length" animation was not switched off when a run ended). A finished bar now stops at 100% (green) and leaves the floating panel after 4 seconds (errors after 25 s, or *dismiss*); embedded bars disappear 5 seconds after the run (errors after 20 s).

### v0.5.8
- **Progress bars for all background work**: new `activity` board shared by the web service and the worker; `GET /api/activity` and `/api/activity/{id}`; bottom-left panel plus inline bars for the AI match buttons. Background runs (top 5, best pairs, deep-dive cycle, news, pictures, teams, companies...) show pair/company counts and the current step.
- **AI match is now a background job** (`POST /api/matchmaking/pair/ai` returns at once with an id; `sync: true` keeps the old wait). Before, the browser held one request open for the whole run with no feedback.
- **Fix**: the header chip and match records named the .env (local) model although the match tasks were routed to Claude. `llm.describe(task)` now names the routed provider and model everywhere; each stored match records which models wrote the plan and the scores (`llm_used`).
- **Fix**: a model that returned JSON of the wrong shape made the whole match fail (HTTP 500 on the button); it now degrades to the heuristic with a warning.
- **Fix**: the "top 5 / best pairs" buttons refreshed the list after a fixed minute (before the run ended) and the team/company versions gave no completion signal; they now follow the job and report "AI matched n of m pairs".
- Browser requests give up with a clear message after 3 minutes instead of hanging.
- Measured on your system: one AI match takes about 20 s with Claude (plan 15-17 s, scoring 4 s); the 15-minute deep-dive of 16 pairs took 345 s.

### v0.5.7
- **Fix**: AI match / star / seen / dismiss on a pair row inside a company or team page no longer jumps back to the first tab: only that row is refreshed in place (the page, tab and scroll stay).
- **Fix**: buttons and link chips were unreadable in dark mode (light chip background with light text, white text on the light-blue primary button); all buttons now take the theme's text colour.

### v0.5.6
- Photo gallery: the gallery's own small thumbnails (RIKYU, ROQUO, …) are preferred, so pictures fit the 700 kB limit; up to 16 photographs.

### v0.5.5
- **R-CCS photo gallery** photographs cached by the media job (weekly) and shown as a strip on the News tab and front page, always beside a link to the gallery and the usage notice.

### v0.5.4
- **AI match now** button per pair (forced, immediate, with the AI model), plus *Re-score company*, *AI match company's top 5*, and the same actions on team and company pages; API `POST /api/matchmaking/pair/ai` and `/api/matchmaking/for`.
- **Shortcut links everywhere**: pair rows, team and company pages, Quick actions bar, links to the Fugaku results navigator (RAG), major achievements, research highlights, HPCI publications database, press releases, photo gallery.
- **R-CCS news tab** and worker job *news* (every 6 h): news, press releases and Fugaku research highlights linked to teams; entry pictures cached; also searchable. New settings `NEWS_FETCH`, `NEWS_PER_CYCLE`, `NEWS_ARCHIVE_YEARS`.

### v0.5.3
- **Deep-dive matcher far more frequent**: wakes every 15 minutes (selectable in Settings), up to 8 AI deep-dives per rolling hour (was 8 a day, every 3 h).
- **Redundancy skip**: a dug pair whose team cards and company signals have not changed significantly is skipped for 14 days; a significant change of either side re-opens it at once (fingerprints stored per pair). Queue shown on the Matchmaking tab.
- **All deep-dive numbers are settings**: interval, hourly budget, skip days, retry hours, change gap, change sensitivity (Settings → Matchmaking). `MATCH_DEEP_PER_DAY` is replaced by `MATCH_DEEP_PER_HOUR`.
- **Front page**: new banner (lattice artwork, live figures, R-CCS home-page slideshow), best-match network, organisation mosaic.
- **Pictures**: team principal portraits and research figures from team pages, company logos from company home pages, R-CCS banners and logo; fetched by the new hourly *media* job, cached in the database, shown across the UI (new settings under Schedule). Members are text-only on R-CCS pages, so only principals have portraits.

### v0.5.2
- A periodic job that was running when the worker restarted (for example during `rccs update`) is now marked *interrupted* and re-run at once, instead of showing *running* and being skipped for an hour.

### v0.5.1
- Diagnostics for the periodic jobs: every job now logs its start and end in `rccs logs`, any kind of failure is recorded in Status → Periodic updates (a job can no longer be left showing *running* without a reason), and the worker writes a stack dump every 30 minutes. Added after the first live run of v0.5.0 read only one team page before the *teams* job stopped without a recorded reason; if it happens again, send me the output of `rccs logs`.

### v0.5.0
- **Whole centre**: all 7 divisions and 43 teams/units of R-CCS registered, with draft cards from their own pages for PI review (organisation read from the R-CCS website on 2026-12-03; verify before relying on leader names).
- **Search** over teams, cards, papers, companies, needs and news (English and Japanese) with update times.
- **Periodic updates** by a persistent scheduler, with update timestamps everywhere and per-host rate limits, daily caps and back-off.
- **Matchmaking** of teams/units with companies: daily light pass, automatic AI deep-dive of promising pairs, timestamps, review states.
- New commands `rccs match`, `rccs schedule`; new Settings groups *Matchmaking* and rate-limit options.
- Not yet verified live: the new page-derived cards and rate-limit values against the real services; weights and the promising threshold are uncalibrated.

### v0.4.8
- Company **capital** was shown 1,000,000 times too small (the EDINET code list is in millions of yen). Fixed at load and for existing rows (Toyota now ¥635 bn).
- X / LinkedIn links from Wikidata are gone: Wikidata lists many accounts per company (including regional subsidiaries) and the first one is not reliably the group's. Add the right one yourself with *Add link* if you want it.

### v0.4.7
- Refreshing a company now removes links that Wikidata, Wikipedia, the official site or gBizINFO no longer report (for example the wrong X / LinkedIn accounts v0.4.5 stored for Toyota). Links you added or removed yourself are never touched.
- Live check on Toyota and Hitachi: Wikidata, Wikipedia, official-site links and 20 news headlines work; Toyota's site only exposes two sections to a plain page reader (its menu is JavaScript), so add the IR page with *Add link* or set a web-search provider, which finds IR and R&D pages on the company's own domain.

### v0.4.6
- Fixes after the first live run on Toyota: Wikidata, Wikipedia and the official-site reader work. News: Google News answered `429` from inside Docker, so Bing News RSS is now the automatic fallback (its redirect links are unwrapped to the article address). Share prices were dropped: the only keyless source (Stooq) puts a JavaScript browser check in front of its downloads and I do not work around bot checks; the Yahoo! Finance Japan, Kabutan and JPX links on each card cover prices.
- The official-site reader no longer takes news-ticker headlines as link labels, and for sites that hide their menus in JavaScript it tries the usual section addresses (`/ir/`, `/rd/`, `/recruit/`, `/company/`) - hits are marked **?** because they are guesses. robots.txt is read once per host, not once per page.
- Wikidata X / LinkedIn links are shown only when Wikidata lists exactly one account (Toyota lists many, and the first one was a regional subsidiary). Employees on the card now come from the latest EDINET filing when there is one.

### v0.4.5
- **Company card enrichment.** New *Profile* tab with links (official site, IR, sustainability, R&D, newsroom, careers, Wikipedia, market and registry pages), description, facts, five-year financial charts, public subsidies and patents, news headlines and a per-source refresh report. Company list cards now show website, revenue, headcount and a description; sort by revenue.
- New sources: gBizINFO (token), Wikidata, Wikipedia, official-site link discovery, optional web search, Google / Bing News RSS, EDINET financial statements (collected from the same filings as the R&D text; use *Backfill financials* once).
- New Settings: gBizINFO token (with Test), companies enriched per day, profile and news re-check intervals. New commands: `rccs enrich`; CLI `enrich [company] [--sources ...]`, `edinet-backfill --months N`. `rccs harvest` now also starts enrichment.
- Not yet verified against the live services: the gBizINFO field names and the EDINET financial element names are implemented from the published specifications and tested on fixtures. If a source shows *error* or *none* in *Last refresh by source*, send me that line and I will adjust the parser.

### v0.4.4
- A provider whose address is `api.anthropic.com` is always treated as Anthropic (its own protocol), even if it was registered as "OpenAI-compatible"; that mix-up gave `HTTP 404` on Test and on the model list. Existing entries are corrected automatically.
- If the saved model name is not in the provider's list (for example `Sonnet`; Anthropic needs the full id such as `claude-sonnet-…`), the card says so and you pick the right one from the drop-down.

### v0.4.3
- Settings → **Test** now tests the key that is in the box, saved or not (before, it only tested the saved key and answered "no key set" if you pressed Test before Save). After a good test of an unsaved key a **save it** link appears. Saving is still the **Save <group>** button at the bottom of each group.

### v0.4.2
- `rccs path` (or double-click `rccs-path.bat`) makes the `rccs` command work from any folder and any terminal; run it once, then open a new terminal.
- `rccs update` now runs from a temporary copy of the script, so replacing `rccs.bat` during an update can no longer derail it.
- The worker no longer shows "unhealthy" in `rccs status` (it has no web server; the check belonged to the API).
- If you have more than one `rccs-bridge` folder (for example an old `C:\rccs-bridge`), use only one: all copies share the same Docker project and database volume.

### v0.4.1
- Model drop-downs: the model of every AI provider is chosen from the list the provider itself publishes (names, context size, release date, price, description); fetched automatically when you register, cached, refreshable.
- Automatic model choice when you save without one; **+ Another model** registers a second model of the same service with the same key; per-question model choice in Ask panels.
- Fixes: tabs now refresh after Save/Delete/Enable (the view stayed stale when the address did not change); a loading message could shift the page so that the first click on Save was lost.

### v0.4.0

- Settings tab: keys and collector options editable in the browser, tested, applied without restart.
- AI models tab: register several providers by API key, test, list models, ask many at once, route internal tasks.
- New browsing UI for companies (filters, evidence mix, archetypes, R&D, best-fitting teams, signal timeline) and teams (overview, assets, publications, proposals, sources).
- `rccs` one-command refresh/restart/update/harvest/backup scripts; this manual.
- Fixes: team refresh no longer empty (arXiv full-name search, Semantic Scholar, Crossref); race between API and worker on shared papers.

Known limits: Google Scholar and DBLP are not available for automatic collection; real company signals need an EDINET key; the 11 R-CCS teams not yet registered have no cards; capability cards remain drafts until approved by their PIs.
