# R-CCS Bridge: strawman v0.3

A runnable first cut of the R-CCS research-asset ↔ industry-need matchmaking system, packaged as two Linux containers
(`api`, `worker`) that run on a Windows 11 Arm PC through Docker (WSL2). Heuristic mode needs **no API key, no GPU and no
internet**; an LLM, arXiv and EDINET are optional add-ons.

## Start (Windows 11 Arm64)

1. Install **Docker Desktop for Windows (Arm64 build)** with the WSL2 backend, or Docker Engine inside a WSL2 distro. Start it.
2. Unzip this folder anywhere, open PowerShell in it, and run:
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\windows\setup.ps1
   ```
   (or by hand: `copy .env.example .env` then `docker compose up -d --build`)
3. Open <http://127.0.0.1:8080>. Check it end to end with `scripts\windows\smoke.ps1`.

Inside WSL2 the same works with `cp .env.example .env && docker compose up -d --build`.

## What you get

| Piece | Status in v0.3 |
|---|---|
| **S1 atlas**: 17 capability cards for 8 teams (Tsubokura, Wahib, Imamura, Miyoshi, Tomita, Sugita, Sano, Domke), 47 problem archetypes | Real files in `data/`. **All cards are agent-drafted from public sources and flagged `draft`; PIs must approve them** (UI: Capabilities → Approve, or `bridge approve`). TRL values and "demonstrated scale" are assumptions marked `PI to confirm`. |
| **S2 needs**: EDINET R&D-text collector, manual intake (UI form, CSV import, MCP `add_need`), arXiv publications as claims | Code present; **live EDINET/arXiv calls untested** (see below). 12 *synthetic* demo needs are preloaded (grade E, tagged) so the pipeline runs on day one. |
| **Company universe + discovery (new)**: JPX + EDINET registry, tracking rules, EDINET/OpenAlex/web-search/CSV/synthesized channels, dated profiles, prospects ranking | Code + fixture tests; **live downloads/APIs untested** (see below). |
| **Team research intelligence (new)**: team pages, arXiv, OpenAlex, DBLP, Scholar export, merged evidence, direction snapshots, PI-reviewed card proposals | Same status. |
| **S3 matcher**: archetype + BM25 retrieval, team-level fit, greedy multi-team composition, proof-of-concept plan, S/I/F/St scores, feasibility gate, routing quadrant | Deterministic heuristic mode works offline. With an LLM configured, topic/plan/judging come from the model; heuristic scores are kept alongside. |
| **Interfaces**: web UI, REST (`/docs`), MCP (stdio and `POST /mcp`) | Working. |
| **Replay + blind-rating harness** (the go/no-go experiment) | `bridge replay`, `bridge export-rating`. |

Not built yet (by design, deferred to gate G1): attribution-integrity checks (S1.5), job-run verification on Rikyu/Fugaku,
persistent scout agents, engagement ledger, partner access, tournaments, rNPV valuation, three plan variants.

## Daily use

* **Match tab**: choose a need or paste free text (EN/JA) → ranked teams, composition, topic, 6-month PoC plan, scores, quadrant. Rate each team 0–3 ("worth a meeting"); ratings are stored for calibration.
* **Capabilities**: search, approve (records approver and date; editing a card returns it to `draft`). Unapproved cards are discounted ×0.8; approved cards decay by half per 12 months beyond a 12-month window.
* **Needs**: add or search needs. Evidence grade comes from the source (meeting/inquiry A, EDINET/patent C, manual D, synthetic E).
* CLI (inside the container):
  ```powershell
  docker compose exec api python -m bridge.cli stats
  docker compose exec api python -m bridge.cli match "your need text" -k 5
  docker compose exec api python -m bridge.cli approve-all --by "<name>"        # only after PIs have reviewed
  docker compose exec api python -m bridge.cli import-needs /app/data/my_needs.csv   # company,sector,title,text,url,published,grade
  docker compose exec api python -m bridge.cli purge-synthetic                    # then set BRIDGE_LOAD_SYNTHETIC=false in .env
  ```

## Use it from Claude (MCP)

Claude Desktop → Settings → Developer → Edit config, merge `scripts\windows\claude-desktop-mcp.example.json`:
```json
{ "mcpServers": { "rccs-bridge": { "command": "docker",
  "args": ["compose", "-p", "rccs-bridge", "exec", "-T", "api", "python", "-m", "bridge.mcp_stdio"] } } }
```
Tools: `list_teams`, `search_capabilities`, `get_capability`, `search_needs`, `get_need`, `add_need`, `match`, `get_match`.
No tool sends anything externally. (`POST /mcp` serves the same tools over HTTP for other agents on this PC; Claude Desktop remote connectors need HTTPS, so use the stdio config.)

## Optional: LLM, EDINET, arXiv

* **Local model via llama.cpp (OpenAI-compatible API)**: `llama-server` already exposes `/v1/chat/completions`; Bridge talks to it directly. In `.env`:
  ```
  BRIDGE_LLM_PROVIDER=openai
  BRIDGE_LLM_BASE_URL=http://host.docker.internal:8082/v1     # your llama-server port; host.docker.internal = this PC
  BRIDGE_LLM_MODEL=                                           # optional: llama-server ignores the name (Bridge sends "local")
  BRIDGE_LLM_TIMEOUT=600
  # Qwen-style reasoning model? Switch thinking off (needs llama-server --jinja), or raise BRIDGE_LLM_MAX_TOKENS:
  BRIDGE_LLM_EXTRA_BODY={"chat_template_kwargs":{"enable_thinking":false}}
  ```
  Then `docker compose up -d` and check: UI → Status & ingest → **Test LLM connection** (or `docker compose exec api python -m bridge.cli llm-test`). It lists the server's models, runs one tiny completion and, if the container cannot connect, tells you why.
  * If the test cannot connect: start `llama-server` with `--host 0.0.0.0` (a server bound only to 127.0.0.1 can be unreachable from inside Docker, notably with Docker Engine in WSL2) and allow it through the Windows firewall. A server on another machine: use `http://<LAN-IP>:<port>/v1`.
  * `--api-key` on the server → put the same value in `BRIDGE_LLM_API_KEY`.
  * Bridge asks for JSON output (`response_format`) and retries without it if the server rejects it; `<think>…</think>` blocks are stripped before parsing.
  * A matching run makes two sequential calls (topic and plan, then judge). With a single local model the judge is the same model, so judge scores are less independent than the design intends; point `BRIDGE_LLM_JUDGE_MODEL` at a second server/model when you have one.
* **Hosted APIs**: Anthropic: `BRIDGE_LLM_PROVIDER=anthropic`, `BRIDGE_LLM_API_KEY`, `BRIDGE_LLM_MODEL=<model id>`. OpenAI/LiteLLM/vLLM/Ollama: provider `openai`, their base URL and model id. If any model call fails, a match degrades to heuristic mode and shows a warning.
  Bundled Ollama (optional): `docker compose --profile llm up -d`, base URL `http://ollama:11434/v1`; CPU-only here, so slow.
* **EDINET** (annual securities reports): free key in `.env`; the companies come from the registry below. Backfill: `docker compose exec api python -m bridge.cli ingest-edinet --from 2025-06-15 --to 2025-07-05` (March-FYE reports are filed in late June); the worker then pulls new filings daily. Two signals per filing: the company's stated *challenges* (grade B) and its *R&D activities* (grade C) plus R&D expense.
* **JPO / other sources**: export to CSV (`company,sec_code,title,text,url,published,kind`) and use `import-needs`; `sec_code` links the row to the registry.

## Company universe and need discovery (v0.3)

**Where the company names come from.** Not typed by hand: the registry is loaded from (1) the JPX *listed issues* Excel (`data_j.xlsx`: code, name, market segment, 33-sector, TOPIX size class; monthly) and (2) the FSA *EDINET code list* (English name, capital, fiscal year end, address, corporate number; CC BY). They join on the securities code. Load them with UI → Status & ingest → **Download & load JPX + EDINET lists** (or `cli universe-refresh`), or drop the two files into `data/universe/` and `cli universe-load` when the container has no internet access. JPX states that the list is an overview and not guaranteed complete.

**Which companies are mined.** `data/universe.yaml`: market segment (default Prime), 33-sector list (default: sectors where simulation/HPC/AI matters), size class, a cap (default 400, Core30 first), include/exclude codes. `cli universe-track` re-applies it; the Companies tab toggles single companies.

**How needs are found** (`cli discover`, UI button, and the worker once a day; budgeted and round-robin: each cycle takes the least-recently-checked tracked companies):

| Channel | Evidence grade | Needs |
|---|---|---|
| EDINET: company's stated challenges / R&D text / R&D expense | B / C | `EDINET_API_KEY` |
| OpenAlex: the company's recent publications (queried by institution **ID**) | C | `OPENALEX_API_KEY` (free) |
| Web search: public pages about R&D challenges, HPC use, hiring (`data/search_queries.yaml`) | D | `SEARCH_PROVIDER` (Brave, Tavily, Google CSE or your own SearXNG) + key |
| CSV import: patents, published use cases, meeting notes | C-D (A for direct inquiries) | none |
| **Synthesized**: sector prior (`data/sector_priors.yaml`) and optional LLM hypotheses | **E, flagged synthetic** | LLM for hypotheses |

Synthesized items are labelled, count half as evidence in ranking, never make a company a prospect on their own (unless you tick *include hypothesis-only*), and can be purged. Web hits are pointers to public text, not proof of a need. `WEB_FETCH_PAGES=true` fetches page text and honours robots.txt; no code path sends any message to any company.

**Stored over time (SQLite, the same database).** `companies` (registry with provenance), `needs` (immutable observations: kind, grade, date, provenance), `company_checks` (what was checked when), `company_profiles` (a dated snapshot per company of signals, best grade and top archetypes, so you can see a company's profile move), `search_log` (budget). **Prospects** tab / `cli prospects`: companies ranked by capability fit (0.45) + evidence strength (0.35) + R&D scale (0.20); *Match* runs the full proposal for the company's latest signal.

## Team research intelligence (v0.3)

For each team the Bridge keeps its research record and direction current from several sources and merges them (one item per paper per team, deduplicated by normalised title, with the list of sources and a confidence level):

* **Team web page** (`data/team_sources.yaml`, URLs from the R-CCS labs index): a new snapshot is stored only when the page text changes, so the sequence is the team's self-described direction over time. robots.txt honoured. `cli labs-discover` lists the 19 teams on the labs index and flags those not yet registered.
* **arXiv** (full-name phrase queries `au:"Given Family"` from the PI name and aliases; `Surname_I` keys silently return nothing for many authors; confidence low unless the entry carries a RIKEN affiliation), **Semantic Scholar** (no key; author resolved by name, then papers with abstracts), **Crossref** (no key; kept only when the author carries a RIKEN affiliation), **OpenAlex** (by author ID; free key), **DBLP** (by pid; DBLP currently answers automated clients with a bot-check page, so the collector reports that and you should rely on Semantic Scholar/Crossref), **Google Scholar**.
* The *Refresh from public sources* button shows per source what happened (new items, errors, notes such as "no dblp_pid configured" or "author id not yet confirmed"), so an empty result is never silent.
* **Google Scholar is not scraped**: it has no public API and forbids automated access. Researchers already keep their profiles current, so each team (or the operator) exports it from the profile (*Select all → Export → CSV or BibTeX*) and imports it in Teams & research (or `cli import-scholar <team> <file>`). If you hold a SerpAPI key (`SERPAPI_KEY`, paid third party, check its terms) and a `scholar_user` id, the worker can read profiles automatically.
* **Attribution**: auto-resolved OpenAlex authors are `unverified` (medium confidence) until someone presses *Confirm* (then high). Scholar data can contain duplicates and mis-attributions; they are merged, shown with their sources, and never edit anything by themselves.
* **Direction snapshots**: per team, per year, archetype counts over the harvested items, and the last-24-months profile (optional LLM summary).
* **Proposals, not edits**: when recent items point to an archetype that none of the team's cards lists, or a card claims an archetype with no activity for 3 years, the system creates a *proposal*. The PI (or delegate) accepts or rejects it; accepting edits the card and returns it to **draft** for re-approval. Approved cards are never changed silently.
* **In results**: the match output lists each team's most recent harvested items on the need's archetypes (`recent_work`), so a proposal can be checked against current activity. The fit score itself is unchanged until the replay harness shows an activity factor helps.

## Tests

`docker compose exec -T api python -m pytest -q /app/tests` (40 tests: the 19 core ones plus registry loaders, tracking, discovery channels, snapshots, prospects, team harvesting, merging, proposals, REST).

## Verification status of this build

Verified in the build sandbox (Linux x86-64, Python 3.13): all 40 tests; REST and UI rendered in headless Chrome; the MCP server driven by the official MCP Python SDK client; a clean-venv install from `requirements.txt`; `docker compose config` validation.
**Not verified**: `docker build`/`up` (no Docker daemon there), the PowerShell scripts, live calls to EDINET, arXiv, OpenAlex, DBLP, SerpAPI, the search providers, the JPX/EDINET downloads and the R-CCS site (egress blocked; their parsers are tested on fixtures that follow the documented formats, so a real file with a different layout may need a small fix), real LLM calls (a mock OpenAI-compatible server was used). Expect to fix small things on first run and tell me the error text.

## Layout

`bridge/` code · `data/` archetypes, capability cards, synthetic needs, universe/sector-prior/search/team-source configs, replay example · `tests/` · `scripts/windows/` · `AGENTS.md` instructions for coding agents.


## v0.4: operating the system
* **One command**: `rccs` (Windows) or `./rccs.sh` rebuilds and restarts everything and opens the UI. `rccs update <zip>` installs a new version keeping `.env` and your data; `rccs harvest`, `status`, `logs`, `backup`, `stop`. Full manual: `docs/MANUAL.md` (also the **Manual** tab).
* **Settings tab**: API keys (OpenAlex, EDINET, Semantic Scholar, SerpAPI, web search) and collector options, saved in the database, applied immediately, with Test buttons.
* **AI models tab** (v0.4.1: the model is a drop-down filled from each provider's own model list, with automatic choice, "+ Another model" reusing a key, and per-question model choice in Ask panels): register several AI providers by API key (Anthropic, OpenAI, Gemini, Mistral, xAI, DeepSeek, Groq, OpenRouter, local llama.cpp/Ollama, any OpenAI-compatible URL), compare their answers side by side, route internal tasks to them.
* **Browsing UI**: companies (filters, evidence mix, archetypes, R&D, best-fitting teams, signal timeline) and research teams (overview, assets, publications, proposals, sources).

## Company enrichment (v0.4.5)
The company card has a Profile tab fed by `bridge/collectors/companyintel.py` (gBizINFO, Wikidata, Wikipedia, official-site links, optional web search, Google/Bing News RSS) and EDINET financials (`collectors/edinet.extract_financials`). Tables: `company_links`, `company_facts`, `company_news`. Only http(s) URLs are stored or fetched; site fetches use an SSRF guard (public hosts only, redirects re-checked), robots.txt and a size cap.

## Whole centre, search, periodic updates, matchmaking (v0.5)
* **All of R-CCS**: `data/org.yaml` lists 7 divisions and 43 teams/units. Curated cards stay as they are; other teams get a DRAFT card derived from their own page (`origin=page_auto`, needs PI input, never overrides an approved card).
* **Search** (`/api/search`, header box, `bridge.cli search`): SQLite FTS5 over teams, cards, papers, companies, needs and news; English prefixes and Japanese character pairs; hits carry their last-updated time.
* **Scheduler** (`bridge/scheduler.py`, run by the worker): persistent jobs with last run/next due, editable in Status; **rate limits** (`bridge/netpolicy.py`, `data/ratelimits.yaml`): per-host gap, daily cap and 429/503 back-off shared by API and worker.
* **Matchmaking** (`bridge/matchmaker.py`): daily light pass of every real-signal company × every team; promising pairs are deep-dived automatically by the matcher (AI if configured) within a rolling hourly budget (default 8/h, every 15 min; pairs whose inputs did not change significantly are skipped for 14 days); nothing contacts anyone, stars/dismissals are the human gate.
* Commands: `rccs match`, `rccs schedule`. Everything is described in `docs/MANUAL.md`.

* **Pictures** (`bridge/media.py`, hourly `media` job): team principal portraits and figures, company logos, R-CCS banners; fetched under the rate policy, cached in the `media` table, served at `/api/media/...`.

## v0.5.4: shortcuts and the R-CCS newsroom
Every pair has an **AI match now** button (full match for that pair immediately), team/company pages have re-score and AI-match buttons, and links to the Fugaku results navigator, research highlights, HPCI publications and R-CCS news are everywhere. The **R-CCS news** tab collects R-CCS news, press releases and Fugaku research highlights and links them to teams. See docs/MANUAL.md.

## v0.5.8: progress bars
Every background action reports live progress (`/api/activity`, bottom-left panel, inline bars on the AI match buttons); the AI match is a tracked job; the header names the model that really runs the match tasks.
