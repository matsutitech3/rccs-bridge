# AGENTS.md: R-CCS Bridge strawman

Purpose: match R-CCS research assets (capability cards) to industry needs and propose PoC plans. Read README.md first.

## Rules (non-negotiable)
* No tool or code path may send email/messages or contact a company. Every external-facing output ends at a human gate.
* Capability cards are claims until a PI approves them. Never set `status='approved'` except through `store.approve()` with a named human approver.
* Never invent facts, scale numbers or collaborators in cards or plans. Unknown values go in `needs_pi_input`.
* Public data only in this prototype. Do not add confidential-data handling without a design review.
* Keep heuristic mode fully functional without network or API keys; LLM steps must fail soft with a warning.

## Layout
`bridge/store.py` seeding + CRUD · `matcher.py` retrieval/composition/scoring/plan · `llm.py` provider adapter · `archetypes.py` tagging ·
`collectors/` arXiv, EDINET · `mcp_core.py` hand-written MCP (JSON-RPC) · `api.py` FastAPI + UI (`static/index.html`) · `replay.py` evaluation · `worker.py` scheduler.

## Workflow
`python -m pytest -q` must stay green (tests set their own temp DB). Add a test with every behaviour change. Seeds in `data/` are upserted only
when absent; use `bridge seed --force` to overwrite. Dependencies are pinned in `requirements.txt`; each must have a linux/aarch64 wheel (target: Windows 11 on Arm).
Weights and thresholds in `matcher.py`/`config.py` are placeholders: change them only with replay evidence.

## v0.3 additions
* `bridge/universe.py` (JPX + EDINET registry, tracking), `bridge/discovery.py` (budgeted discovery, snapshots, prospects), `bridge/collectors/{edinet,openalex,websearch,prior}.py` (company signals), `bridge/teamintel.py` + `bridge/collectors/{teampages,scholarly,arxiv}.py` (team research).
* Invariants: `needs` and `evidence` rows are immutable observations; synthesized kinds (`prior`, `llm_hypothesis`, `synthetic`) are always `synthetic=1`, grade E; never scrape Google Scholar; never auto-edit an approved capability card (use `card_proposals` + `teamintel.decide`); no code path may send a message to a company or person.
* Live network collectors are untested in the build sandbox; keep parsers fixture-tested.

## v0.4 additions and release rules
* Model lists: `aiproviders.parse_models/fetch_models/models/models_draft/autofill_model` normalise each provider's list endpoint; cached in `settings` as `ai_models.<id>`; the UI never hard-codes model names. Layout rule: anything that loads asynchronously beside a button must not change the page height (a shifted Save button swallows the click).
* `bridge/settings.py` (UI-editable keys/options in the `settings` table, applied to `config` without restart; worker re-applies each loop; secrets never returned by the API), `bridge/aiproviders.py` (registry of OpenAI-compatible/Anthropic providers, `ask()` in parallel, task routing via `llm.chat_json(..., task=...)`), UI split into `bridge/static/{core,views-a,views-b,views-c}.js` + `app.css` (no innerHTML; build DOM with `h()`).
* Invariants: API keys are write-only through the API; nothing is sent to an external provider except on an explicit user action or a task the user routed to it; routed-task failures fall back to the heuristic with a warning; `external` is derived from the host, never trusted from the client.
* **Every revision must ship a manual.** Update `docs/MANUAL.md` (served at `/api/manual` and in the Manual tab), copy it to `docs/manuals/MANUAL-v<version>.md`, keep the `rccs.bat` / `rccs.sh` one-command interface (`refresh|restart|update|harvest|status|logs|backup|stop`) working, bump `bridge/__version__` and the image tag in `docker-compose.yml`, and send the manual with the package.

- Company enrichment sources must be fixture-tested, record their origin per fact/link, never store third-party article text, and never fetch a URL without `companyintel.safe_get` (public-host check + robots.txt + size cap).

## v0.5 additions
* `bridge/org.py` + `data/org.yaml` (7 divisions, 43 teams/units; seeded by `store.seed`), `teampages.draft_card` (page-derived DRAFT cards, `origin='page_auto'`, only for teams without curated cards, never over approved cards), `bridge/netpolicy.py`, `bridge/search.py` (FTS5, per-kind signature reindex), `bridge/scheduler.py` (persistent `schedule` table; worker only calls `tick()`), `bridge/matchmaker.py` (`pair_scores`, `match_runs`).
* Invariants: every collector builds its client with `netpolicy.Client` (per-host gap, daily cap, 429/503 back-off, shared via the `host_limits` table); a `RateLimited` failure must not mark an item as checked for its full period (use `netpolicy.retry_stamp`); new external hosts get a line in `netpolicy.DEFAULTS`. Matchmaking never contacts anyone; `review` is the human gate; deep-dives respect the rolling `MATCH_DEEP_PER_HOUR` budget and skip pairs whose fingerprints (team cards, company top signals) are unchanged for `MATCH_DEEP_RECHECK_DAYS`; every threshold lives in `settings.FIELDS`. `rccs approve-all` skips `page_auto` cards. Search/matchmaking weights are placeholders pending replay calibration.


## v0.5.3 additions
* `bridge/media.py` (+ `data/media_seed.yaml`, tables `media`, `media_checks`, job `media`): pictures are never hot-linked; addresses come from pages the collectors already read, images are downloaded once with `public_http_url` + `robots_ok` + size cap + magic-byte sniffing, served at `/api/media/{kind}/{id}/{role}` with `sandbox` CSP. The UI falls back to initials. SVG with scripts is rejected.
* `pair_scores.deep_fp` fingerprints: change detection must ignore timestamps; any new numeric threshold in matchmaking must be a `settings.FIELDS` entry.

## v0.5.4 additions
* `bridge/newsroom.py` (tables `rccs_news`, `rccs_news_teams`, job `news`, search kind `press`, media kind `news`): reads the public R-CCS news and Fugaku research-highlight lists through `safe_get` + `netpolicy.Client`, links entries to teams by name/principal/member, caches each entry's own picture. R-CCS photos may not be reused without RIKEN's permission: show them only inside the tool and always link to the source.
* `bridge/links.py`: pure URL building for shortcut links (Fugaku results navigator, achievements, highlights, HPCI DB, Scholar, dblp...). Never fetched.
* `matchmaker.deep_pair` / `run_for`: on-demand, human-triggered matching (ignores redundancy skip and hourly budget, but is recorded in `match_runs`). Still contacts nobody.
* `bridge/static/views-f.js` wraps `showTeam`, `showCompany`, `VIEWS.match` and `VIEWS.matchmaking` to add the shortcut cards and the Quick actions bar.

## v0.5.8 additions
* `bridge/activity.py` (tables `activity`, `step_stats`): the shared progress board. Use `with activity.track(id, label):` for long work and `activity.report(step, done=, total=, pct=, pct_to=, expected_s=, model=)` anywhere beneath it (no-op outside a tracked job); `activity.slot(lo, hi, prefix)` squeezes one item's percentages into its share of a multi-item bar. `jobs.start(name, fn, label=)` and `scheduler.run_job` track automatically (scheduler ids are `job:<name>`). New background loops must report per item. Process roles (`activity.ROLE`) keep a restart of one process from failing the other's rows.
* `llm.describe(task)` is the only source for "which model runs this": the UI chip, progress bars and stored matches use it. Never print `config.LLM_MODEL` as the matching model.
* AI-step failures (`matcher.SOFT`) always degrade to heuristic with a warning; buttons that start long work go through a tracked job and `watchActivity()` (views-g.js), never a long synchronous request.

## v0.5.9 additions
* Per-card archetype weights and keyword patterns are cached (`matcher._cap_weights_cached`, `archetypes._compiled`, `matcher._bm25_for`); never re-tag capability cards inside a per-company loop. Any new page that loops over all companies needs a timing test with a few hundred companies.
* Progress bars: the sliding (indeterminate) animation is only for `state=running` without a total/expected time.

## v0.5.10 additions
* One UI poller (`views-g.js` `ACT`): never start a polling loop per action; subscribe with `watchActivity()`. `jobs.start` creates the activity row before the thread starts. `matchmaker.run_for` deep on a company with no pairs fetches its data (`discovery.fetch_company`), then `light(..., hypotheses=True)` (only for a company asked about by name; scheduled passes never use synthetic needs) and labels the pair `hypothesis_only`.
