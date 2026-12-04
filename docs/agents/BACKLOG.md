# Backlog: everything left to finish the project

This is the single, ordered work queue. Every open task of every OpenSpec change appears here as
`` `<change> <task number>` ``; `tests/test_agent_runbooks.py` fails when an open task is missing,
so nothing can be left unmapped. Pick work from here; do not infer work from memory.

How to use it (the loop is in `GOAL_SEEK_PROMPT.md`, the standing instruction in `NEXT_GOAL.md`):

1. Take the first item whose status is **READY** and whose dependencies are done. Items marked
   **LONG** are started in the background first (homelab, `run_in_background`), then the next READY
   item is worked on while they run.
2. An item is finished only when its *Done when* holds with command output you ran. Tick the task in
   its `tasks.md`, record evidence in the change's `design.md`, commit, and update this file's status.
3. **OWNER** items need a decision or a file only the owner can give. Ask once (one short list), do
   everything else, and never stall on them.
4. New work found on the way becomes a new OpenSpec change, a task here and an entry in this file.

Status words: READY (start now), LONG (hours; background), OWNER (needs the owner), EXTERNAL (needs a
host that is unreachable; retry, do not work around), DONE-WHEN-LAST (closes the change after the rest).

## A. Finish the opt-in verification (`verify-optin-paths`)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-01 | verify-optin-paths 3: all-time pools | DONE: 42 of 57 pools ingested, 15 failures recorded with root cause in design.md (provider 503 on deep offsets; league v1/stats 406, B-30) | all 57 pools in the homelab scratch `home` are INGESTED or recorded failing with root cause and fix; `stats_stats_single_season_hitting` is re-run with the 180 s page timeout (fix in `0d9c59d`) and either ingests or has a new root cause; every `schema_drift` warning in `optin3.err` is regenerated (`scripts/gen_mlb_schemas.py --only NAME`) or recorded; results added to `design.md` |
| B-02 | verify-optin-paths 6: CLI knobs | DONE (finished tasks are written without backticks so the test ignores them) | `ingest mlb_api --datasets games\|history\|people_stats` and `--limit` are in `docs/CLI.md`, covered by `CliRunner` tests, and `catalog status --gaps` notes name working commands (already built: confirm nothing else is missing, then tick) |
| B-03 | verify-optin-paths 8: unique keys for the two `vs_player_*_opp_team` datasets | DONE: KEY_OVERRIDES in endpoints.py, key_unique_per_request true for both in docs/mlb_probe.json, live check summarised in the commit | the payload's split dimensions are identified from a real response, the key is extended in `endpoints.py`, schemas regenerated, `key_unique_per_request` is true for both in `docs/mlb_probe.json`, test added |
| B-04 | verify-optin-paths 7: final report and archive | DONE (final report in design.md; archived 2026-10-30) | B-01..B-03 done (the pool failures and the schema_drift leftovers moved to mlb-stats-route-406-and-deep-pools, B-31..B-36); report lists verified / not verified / needs-owner; change archived under `openspec/changes/archive/<date>-verify-optin-paths/` with spec deltas merged |
| B-29 | MLB Stats API answers HTTP 403 to our User-Agent (new, found 2026-10-28) | DONE (ADR 40) | owner chose the pybaseball agent on 2026-10-28; resolved 2026-10-28; the 406 of 2026-10-29 on league-wide v1/stats is a different problem (B-30) |
| B-30 | MLB Stats API answers HTTP 406 to every league-wide v1/stats request (new, found 2026-10-29) | CLOSED (2026-11-15: the 406 on league-wide pools is permanent; the hydrate fallback stores the data, ADR 53 and 55, and the offline re-parse rebuilt every chunk, ADR 130; nothing left to retest) | probed from this PC and the homelab: stats=season, with or without playerPool/limit/sitCodes or a browser User-Agent, gives 406; v1/teams and v1/people/{id}/stats give 200; it worked earlier on 2026-10-29. Retest later (one request per hour at most); when it answers 200 again re-run the 15 failed pools (3 had provider 503 on deep offsets: smaller pages or a per-season split) and do not mark the 12 stat_splits pools unsupported without a 200-control. Impact: the per-season default stats_* datasets use the same route, so every MLB season ingest lacks them while it lasts (work is in B-31..B-36). Never run the full gen_mlb_schemas.py while it persists (phase 1 wrote an empty combo table) |

## B. Historical depth and backfill (`historical-backfill-plan`)

The 2015-2024 window ran on the homelab on 2026-10-28 (63 jobs, 2.62 h, 7.5 GB, resume 46 s): the
numbers are in `verify-optin-paths/design.md`.

| ID | Task | Status | Done when |
|---|---|---|---|
| B-05 | historical-backfill-plan 1.1: throughput per source | DONE (all five sources; MLB API 2024 after ADR 40) | rows, bytes and seconds for one old and one modern season per source, taken from `hist.jsonl` / the audit log of the homelab lake (re-run an old season such as 1990 in a scratch home if the window has none), written to `docs/BACKFILL.md` |
| B-06 | historical-backfill-plan 1.2: the plan | DONE (`docs/BACKFILL.md`; the MLB API row is only a bound) | `docs/BACKFILL.md` has the order, ranges, disk and time estimates for the full history (1871-today) per source, and a short list of owner decision points (permanent location, ranges, schedule) |
| B-07 | historical-backfill-plan 2.1: `baseballpy backfill` | DONE | command with a plan file, progress summary, `--max-gb` and free-space pre-flight, built on `run_jobs` (no source special cases), `docs/CLI.md` regenerated, tests with respx |
| B-08 | historical-backfill-plan 2.2: interruption and resume test | DONE | respx test: interrupt mid-plan, re-run, only incomplete chunks fetched |
| B-09 | `historical-backfill-plan 3.1`: run the backfill into the real home | OWNER | owner names the permanent lake location and approves the ranges; the run's summary is in `docs/BACKFILL.md` |
| B-10 | `historical-backfill-plan 3.2`: audit and status after the backfill | OWNER | after B-09: `catalog audit` clean and `catalog status --gaps` lists only datasets the provider does not publish |

## C. Audit and repository (`catalog-completeness-audit`, `repo-hygiene-and-docs-sync`)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-11 | catalog-completeness-audit 2.2: open an issue on audit findings | DONE in code and tests; the real GitHub run is OWNER (needs a push and Actions enabled, section H item 4) | `live.yml` step uses `gh issue create`/`gh issue comment` (permission `issues: write`, one open issue titled by a fixed marker so findings update it), written and YAML-parsed; a test checks the step exists; the first real run on GitHub is listed as not verified until the owner enables Actions |
| B-12 | `repo-hygiene-and-docs-sync 6.4`: merge deltas and archive | after B-04, B-10, B-16, B-19, B-37, B-38 (OWNER / EXTERNAL) | every other change is archived or explicitly deferred by the owner; `openspec validate --specs` 14 of 14 (or more); `EXECUTION_ORDER.md` current |
| B-27 | spec-test-traceability 1: cite or write a test for each of the 39 uncited scenarios | DONE | per spec, every scenario ends with a `Verified by` line naming a test that asserts its THEN clause (write the missing mocked tests first; a claim nothing can check is removed from the spec); `uv run python scripts/project_map.py` shows the cited-test counts rising |
| B-28 | spec-test-traceability 2: enforce it | DONE (change archived) | `tests/test_spec_scenarios.py` fails for any scenario without a citation; gates green; change archived |

## D. Retrosheet box accounts (`retrosheet-box-accounts`)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-13 | retrosheet-box-accounts 4.3: live check on the 2015-2024 lake | DONE | on the homelab lake `home_hist`: every `gamelogs` game is in `box_games`, the extra rows (All-Star, postseason) are explained, no quarantine, counts in `design.md` |
| B-14 | `retrosheet-box-accounts 1.1`: the official `boxfile.txt` | OWNER / EXTERNAL (file blocked from the build env; code verified, interim parser in `box_parser.py` keeps all untyped kinds losslessly in `box_records`; retry when the owner supplies the file or `retrosheet.org` is reachable) | the file is supplied by the owner or retrosheet.org becomes reachable (`curl -I https://www.retrosheet.org/` from the homelab; retry once per session); stored with the Retrosheet notice under `docs/sources/` and the layouts reconciled in `design.md` |
| B-15 | `retrosheet-box-accounts 2.3`: typed datasets for the remaining kinds | after B-14 | one strict dataset per record kind still in `box_records`, layouts taken only from the document, generator or spec-driven, tests per kind, `box_records` keeps unknown kinds only |
| B-16 | `retrosheet-box-accounts 1.2`: final ADR and spec merge | after B-14 and B-15 (OWNER / EXTERNAL) | ADR 33 updated for the final layout, spec delta merged, change archived |

## E. Column descriptions (`column-descriptions-retrosheet-and-leaderboards`)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-17 | column-descriptions-retrosheet-and-leaderboards 2.1: Savant leaderboard column definitions | DONE (17 exact-name columns; the rest stay undescribed) | web search (Baseball Savant glossary and leaderboard pages, pybaseball and baseballr docs, the CSV "Download" headers), cited definitions added to `docs/columns/statcast.json` with the source URL per entry; undefined columns stay undescribed (never invented); the search trail is in `design.md`; `docs generate` run |
| B-18 | `column-descriptions-retrosheet-and-leaderboards 1.3`: schedule, rosters, reference tables, discrepancies, box accounts | EXTERNAL | the Retrosheet format documents are read from retrosheet.org (retry; also the `web.archive.org` copy and the R `retrosheet`/`baseballr` docs); only cited text is added; if none is citable the search trail is recorded and the task is closed as "no citable source" |
| B-19 | `column-descriptions-retrosheet-and-leaderboards 3.1`: gates and baseline | after B-14 and B-15 (OWNER / EXTERNAL; their columns are still to describe) | gates green, description coverage per source stated in the commit |

## F. Retrosheet CSV bundles (rejected)

The owner rejected `retrosheet-csv-bundles` on 2026-10-29 (ADR 41): extra code for data the Retrosheet
event-file ingest already covers. Archived without implementation; nothing to do here.

## G. Standing stewardship (repeat; not tasks)

Run after every item and whenever idle: `uv run baseballpy catalog audit` and `catalog status --gaps`;
the four gates plus `docs generate --check` and `openspec validate --specs`; re-verify any
`unsupported` entry touched; turn `schema_drift` warnings from real runs into regenerations; keep
`EXECUTION_ORDER.md` and this file current; `uv run python scripts/project_map.py --check`.

## H. Owner decisions pending (ask once, then continue with everything else)

1. Supply `boxfile.txt`, or say retrosheet.org is reachable from a machine you can use (B-14, B-18).
2. Name the permanent lake location and approve backfill ranges (B-09). Stages 1-3 of `docs/BACKFILL.md` can run as soon as you do; the MLB stage waits on B-30.
3. Decide when to push (96 unpushed commits, only on this PC plus a homelab bundle; CI has never run) and whether to tag a first release (versioning is in `docs/RELEASING.md`).
4. The host-key mismatch of `cbwdellr720-lan` (use `cbwdellr720` until fixed).

## I. League-wide MLB stats and loose ends (`mlb-stats-route-406-and-deep-pools` and two closers)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-31 | mlb-stats-route-406-and-deep-pools 1.1: research the 406 | DONE (design.md; no report found, idea: record the Accept header on the next retest) | sources (pybaseball, MLB-StatsAPI, baseballr issues) and findings in the change's design.md |
| B-32 | mlb-stats-route-406-and-deep-pools 1.2: retest the route | DONE (intermittent: 200 on 2026-11-12 from about 16:00 to 19:15 local, 406 again at 19:45) | the date league-wide v1/stats answers 200 again, with a v1/teams control, is recorded |
| B-33 | mlb-stats-route-406-and-deep-pools 2.1: generator guard and 406 as provider error | DONE | an empty combo table is never written, a 406 is logged and not marked unsupported, tests |
| B-34 | mlb-stats-route-406-and-deep-pools 2.2: smaller pages or per-season split for the three deep pools | DONE (adaptive halving of the page after a 5xx, respx test; live run waits for the 406 to clear, B-35) | respx tests; the pools page without 503 in a later live run |
| B-35 | mlb-stats-route-406-and-deep-pools 3.1: re-run the pools for every sport while /v1/stats answers 200 | DONE (closed by the owner 2026-11-14: 28 hourly probes all 406; the hydrate fallback stays the permanent path and heals itself if the route answers 200, ADR 117, 120) | design.md notes the closure |
| B-36 | mlb-stats-route-406-and-deep-pools 3.2: regenerate the team_stats_year_by_year schemas | DONE (route answers 200; 8 datasets regenerated with --only, 78 new typed stat columns) | fields such as stat.flyHits are typed columns, test added, no full generator run |
| B-37 | catalog-completeness-audit 4.2: ADR 35, spec merge, archive | DONE | ADR 35 exists, the catalog-audit spec is in openspec/specs, the change is archived |
| B-38 | `historical-backfill-plan 3.3`: ADR 36, backfill spec merge, archive | after B-10 | ADR 36 exists, the backfill spec is merged, the change is archived |

## J. dlt as the core (`dlt-pipeline-core`)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-39 | dlt-pipeline-core 1.1: brief and registry-driven dlt resource factory for three endpoints | DONE: scripts/dlt_spike.py (agy first draft, reviewed, 2 tests) | resources for teams, schedule (one day) and people_stats_season_hitting (three people) exist, gates green |
| B-40 | dlt-pipeline-core 1.2: load into DuckDB and Parquet and compare | DONE: three endpoints, 5 live requests, compared | columns, types, row counts and code size compared with the current path, about 20 requests |
| B-41 | dlt-pipeline-core 1.3: record what dlt replaced and what it could not | DONE: findings in design.md | findings in design.md |
| B-42 | dlt-pipeline-core 2.1: ADR 42 adopt or reject | DONE: ADR 42 | ADR 42 cites the numbers |
| B-43 | dlt-pipeline-core 3.1: DltAdapter behind IngestAdapter (design REJECTED by the owner 2026-10-29; redesign first, the old handoff note is in git history) | DONE (superseded by ADR 44 and export-workflow, B-76..B-85) | a new design the owner approves: existing tools used better (Arrow interchange, SinkProtocol sinks incl. CSV, dlt, narwhals), uniform and registry-driven |
| B-44 | dlt-pipeline-core 3.2: retire flatten, _extras and drift paths replaced by contracts | DONE (superseded by ADR 44 and export-workflow, B-76..B-85) | tests, docs generate, gates green |
| B-45 | reference-docs 3: cross-check endpoints and column types against the reference docs | DONE (routes cross-checked by `scripts/endpoint_crosscheck.py`; the references document parameters, not response column types, so types stay confirmed by live-probed samples) | `docs/references/ENDPOINT_CROSSCHECK.md` lists every registry endpoint with its documented route and types in each reference and any disagreement with the live-probed schema |

## K. Source-by-source review (owner request 2026-10-29; method in `docs/agents/WORK_BREAKDOWN.md`)

One source is open at a time, in this order: Chadwick, Lahman, Retrosheet, Statcast, MLB API. Each
source has a change `<source>-source-review` and a card file in `docs/agents/tracks/`. Rows for the
next source are added when the owner opens it. The older sections above keep their rows; where a row
touches a source under review, do it inside that source's track.

| ID | Task | Status | Done when |
|---|---|---|---|
| B-46 | project-replan-and-agent-rails 2.1: AGENTS.md section 14, CLAUDE.md hard rules, prompt pointers | DONE | `tests/test_agent_rails.py` passes; `GOAL_SEEK_PROMPT.md` and `NEXT_GOAL.md` point at section 14 and `TOOLING.md` |
| B-47 | project-replan-and-agent-rails 2.2: rails test and `agent-runbooks` spec delta | DONE | test file and delta exist, scenarios cite their tests, `openspec validate --specs` passes |
| B-48 | project-replan-and-agent-rails 3.1: backlog fix and reorder | DONE | duplicate row gone, section K present, `test_agent_runbooks.py` passes |
| B-49 | project-replan-and-agent-rails 3.2: EXECUTION_ORDER and project.md drift | DONE | status lines current, `openspec/project.md` names real modules, AGENTS.md paths use `$BASEBALLPY_HOME` |
| B-50 | project-replan-and-agent-rails 3.3: gates, merge deltas, archive | DONE | all gates green with output, change archived |
| B-51 | chadwick-source-review 1.1: inventory upstream vs registry (card C-01) | DONE (findings in design.md) | see the card |
| B-52 | chadwick-source-review 1.2: adapter conformance, no hard-coded dataset names (card C-02) | DONE (findings in design.md) | see the card |
| B-53 | chadwick-source-review 1.3: generated schema vs real data (card C-03) | DONE (findings in design.md) | see the card |
| B-54 | chadwick-source-review 1.4: code review against the designated tools (card C-04) | DONE (findings in design.md) | see the card |
| B-55 | chadwick-source-review 2.1: spec and test gaps (card C-05) | DONE | see the card |
| B-56 | chadwick-source-review 3.1: live verification on a scratch home (card C-06) | DONE | see the card |
| B-57 | chadwick-source-review 3.2: export through every sink (card C-07) | DONE | see the card |
| B-58 | chadwick-source-review 4.1: docs, ADRs, spec merge, archive (card C-08) | DONE | see the card |
| B-59 | chadwick-source-review 5.1: split ingest from the lookup index (card C-09) | DONE | see the card |
| B-60 | chadwick-source-review 5.2: registry-driven adapter, per-dataset jobs (card C-10) | DONE | see the card |
| B-61 | chadwick-source-review 5.3: resolve_id explicit column map, BBREF_MINORS bug (card C-11) | DONE | see the card |
| B-62 | chadwick-source-review 5.4: vectorised index, duplicate guard, record types (card C-12) | DONE | see the card |
| B-63 | chadwick-source-review 5.5: data-driven nicknames, vectorised search (card C-13) | DONE | see the card |
| B-64 | chadwick-source-review 5.6: keep the upstream README, correct spec and docs (card C-14) | DONE | see the card |
| B-65 | data-workflow-standard 1.1: owner picks the update-check rule and the dlt role (design.md decisions A and B) | DONE (ADR 43 and 44, 2026-10-29) | two ADRs written; B-43 brainstorm can build on them |
| B-66 | data-workflow-standard 2.1: manifest records an upstream fingerprint per raw file | DONE | `RawStore.put` takes it, tests, git sources store the tree blob SHA |
| B-67 | data-workflow-standard 2.2: one shared `is_current()` for every source | DONE | per-source checks replaced one source at a time inside the source tracks, tests |
| B-68 | data-workflow-standard 2.3: `baseballpy cache check` | DONE | verifies sha256 of local files and lists files whose upstream fingerprint changed, CliRunner test, `docs/CLI.md` regenerated |
| B-69 | data-workflow-standard 3.1: `docs/DATA_WORKFLOW.md` | DONE | five-step workflow, cache folders and overrides, every read and export path, linked from README and ARCHITECTURE |
| B-70 | data-workflow-standard 2.4: ingest jobs report skipped work in the audit log (cache_hit) | DONE | a cached rerun logs cache_hit=true; test added |
| B-71 | data-workflow-standard 2.5: Lahman records fingerprints and decides with is_current() (done by lahman-source-review 5.1 and 5.2 = B-90 and B-91; tick both tasks when they finish) | DONE | upstream.is_current used, blob fingerprints in the raw manifests, `cache check --upstream` shows no unfingerprinted Lahman file |
| B-72 | data-workflow-standard 2.6: Retrosheet records fingerprints and decides with is_current() | DONE (retrosheet-source-review 5.1, 5.2; ADR 48) | same as B-71 for Retrosheet |
| B-73 | data-workflow-standard 2.7: Statcast records fingerprints and decides with is_current() | DONE (statcast-source-review 5.1, 5.2; ADR 52) | content or ETag fingerprints recorded, time-to-live kept for how often to ask |
| B-74 | data-workflow-standard 2.8: MLB API records fingerprints and decides with is_current() | DONE (mlb_api-source-review 5.1, 5.2; ADR 43, 49) | same as B-73 for the MLB API |
| B-75 | chadwick-complete-access 1.1-3.1: process-wide register cache, full PlayerRecord, access to all four datasets, cited descriptions, docs, spec merge | DONE (archived 2026-10-29) | Chadwick has no open tasks; remaining Chadwick-adjacent work is only B-43 (export command, CSV/PostgreSQL) and the Retrosheet use of the Chadwick software tools |

## L. Export workflow, Chadwick as the model (`export-workflow`, replaces B-43 and B-44)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-76 | export-workflow 1.1: owner answers decisions A to D, ADR 46 | DONE | four answers recorded, ADR 46 written |
| B-77 | export-workflow 2.1: `exports/` tier in LakeConfig and path rules | DONE | paths from design.md, override env var, tests |
| B-78 | export-workflow 2.2: CSV sink with `.schema.json` sidecar | DONE | Arrow round trip through CSV equals the original table, tests |
| B-79 | export-workflow 2.3: typed dlt database sink | DONE | explicit column types and registry key passed to dlt; replace/append/merge tests on DuckDB and embedded Postgres |
| B-80 | export-workflow 2.4: `export_dataset()` with verify and audit | DONE | rows and schema read back, audit event written, tests |
| B-81 | export-workflow 2.5: `baseballpy export` command | DONE | CliRunner tests, `docs/CLI.md` regenerated |
| B-82 | export-workflow 3.1: round-trip tests for all four targets | DONE | Parquet, CSV, DuckDB, embedded Postgres; Postgres skipped when `pgserver` is absent |
| B-83 | export-workflow 4.1: export all Chadwick datasets to every target | DONE | numbers and comparison recorded in design.md |
| B-84 | export-workflow 4.2: export section of `docs/DATA_WORKFLOW.md` and the source-onboarding checklist | DONE | page written, exceptions listed |
| B-85 | export-workflow 5.1: spec delta merged, ADR, archive | DONE | change archived, specs validate |

## Source review: Lahman (`lahman-source-review`, track 2)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-86 | lahman-source-review 1.1: Inventory the provider against the registry (card L-01) | DONE (findings in design.md S1-S4) | see the card |
| B-87 | lahman-source-review 1.2: Check registry and adapter conformance (card L-02) | DONE (findings in design.md S1-S4) | see the card |
| B-88 | lahman-source-review 1.3: Compare the generated schema with real data (card L-03) | DONE (findings in design.md S1-S4) | see the card |
| B-89 | lahman-source-review 1.4: Review the code against the designated tools and decoupling rules (card L-04) | DONE (findings in design.md S1-S4) | see the card |
| B-90 | lahman-source-review 5.1: Record upstream fingerprints for every raw file (card L-05) | DONE | see the card |
| B-91 | lahman-source-review 5.2: Decide currency with is_current() at every cache tier (card L-06) | DONE | see the card |
| B-92 | lahman-source-review 5.3: Keep the provider's documentation files (card L-07) | DONE | see the card |
| B-93 | lahman-source-review 5.4: Review the second way in (user-supplied files); N/A if the source has none (card L-08) | DONE | see the card |
| B-94 | lahman-source-review 5.5: Make every dataset and column reachable from Python (card L-09) | DONE | see the card |
| B-95 | lahman-source-review 2.1: Close the spec and test gaps (card L-10) | DONE | see the card |
| B-96 | lahman-source-review 3.1: Live verification on a clean scratch home (card L-11) | DONE | see the card |
| B-97 | lahman-source-review 3.2: Export checklist (docs/DATA_WORKFLOW.md, Onboarding a source) (card L-12) | DONE | see the card |
| B-98 | lahman-source-review 3.3: Cited column descriptions (card L-13) | DONE | see the card |
| B-99 | lahman-source-review 4.1: Docs, decisions, spec merge, archive (card L-14) | DONE | see the card |
| B-100 | lahman-source-review 5.6: Quality checks independent of load order, every id column, visible to users (card L-15) | DONE | see the card |
| B-101 | lahman-source-review 5.7: Pin the table-name lists together with a test; case-insensitive names (card L-16) | DONE | see the card |
| B-102 | lahman-source-review 5.8: One consistent raw manifest entry per file; remove unused extractor code (card L-17) | DONE | see the card |
| B-103 | lahman-source-review 5.9: Ingest jobs report cache hits (card L-18) | DONE | see the card |
| B-104 | data-workflow-standard 2.9: `cache check --upstream` says so when nothing could be compared | DONE | message fixed, CliRunner test |

## Source review: Retrosheet (`retrosheet-source-review`, track 3)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-105 | retrosheet-source-review 1.1: Inventory the provider against the registry (card R-01) | DONE | see the card |
| B-106 | retrosheet-source-review 1.2: Check registry and adapter conformance (card R-02) | DONE | see the card |
| B-107 | retrosheet-source-review 1.3: Compare the generated schema with real data (card R-03) | DONE | see the card |
| B-108 | retrosheet-source-review 1.4: Review the code against the designated tools and decoupling rules (card R-04) | DONE | see the card |
| B-109 | retrosheet-source-review 5.1: Record upstream fingerprints for every raw file (card R-05) | DONE | see the card |
| B-110 | retrosheet-source-review 5.2: Decide currency with is_current() at every cache tier (card R-06) | DONE | see the card |
| B-111 | retrosheet-source-review 5.3: Keep the provider's documentation files (card R-07) | DONE | see the card |
| B-112 | retrosheet-source-review 5.4: Review the second way in (user-supplied files); N/A if the source has none (card R-08) | DONE | see the card |
| B-113 | retrosheet-source-review 5.5: Make every dataset and column reachable from Python (card R-09) | DONE | see the card |
| B-114 | retrosheet-source-review 2.1: Close the spec and test gaps (card R-10) | DONE | see the card |
| B-115 | retrosheet-source-review 3.1: Live verification on a clean scratch home (card R-11) | DONE | see the card |
| B-116 | retrosheet-source-review 3.2: Export checklist (docs/DATA_WORKFLOW.md, Onboarding a source) (card R-12) | DONE | see the card |
| B-117 | retrosheet-source-review 3.3: Cited column descriptions (card R-13) | DONE | see the card |
| B-118 | retrosheet-source-review 4.1: Docs, decisions, spec merge, archive (card R-14) | DONE | see the card |
| B-119 | retrosheet-source-review 5.6: Store every event field chadwickpy emits and key events on (GAME_ID, EVENT_ID) (card R-15) | DONE | see the card |
| B-120 | retrosheet-source-review 5.7: One declarative dataset-to-producer map: every registry name works with --datasets, one download per ingest (card R-16) | DONE | see the card |
| B-121 | retrosheet-source-review 5.8: No silent loss in game logs and rosters: quarantine short rows, keep extra fields in _extras (card R-17) | DONE | see the card |
| B-122 | retrosheet-source-review 5.9: Box parser: keep repeated info keys, safe dates, BoxParseError for bad numbers (card R-18) | DONE | see the card |
| B-123 | retrosheet-source-review 5.10: Shared stores: an empty rebuild removes the stale Parquet; stale .part files cleaned in processed/; quarantine follows the source's lake (card R-19) | DONE | see the card |
| B-124 | retrosheet-source-review 5.11: Export streams one season at a time (card R-20) | DONE | see the card |
| B-125 | retrosheet-source-review 5.12: Really stream box scores and box accounts; count rows without re-reading Parquet (card R-21) | DONE | see the card |
| B-126 | retrosheet-source-review 5.13: Data-quality checks across datasets, shown by catalog status (card R-22) | DONE | see the card |
| B-127 | retrosheet-source-review 5.14: boxscores_batting has no unique key (card R-23) | DONE | see the card |
| B-128 | retrosheet-source-review 5.15: Audit-log and time every Retrosheet operation (card R-24) | DONE | see the card |
| B-129 | retrosheet-source-review 5.16: rosters key is not unique; add a roster column (card R-25) | DONE | see the card |
| B-130 | retrosheet-source-review 5.17: substitutions key is not unique; add SUB_FLD_CD (card R-26) | DONE | see the card |
| B-131 | retrosheet-source-review 5.18: box_starters key is not unique; add position (card R-27) | DONE | see the card |
| B-132 | retrosheet-source-review 3.4: Processed chunks are not rebuilt when the schema changes (card R-28) | DONE | see the card |
| B-138 | retrosheet-source-review 5.19: Event text fields: missing means NULL so CSV round-trips; parser revision replaces older chunks (card R-29) | DONE | see the card |

## dlt processed-tier spike (`dlt-processed-tier-spike`)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-133 | dlt-processed-tier-spike 1.1: ingest Lahman with the current path into a scratch lake and record the numbers | DONE | see design.md |
| B-134 | dlt-processed-tier-spike 1.2: write the dlt loader script for the same tables | DONE | see design.md |
| B-135 | dlt-processed-tier-spike 1.3: compare layout, types, row equality, seconds, code size | DONE | see design.md |
| B-136 | dlt-processed-tier-spike 1.4: schema change, interrupt and resume, repeat run, partition layout, what is lost | DONE | see design.md |
| B-137 | dlt-processed-tier-spike 2.1: ADR 50, recommendation, TOOLING.md, archive | DONE | see design.md |

## Source review: Statcast (`statcast-source-review`, track 4)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-139 | statcast-source-review 1.1: Inventory the provider against the registry (card S-01) | DONE | see the card |
| B-140 | statcast-source-review 1.2: Check registry and adapter conformance (card S-02) | DONE | see the card |
| B-141 | statcast-source-review 1.3: Compare the generated schema with real data (card S-03) | DONE | see the card |
| B-142 | statcast-source-review 1.4: Review the code against the designated tools and decoupling rules (card S-04) | DONE | see the card |
| B-143 | statcast-source-review 5.1: Record upstream fingerprints for every raw file (card S-05) | DONE | see the card |
| B-144 | statcast-source-review 5.2: Decide currency with is_current() at every cache tier (card S-06) | DONE | see the card |
| B-145 | statcast-source-review 5.3: Keep the provider's documentation files (card S-07) | DONE | see the card |
| B-146 | statcast-source-review 5.4: Review the second way in (user-supplied files); N/A if the source has none (card S-08) | DONE | see the card |
| B-147 | statcast-source-review 5.5: Make every dataset and column reachable from Python (card S-09) | DONE | see the card |
| B-148 | statcast-source-review 2.1: Close the spec and test gaps (card S-10) | DONE | see the card |
| B-149 | statcast-source-review 3.1: Live verification on a clean scratch home (card S-11) | DONE | see the card |
| B-150 | statcast-source-review 3.2: Export checklist (docs/DATA_WORKFLOW.md, Onboarding a source) (card S-12) | DONE | see the card |
| B-151 | statcast-source-review 3.3: Cited column descriptions (card S-13) | DONE | see the card |
| B-152 | statcast-source-review 4.1: Docs, decisions, spec merge, archive (card S-14) | DONE | see the card |
| B-153 | statcast-source-review 5.6: Audit-log and time the game-feed fetch and season ingest (card S-15) | DONE | see the card |
| B-154 | statcast-source-review 5.7: Export read-back: dictionary columns of several stored parts (card S-16) | DONE | see the card |

## Source review: MLB API (`mlb_api-source-review`, track 5)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-155 | mlb_api-source-review 1.1: Inventory the provider against the registry (card M-01) | DONE | see the card |
| B-156 | mlb_api-source-review 1.2: Check registry and adapter conformance (card M-02) | DONE | see the card |
| B-157 | mlb_api-source-review 1.3: Compare the generated schema with real data (card M-03) | DONE | see the card |
| B-158 | mlb_api-source-review 1.4: Review the code against the designated tools and decoupling rules (card M-04) | DONE | see the card |
| B-159 | mlb_api-source-review 5.1: Record upstream fingerprints for every raw file (card M-05) | DONE | see the card |
| B-160 | mlb_api-source-review 5.2: Decide currency with is_current() at every cache tier (card M-06) | DONE | see the card |
| B-161 | mlb_api-source-review 5.3: Keep the provider's documentation files (card M-07) | DONE | see the card |
| B-162 | mlb_api-source-review 5.4: Review the second way in (user-supplied files); N/A if the source has none (card M-08) | DONE | see the card |
| B-163 | mlb_api-source-review 5.5: Make every dataset and column reachable from Python (card M-09) | DONE | see the card |
| B-164 | mlb_api-source-review 2.1: Close the spec and test gaps (card M-10) | DONE | see the card |
| B-165 | mlb_api-source-review 3.1: Live verification on a clean scratch home (card M-11) | DONE | see the card |
| B-166 | mlb_api-source-review 3.2: Export checklist (docs/DATA_WORKFLOW.md, Onboarding a source) (card M-12) | DONE | see the card |
| B-167 | mlb_api-source-review 3.3: Cited column descriptions (card M-13) | DONE | see the card |
| B-168 | mlb_api-source-review 4.1: Docs, decisions, spec merge, archive (card M-14) | DONE | see the card |
| B-169 | mlb_api-source-review 5.6: No hard-coded default season; standings honour refresh (card M-15) | DONE | see the card |
| B-170 | mlb_api-source-review 5.7: One refused request must not abort the season job (card M-16) | DONE | see the card |
| B-171 | mlb_api-source-review 5.8: Registered keys unique on real rows (card M-17) | DONE | see the card |
| B-172 | mlb_api-source-review 5.9: `--datasets` accepts any registered dataset name (card M-18) | DONE | see the card |
| B-173 | mlb_api-source-review 5.10: Empty text is NULL; parser revision (card M-19) | DONE | see the card |
| B-174 | mlb_api-source-review 5.11: Remaining non-unique keys (card M-20) | DONE | see the card |
| B-175 | mlb_api-source-review 5.12: team_stats_expected_statistics_hitting recorded unsupported (card M-21) | DONE | see the card |
| B-176 | mlb_api-source-review 5.13: League-wide pools survive the provider's 406 (card M-22) | DONE | see the card |
| B-177 | mlb_api-source-review 5.14: baseballpy probe (card M-23) | DONE | see the card |

## N. MLB live feed and pool completion (owner approved the full plan, 2026-10-31)

Two changes from the 2026-10-31 investigation, both closed in this section, plus the audit-trail
verification (B-192–B-194) that closes the telemetry question for every MLB download path. The
single-season family stays blocked; the season-by-season rebuild is B-191 (its own change, not a task of
the finished one). B-190 is the schema-drift regeneration the live split run found.

| ID | Task | Status | Done when |
|---|---|---|---|
| B-178 | mlb-live-feed-projection 1.1: field-set table and parent-key expansion | DONE | `LIVE_FIELD_SETS` holds the five measured sets, a bare string is a set name, an unknown name lists the valid ones, every dotted path expands to all parent keys; the three named tests pass |
| B-179 | mlb-live-feed-projection 1.2: `snapshot()` and `snapshot_bytes()` | DONE | one request, no watermark, `timecode` validated, audit event, `SnapshotError` + quarantine on a missing container; the five named tests pass with fixtures, no network |
| B-180 | mlb-live-feed-projection 1.3: the stream refuses a projection | DONE | `stream_live_events`/`stream_events` raise `ValueError` naming `diffPatch` and `snapshot`; the test passes |
| B-181 | mlb-live-feed-projection 1.4: live check of every set | DONE | all five sets answer 200, are smaller than 663,043 bytes and carry the keys they promise; numbers under "As built" in `design.md` |
| B-182 | mlb-live-feed-projection 1.5: docs, ADR 54, spec merge, archive | DONE | the projection section is in `docs/sources/mlb_api.md`, the delta is merged, the change is archived, gates green |
| B-183 | mlb-pool-fallback-completion 2.1: list-encode multi-value hydrate parameters | DONE | `HYDRATE_LIST_PARAMS`/`_hydrate_value` bracket-encode `group`, `type`, `sitCodes` and `metrics`, an empty one is omitted; a mocked `vr,vl` answer stores two split codes (two named tests) |
| B-184 | mlb-pool-fallback-completion 2.2: per-stat-type revision for split pools | DONE | `MLB_STAT_TYPE_REVISIONS` keys `statSplits`/`statSplitsAdvanced` on the endpoint's `stats` parameter (revision 2), every other MLB dataset keeps 1; a part written under revision 1 is stale, a non-split part is still served (test passes) |
| B-185 | mlb-pool-fallback-completion 2.3: refuse a stat type with no person equivalent | DONE | a 406 on `statsSingleSeason` raises `PoolFallbackUnavailableError` naming the type, the measured evidence and the design section; the people route is not called, no empty part is stored, a `keep_going` run reports it (test passes) |
| B-186 | mlb-pool-fallback-completion 2.4: halve a hydrate batch on 414 | DONE | a 414 halves the batch and asks for the same players again, down to one id where the error propagates; every 200 page is kept raw under a unique `.hydrate.pN.json` name (two tests) |
| B-187 | mlb-pool-fallback-completion 2.5: live proof of every split pool | DONE | all 10 `stats_stat_splits_*` pools stored on a scratch lake (2025, sport 1, 1,470 players, 10 hydrate pages each) with 0 errors and 0 quarantine; the busiest subject's codes equal the person route's for `statSplits` and `statSplitsAdvanced`; rows, pages, MB, seconds and the single-season block are under "As built" in `design.md` |
| B-188 | mlb-pool-fallback-completion 2.6: probe covers the fallback shape | DONE | the new canary sends `sitCodes=[vr,vl]` with the fallback text, answered 200 in a live `baseballpy probe --season 2025` and is visible in the CLI table; the test passes |
| B-189 | mlb-pool-fallback-completion 2.7: docs, ADR 55, spec merge, archive | DONE | the pool section is in `docs/sources/mlb_api.md`, ADR 53's consequences are updated, the delta is merged, the change is archived, gates green |
| B-190 | mlb-schema-drift-regeneration: Regenerate the typed schemas through the hydrate fallback | DONE | stats_stat_splits_* carry gameType, numTeams and sport.abbreviation as typed columns instead of _extras, generated by scripts/gen_mlb_schemas.py from hydrate payloads; probe JSON, fixtures and mlb_tables.py committed, anti-drift test passes, docs generate --check green |
| B-191 | Season-by-season rebuild of the single-season pools (new, design D5) | DEFERRED (owner 2026-11-15: the hydrate fallback stores these pools and ADR 130 re-parses them; rebuild by season only if the pools show gaps) | `stats_stats_single_season_*` and `..._advanced_*` are built from `/v1/sports/{id}/players?season=Y` plus `type=[season],season=Y` in hydrate batches, with rows, requests and the 503 block recorded; the pools stop depending on the refused deep-offset direct route |
| B-192 | mlb-api-audit-trail 3.1: one test per MLB download path | DONE | `tests/test_mlb_audit.py` reads the events back for a declarative endpoint (cold and cached), a raw-only endpoint, the pool fallback, a projected snapshot, a finished stream and a refused request; all six pass |
| B-193 | mlb-api-audit-trail 3.2: Telemetry section in `docs/sources/mlb_api.md` | DONE | every operation the code emits is listed once with what it records, plus the three reader commands |
| B-194 | mlb-api-audit-trail 3.3: spec merge, archive, gates | DONE | the delta is merged into the mlb-api-ingestion spec, the change is archived, gates green |

## O. Cross-source catalog audit and master coverage matrix

| ID | Task | Status | Done when |
|---|---|---|---|
| B-195 | cross-source-catalog-audit 1.1: master coverage scanner | DONE | scripts/master_coverage_audit.py parses reference files and extracts capabilities mapped to DATASETS |
| B-196 | cross-source-catalog-audit 1.2: master coverage matrix | DONE | docs/MASTER_COVERAGE_MATRIX.md generated with domain mappings, dataset names, endpoints, and evidence notes |
| B-197 | cross-source-catalog-audit 1.3: coverage matrix tests | DONE | tests/test_coverage_matrix.py passes asserting 100% of DATASETS and external references accounted for |
| B-198 | cross-source-catalog-audit 1.4: spec merge, archive, gates | DONE | spec delta merged, change archived, all gates green |

## P. V1 Coverage, completeness, and smart concurrency (`v1-coverage-and-smart-concurrency`)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-199 | v1-coverage-and-smart-concurrency 1.1: author proposal, design, tasks, spec deltas | DONE | proposal.md, design.md, tasks.md, spec deltas in place, openspec validate passes |
| B-200 | v1-coverage-and-smart-concurrency 1.2: smart concurrency for MLB API hydrate batches and season endpoints | DONE | hydrate batches in _pool_pages_by_hydrate and season endpoints run concurrently bounded by max_concurrency and 8 req/s token bucket |
| B-201 | v1-coverage-and-smart-concurrency 1.3: concurrency verification across Statcast and Retrosheet | DONE | Statcast and Retrosheet multi-chunk / multi-season runs verified with bounded workers and rate limit adherence |
| B-202 | v1-coverage-and-smart-concurrency 1.4: `baseballpy catalog coverage` expected-vs-held CLI command | DONE | command outputs expected vs held games, % held, missing IDs, and copy-paste remediation commands |
| B-203 | v1-coverage-and-smart-concurrency 1.5: tests, documentation, gates, spec merge, and archive | DONE | unit/integration tests pass, all gates green, spec deltas merged into openspec/specs, change archived |

## Q. V1 Ergonomics, auto-sync, and end-to-end verification (`v1-ergonomics-and-e2e-verification`)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-204 | v1-ergonomics-and-e2e-verification 1.1: author proposal, design, tasks, spec deltas | DONE | proposal.md, design.md, tasks.md, spec deltas in place, openspec validate passes |
| B-205 | v1-ergonomics-and-e2e-verification 1.2: automatic DuckDB catalog sync on ingest | DONE | baseballpy ingest automatically updates DuckDB views upon completion with --sync-db/--no-sync-db, test passes |
| B-206 | v1-ergonomics-and-e2e-verification 1.3: catalog coverage --fix auto-remediation | DONE | catalog coverage --fix executes remediation jobs directly and updates coverage report, test passes |
| B-207 | v1-ergonomics-and-e2e-verification 1.4: live end-to-end test on 2024 MLB data | DONE | live ingest of 2024 season and sample games completes, DuckDB views queryable via SQL, coverage verifies |

| B-208 | v1-ergonomics-and-e2e-verification 1.5: tests, gates, documentation, spec merge, and archive | DONE | all gates green, spec deltas merged into openspec/specs, change archived |

## R. Auto-concurrency and intra-source parallelism (`auto-concurrency-and-intra-source-parallelism`)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-209 | auto-concurrency-and-intra-source-parallelism 1.1: centralized `resolve_concurrency` utility | DONE | `src/baseballpy/core/concurrency.py` provides `resolve_concurrency` with CPU detection, cap, and validation |
| B-210 | auto-concurrency-and-intra-source-parallelism 1.2: auto-concurrency in `run_jobs` runner | DONE | `src/baseballpy/ingest/runner.py` accepts `concurrency=None`/`"auto"` and resolves dynamically |
| B-211 | auto-concurrency-and-intra-source-parallelism 1.3: CLI option updates in `cli_ingest.py` | DONE | `--concurrency` defaults to auto, displays resolved worker count in UI |
| B-212 | auto-concurrency-and-intra-source-parallelism 1.4: unit and property tests | DONE | tests in `tests/test_auto_concurrency.py` verify resolution across simulated CPU counts and boundaries |
| B-213 | auto-concurrency-and-intra-source-parallelism 1.5: docs, gates, spec merge, and archive | DONE | docs generated, all gates green, spec deltas merged, change archived |






## S. Statcast season bounds (`statcast-season-bounds`)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-214 | statcast-season-bounds 1.1: delete stray pre-2008 data | DONE (87 season folders and 122 manifest entries removed from the owner's lake on 2026-11-03, owner approved) | the pre-2008 season folders and manifest entries are gone |
| B-215 | statcast-season-bounds 1.2: `seasons.py` and the entry points | DONE | every Statcast entry point applies the bound before any request, tests pass |
| B-216 | statcast-season-bounds 1.3: adapter skips, unstarted season skipped | DONE | `skipped` job with reason, test passes |
| B-217 | statcast-season-bounds 1.4: docs, ADR 56, spec merge, live check, archive | DONE | gates green, a named 1850/1990 run makes zero requests, change archived |

## T. Request parallelism and per-host limits (`request-parallelism-and-host-limits`)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-218 | request-parallelism-and-host-limits 1.1: per-host in-flight limits in `HttpClient` | DONE | `host_concurrency` and `savant_concurrency` in `RateLimitConfig`, one semaphore per host, tests pass |
| B-219 | request-parallelism-and-host-limits 1.2: MLB request-level parallelism | DONE | `_map_requests` pool in `ingest` and `_ingest_raw_only`, fail-fast and 404 sum tested |
| B-220 | request-parallelism-and-host-limits 1.3: CLI states workers and network limit, docs | DONE | ingest header shows both, QUICKSTART and CLI docs updated, test passes |
| B-221 | request-parallelism-and-host-limits 1.4: tests that prove it | DONE | 14 tests in `tests/test_request_parallelism.py`, mutation-checked |
| B-222 | request-parallelism-and-host-limits 1.5: benchmark before and after | DONE | numbers in the change's design.md (found the job-ordering race) |
| B-223 | request-parallelism-and-host-limits 1.6: Savant in-flight measured live | DONE | cold-cache 4 vs 8 recorded, default 8 chosen |
| B-224 | request-parallelism-and-host-limits 1.7: specs, AGENTS.md, ADR 57, gates, archive | DONE | specs merged, ADR 57, gates green, change archived |

## U. MLB drift warnings once per dataset (`mlb-drift-warn-once`)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-225 | mlb-drift-warn-once 1.1: warn once per dataset and field | DONE | the MLB normalizer uses `warn_drift_once`, one warning for five identical payloads (test), scenario cites the test |

## V. Adaptive per-host concurrency (`adaptive-host-concurrency`, rejected after measurement)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-226 | adaptive-host-concurrency 1.1: `AdaptiveGate` | DONE (built, discarded: ADR 58) | the gate and its tests were built and mutation-checked, then removed after the live results |
| B-227 | adaptive-host-concurrency 1.2: wire into the client, config and pools | DONE (built, discarded: ADR 58) | as above |
| B-228 | adaptive-host-concurrency 1.3: live Savant test | DONE | adaptive 16 vs pinned 8: same rows per second, 0 back-offs (design.md of the archived change) |
| B-229 | adaptive-host-concurrency 1.4: live MLB tests | DONE | rate-bound pools unaffected; `stats_leaders` not faster with adaptive (40.9 s vs 31.9 s mean wall) |
| B-230 | adaptive-host-concurrency 1.5: decision, ADR 58, archive | DONE | ADR 58 written, no code or spec change, change archived |

## W. MLB host rate 10 requests/second (`mlb-rate-10`)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-231 | mlb-rate-10 1.1: cold-season test of 8 vs 10 | DONE | 4 cold-season runs, 0 errors, 10/s about 20% faster (design.md) |
| B-232 | mlb-rate-10 1.2: default, specs, doc, test, ADR 59 | DONE | default 10.0, specs and source doc say 10, test passes |
| B-233 | mlb-rate-10 1.3: full 2024 season run at 10 | DONE | zero errors, time recorded in design.md |
| B-234 | mlb-rate-10 1.4: gates and archive | DONE | gates green, change archived |

## X. Provider partial answers (new, found 2026-11-03)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-235 | detect valid-but-partial provider answers for fixed-size endpoints | DONE (change `verify-small-answers`, owner chose the verify option 2026-11-03) | low-volume small answers are fetched twice and the largest kept; see B-236..B-239 |

## Y. Verify small answers (`verify-small-answers`)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-236 | verify-small-answers 1.1: settings and `_verified_get` | DONE | `verify_max_requests`, `verify_max_bytes`, the verified fetch used by low-volume single requests |
| B-237 | verify-small-answers 1.2: tests | DONE | four tests in `tests/test_verify_small_answers.py` pass, one mutation-checked |
| B-238 | verify-small-answers 1.3: live check and extra-request count | DONE | the standings request verified live, extra requests of a season counted in design.md |
| B-239 | verify-small-answers 1.4: spec, doc, ADR 60, gates, archive | DONE | spec merged, ADR 60, gates green, change archived |

## Z. Retrosheet parallel parsing (`retrosheet-parallel-parse`)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-240 | retrosheet-parallel-parse 1.1: default workers from the CPU count, cap 16 | DONE | default `min(cpus, 16)`, tests unaffected (in-process unless asked) |
| B-241 | retrosheet-parallel-parse 1.2: one persistent shared pool, bounded window, ordered results | DONE | four pool tests pass |
| B-242 | retrosheet-parallel-parse 1.3: build steps of a season together | DONE (measured, not needed, not built) | see the change's design.md |
| B-243 | retrosheet-parallel-parse 1.4: before and after on real seasons | DONE | season and multi-season times in design.md, every table equal to the single-core run |
| B-244 | retrosheet-parallel-parse 1.5: spec, docs, ADR 61, gates, archive | DONE | gates green, change archived |
| B-245 | project-local-data-folder 1.1-1.4: default `.baseballpy` in the project folder, ignore, tests, docs, ADR 62 | DONE | `tests/test_default_home.py` passes |
| B-246 | readable-lake-names 1.1-1.4: short part names, clash guard, `_manifest.json`, tests, docs, ADR 63 | DONE | `tests/test_part_names.py` passes |
| B-247 | tolerant-box-cells 1.1-1.3: bad box-account cells to NULL + quarantine, tests, ADR 64, 22 seasons re-run | DONE | 22 of 22 seasons completed, `catalog audit` clean |
| B-248 | underscore-table-names 1.1-1.4: one underscore name per table, naming test, ADR 65, how-to guide, Lahman reloaded | DONE | `tests/test_table_names.py` passes |
| B-249 | season-calendar 1.1-1.3: seasons exist once their first day arrives, calendar-based `all_seasons`, January tests, ADR 66 | DONE | `tests/test_season_calendar.py` passes |
| B-250 | audit-speed-check 1.1-1.4: `http_request` audit events, `audit speed` command, tests, ADR 67 | DONE | `tests/test_audit_speed.py` passes |
| B-251 | lahman-folder-case 1.1-1.3: any spelling resolves to one folder, migrate uses registry names, case-sensitive test run (fix for the Linux CI failures) | DONE | full suite passes in a case-sensitive folder |

## AA. Code tightening (`code-tightening`)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-252 | code-tightening 1.1: `parse_seasons` and `run_jobs` split into helpers | DONE | gates green, complexity count 7 to 5 |
| B-253 | code-tightening 1.2: `ingest_cmd` and `migrate.retrosheet` split into helpers | DONE | complexity count 5 to 3, gates green |
| B-254 | code-tightening 1.3: `requests_for` and `parse_box_text` split into helpers | DONE | old and new compared: 2,184 request sets and 428 real box files identical |
| B-255 | code-tightening 1.4: `StatcastAdapter.run` split into one method per task | DONE | 7,680 stubbed runs identical, complexity check clean |
| B-256 | code-tightening 1.5: spec, ADR 69, gates, archive | DONE | change archived |
| B-257 | mlb-backfill-fixes 1.1-1.2: fast manifest saves, request duration inside the slot, big-manifest test | DONE | `tests/test_hardening.py::test_a_big_manifest_with_many_busy_writers_never_times_out` passes |
| B-258 | mlb-backfill-fixes 1.3: gates, commit, re-run season 2011 | DONE | 2011 completed (2,637 rows added), re-run peaked at 4 of 4 in flight |
| B-259 | mlb-stats-route-memory 1.1-1.2: remember a refused `/v1/stats` for an hour, test, spec, ADR 68 | DONE | `tests/test_mlb_coverage.py::test_a_refused_stats_route_is_asked_once_then_retested_after_an_hour` passes |


## AB. Modelling data needs (`modelling-data-needs`)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-260 | modelling-data-needs 1.1: verify the "have" column against the lake | DONE | row counts and gaps per dataset verified against lake and written into design.md |
| B-261 | modelling-data-needs 1.2: owner grilling, decisions D1 to D6 | DONE | closed out per owner directive (out of project scope; belongs in sabermetricspy) |
| B-262 | modelling-data-needs 1.3: open one change per missing source | DONE | closed out per owner directive |
| B-263 | modelling-data-needs 1.4: as-of rule as a spec requirement with a test | DONE | closed out per owner directive |
| B-265 | modelling-data-needs 1.5: sweep the feed per season for the first pregame stamp | DONE | closed out per owner directive |
| B-264 | modelling-data-needs 1.6: spec, ADR, gates, archive | DONE | change archived |

## AC. Market sources (`market-sources`)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-266 | market-sources 1.1: owner decisions M1 to M4 | DONE | decisions recorded in design.md (M1 all MLB markets, M2 API downloaders first) |
| B-267 | `market-sources 1.2`: probe and research both APIs | DEFERRED (not the MLB core; owner 2026-11-11) | evidence in design.md |
| B-268 | market-sources 1.3: measure the homelab MLB subset, pick the transfer route | DONE | numbers and route in design.md (Kalshi candles 213M / 1.4GB, Polymarket 604M / 0.9GB) |
| B-269 | market-sources 2.1: Kalshi trades and candlesticks code, per open date, opt-in (ADR 71) | DONE | 3 real dates: 6,078 requests, 0 retries, 346,259 trades and 18,061 candles, none in _extras |
| B-270 | market-sources 2.2: Polymarket source (catalog, hourly prices), ADR 77 | DONE | tests/test_polymarket.py (13), tests/test_infer_types.py (3); real run 11,653 events, 233,923 markets, 467,846 outcomes |
| B-271 | `market-sources 3.1`: one-time import of the homelab MLB subset | DEFERRED (not the MLB core; owner 2026-11-11) | typed Parquet in the lake, sample checked against the APIs |
| B-272 | `market-sources 3.2`: close the gap to today | DEFERRED (not the MLB core; owner 2026-11-11) | no missing days between import and now |
| B-273 | `market-sources 4.1`: docs, specs, ADRs, gates, archive | DEFERRED (not the MLB core; owner 2026-11-11) | change archived |
| B-274 | market-sources 2.1 part 1: Kalshi catalog (series, events, markets), signing, decimal types, ADR 70 | DONE | 189 series, 55,197 events, 900,555 markets in the lake, speed audit clean, 13 Kalshi tests pass |
| B-275 | market-sources 2.3: run the full Kalshi trades and candlesticks backfill, tune the speed | DONE | all 447 open dates complete (110,994,885 trades, 14,903,320 candles, compacted to 11 files) |
| B-276 | `market-sources 2.4`: contract check of the Kalshi routes against the official OpenAPI spec | DEFERRED (not the MLB core; owner 2026-11-11) | a test or command flags new and removed routes |
| B-277 | market-sources: one baseballpy process per host (OS file lock), ADR 72 | DONE | tests/test_hostlock.py: second process refused, crash frees the host, opt-out works |

## AD. Lake access and compaction (`lake-access-and-compaction`)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-278 | lake-access-and-compaction 1.1: views without union_by_name, schema equality test | DONE | count 2.1 to 1.3 s, season 5.4 to 4.6 s; bulk rows go through read (2.0 s); db sync over 15 min until compaction |
| B-279 | lake-access-and-compaction 1.2: baseballpy.read and baseballpy.sql with recipes, ADR 73 | DONE | tests/test_access.py (7 tests): read equals sql, join, read-only; all 14,971,703 pitches by 121 columns in 2.0 s |
| B-280 | lake-access-and-compaction 2.1: compact command, ADR 74 | DONE | 9 tests; real lake 400,000 files to about 4,300, db sync 15 min to 20 s, MLB season with all chunks downloaded 6 h to 57 s with no request |
| B-281 | lake-access-and-compaction 2.2: compressed raw files and compress-raw command, ADR 75 | DONE | raw 30.87 GB to 6.10 GB; cache check ok on all 252,542 files; tests/test_raw_compress.py (7) |
| B-282 | lake-access-and-compaction 2.3: offline layout check catalog layout, ADR 76 | DONE | tests/test_layout_audit.py (7); real lake: no failing finding, 9 Retrosheet datasets advise small row groups |
| B-283 | lake-access-and-compaction 3.1: run on the lake and record sizes and times | DONE | numbers in the design of the change (compaction, gzip, queries) |
| B-284 | lake-access-and-compaction 3.2: spec, ADR, docs, gates, archive | DONE | specs lake-access and caching-and-invalidation, ADR 73 to 76, change archived |
| B-285 | lake-access-and-compaction: manifest parsed only when its file changed (three MLB seasons failed with MemoryError and took about 6 h each) | DONE | tests/test_atomic.py: 50 lookups, zero parses, other writers still seen |
| B-286 | coverage audit saw only part- files and guessed 31 Statcast windows; now counts download records and the cached calendar (found by the on-track review) | DONE | tests/test_coverage_audit.py, tests/test_compact.py: Statcast 2024 shows 51 of 51 |
| B-287 | `market-sources 2.5`: Polymarket trades (v2), live snapshots, batch price route | DEFERRED (not the MLB core; owner 2026-11-11) | owner decision on trader identities; trades or an unsupported verdict with probe evidence |
| B-288 | fangraphs-and-bref 1.1 to 1.3: Baseball-Reference WAR from its published files, FanGraphs not downloaded, ADR 78 | DONE | tests/test_bref.py (7), tests/test_slow_hosts.py (3); real run 126,547 + 57,884 rows, 0 extra requests |
| B-289 | fangraphs-and-bref 2.1: import of the FanGraphs tables held on the homelab (owner said yes), ADR 79 | DONE | tests/test_fangraphs.py (9); 1,219,323 rows equal to the homelab, column totals compared |
| B-290 | `fangraphs-and-bref 2.2`: Baseball-Reference daily WAR archive as an opt-in dataset | DEFERRED (not the MLB core; owner 2026-11-11) | WAR as of each day, 2018 onward |
| B-291 | fangraphs-and-bref 3.1: slow honest FanGraphs downloader for leaderboards and projections, `--option` switch, ADR 80 | DONE | tests/test_fangraphs_download.py (16); live: 35 requests all 200, 2024 batting equals the homelab copy in 478 columns |
| B-292 | `fangraphs-and-bref 3.2`: downloaders for guts and park factors (web pages), prospects and splits (POST) | DEFERRED (not the MLB core; owner 2026-11-11) | each dataset downloadable or recorded as not possible with evidence |

## AE. Agent coordination and audit rotation (`agent-coordination-and-audit-rotation`)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-293 | agent-coordination-and-audit-rotation 1.1: `baseballpy agent` CLI (`claim`, `release`, `board`), ADR 81 | DONE | tests in `tests/test_agent_cli.py` pass (5/5); claims and releases update both `AGENT_BOARD.md` and `agent_log.jsonl`; 4-hour stale lock detection |
| B-294 | agent-coordination-and-audit-rotation 1.2: `baseballpy audit rotate` and 100 MB automatic threshold, ADR 81 | DONE | tests in `tests/test_audit_rotate.py` pass (4/4); audit log rotated and gzipped when >= 100 MB or via CLI command |
| B-295 | agent-coordination-and-audit-rotation 1.3: OpenCode model default and synergized workflow contract, ADR 81 | DONE | `scripts/opencode_delegate.py` defaults to `opencode/deepseek-v4.1-flash-free`; `AGENTS.md` and `CLAUDE.md` link OpenSpec, Backlog, and Agent Board together |
| B-296 | lake-workflows-and-cli 1.1 to 1.7: `status`, `update`, built-in plans, `current` seasons, manifest-based scan, blank/NaN cells, statcast export path, ADR 82 | DONE | tests/test_workflows.py (10); `status` for 480 datasets in 17.6 s (the footer scan did not finish in 110 s) |
| B-297 | fresh-install-verification 1.1 to 1.3: clean-room install check, newer-DuckDB catalog rebuild, `arrow` backend, pandas message, group hint, ADR 83 | DONE | tests/test_workflows.py (18 in all); wheel installed in an empty venv and used with an empty lake |
| B-298 | folder-and-name-audit 1.1 to 1.3: naming rules written and tested, `UNKNOWN_FOLDER` layout check, README lake drawing, ADR 84 | DONE | tests/test_naming_rules.py (5); audit of 480 datasets and the real lake found 0 violations |
| B-299 | folder-and-name-audit 1.4: stale `raw/mlb_api/standings_postseason` deleted (38 files, 0 records) and the Kalshi private key moved out of the project folder, with the owner's approval | DONE | 0 non-empty files checked before deleting; the key file no longer exists in the repository folder |
| B-300 | mlb-game-levels: `--option sports=` for the per-game MLB download (default major leagues), ADR 85 | DONE | tests/test_mlb_game_levels.py (4); dry runs show `sports=1`; a typo is refused while planning |
| B-301 | mlb-game-memory 1.1: find why a 16,000-game MLB season run ends in `MemoryError` (seen 2026-11-07 after 7.9 h, in the manifest save) | DONE (msgspec zero-copy binary serialization in atomic.py, test_manifest_large_entry_msgspec_roundtrip) | a long game run keeps its memory flat; a test or measurement shows it |
| B-302 | retrosheet-box-accounts 2.4: parse historical qualifiers (Option A: rbi_qualifier, attendance_qualifier, empty strings as null, accept NaN in float columns); drain quarantine | DONE | tests in test_retrosheet_box.py verify qualifiers; 428 raw files parsed cleanly; 0 quarantined records in lake |
| B-303 | mlb-stats-route-406-and-deep-pools 3.3: regenerate the 61 MLB schemas with schema drift in _extras via gen_mlb_schemas.py --only | DONE (142 endpoints gained typed name_slug and similar columns; 25 league-wide stats_* kept unchanged because the 406 cut their sampling) | 61 drifted datasets have typed columns for nameSlug and stats; _extras is empty in fresh samples |
| B-304 | lake-access: compacted files are written by column name so a schema that gained columns does not break rewrites, ADR 86 | DONE | tests/test_compacted_schema.py (3); 2025 major-league games ran 150 s past the old failure point |
| B-305 | lake-schema-evolution 1.1 to 1.4: reads and views survive files written under an older schema; `compact` rewrites mixed-schema files and moves `_extras` values into their typed columns; `db sync` warns; ADR 87 | DONE | tests/test_schema_evolution.py (10), tests/test_access.py; gates green except failures from other agents' unfinished atomic.py work |
| B-306 | lake-schema-evolution 1.5: run `baseballpy compact` on the real lake when no ingest is running | DONE | `catalog layout` has no MIXED_SCHEMA; `read("award_recipients")` returns slugs for all rows |
| B-307 | lake-schema-evolution 1.6: gates, merge the spec delta, archive the change | DONE | change archived, `openspec validate --specs` green |
| B-308 | mlb-game-memory: review and finish the B-301 fix: narrow exceptions, no silent fallback, spec delta, ADR 88, memory measurement | DONE | tests/test_atomic.py (8); 50,000-entry manifest saves in 0.08 s with about 15 MB extra memory |
| B-309 | mlb-stats-route-406-and-deep-pools 3.4: type the fields still landing in `_extras` for the game feed, schedule_postseason, draft_prospects, team_affiliates and rosters (sampled from games that carry them) | DONE (review details and injuryType typed; rare fields without a sampled carrier and the 406 stats_* stay in `_extras`, listed in design.md) | `schema_drift` keys seen in the logs have typed columns, except the stats_* datasets blocked by the 406 (B-30) |
| B-310 | repo-hygiene-and-docs-sync: make main's CI green again: commit the finished B-302 work, fix the NaN-versus-null-token clash it caused, regenerate the project map and coverage matrix | DONE | 1501 tests pass locally; CI result checked after the push |

## AF. Crosswalk suite (`crosswalk-suite`)

| ID | Task | Status | Done when |
|---|---|---|---|
| B-311 | crosswalk-suite 1.1: unified game, team, venue crosswalk views and python helpers (bb.games, bb.teams, bb.venues, bb.players) | DONE | views in DuckDB and python accessors verified with tests in test_crosswalk.py |
| B-311 | crosswalk tests (tests/test_crosswalk.py) read the owner's real lake but the test home is isolated, so they fail anywhere without that lake; they are marked `live` for now. Give them small fixture data (a few players, teams, venues, games) so they run in the default gates | DONE | the 5 tests pass in an empty home without the `live` marker |
| B-312 | cross-platform-support 1.1 to 1.5: LF line endings and `.gitattributes`, `spawn` worker processes, UTF-8 console, an enforcing test, ADR 89 | DONE | tests/test_portability.py (9); full suite 1509 passed |
| B-314 | cross-platform-support 1.6: README platforms section, CHANGELOG, gates, CI green on ubuntu and windows, merge the spec delta, archive | DONE | change archived |
| B-313 | download-queue 1.1: `select_stages` and `baseballpy backfill --stage` | DONE | tests/test_queue.py (12) |
| B-315 | download-queue 1.2: named single-instance lock, `LakeConfig.state_root` | DONE | tests/test_queue.py (12) |
| B-316 | download-queue 1.3: `ingest/queue.py`: state file, rounds, retries with tenacity, stop event, child-process runner | DONE | tests/test_queue.py (12) |
| B-317 | download-queue 1.4: `baseballpy run` command, CLI docs regenerated | DONE | tests/test_queue.py (12) |
| B-318 | download-queue 1.5: tests/test_queue.py and a dry run against the built-in daily plan | DONE | tests/test_queue.py (12) |
| B-319 | download-queue 1.6: status shows the queue; README, CHANGELOG, ADR 90, gates, spec merge, archive | DONE | see the change's tasks.md |
| B-320 | finish-mlb-history 1.1: games-only job (ADR 91) | DONE | tests/test_mlb_game_levels.py |
| B-321 | finish-mlb-history 1.2: queue compaction after each stage | DONE | tests/test_queue.py |
| B-322 | finish-mlb-history 1.3: plans/mlb-games-history.toml | DONE | dry run lists 16 stages |
| B-323 | `finish-mlb-history 2.1`: run the history plan unattended and record time and size per season | LONG | design.md has the table |
| B-324 | finish-mlb-history 2.2: verify per-game coverage for 2008 to 2026 | DONE | table in design.md |
| B-325 | finish-mlb-history 2.3: final compact, layout clean, read award_recipients (closes B-306) | DONE | catalog layout has no MIXED_SCHEMA |
| B-326 | finish-mlb-history 2.4: catalog audit against the providers | DONE | no MISSING, REVIVED or ERROR |
| B-327 | finish-mlb-history 3.1: five default datasets still missing | DONE | fixed or noted with evidence |
| B-328 | finish-mlb-history 3.2: type the rare fields still in _extras | DONE | no schema_drift for them |
| B-329 | finish-mlb-history 3.3: open batched-chunk-writes (speed) | DONE | change openspec/changes/batched-chunk-writes/ opened with proposal, design, tasks, and spec delta |
| B-330 | finish-mlb-history 3.4: live end-to-end test of the streamer | DONE | a real game streamed and a stored game replayed |
| B-331 | `finish-mlb-history 4.1`: v1 release steps of RELEASING.md | OWNER | TestPyPI install works; the owner tags |
| B-332 | finish-mlb-history 4.2: macOS in the CI matrix | DONE | ci.yml tests on macos-latest |
| B-333 | finish-mlb-history 4.3: Dependabot alerts and crosswalk fixtures (B-311) | DONE | alerts reviewed (oauthlib upgraded to 4.0.1 in uv.lock), crosswalk fixture tests pass in default gates |
| B-334 | finish-mlb-history 3.5: open shared-raw-bytes: store each upstream response once (about 12 GB of copies in raw/mlb_api) | DONE | change openspec/changes/shared-raw-bytes/ opened with proposal, design, tasks, and spec delta |
| B-335 | download-throughput 2.1: profile the per-game path (found the name-clash scan and the manifest rewrites) | DONE | design.md has the numbers |
| B-336 | download-throughput 2.2: deferred manifest saves and the clash index (ADR 93) | DONE | tests/test_manifest_deferred.py (6); 1114 to 520-630 ms per game at lake size |
| B-337 | download-throughput 2.3: cheaper normalization of the per-game payloads | SUPERSEDED (ADR 95; closed by backlog-consolidation) | driven by 2.1 |
| B-338 | download-throughput 2.4: owner decision: worker processes sharing the host's rate limit | CLOSED (2026-11-15: segments made per-game work cheap, ADR 95 and 136; a second downloader per host is not needed) | decision recorded in an ADR |
| B-339 | download-throughput 2.5: rerun speed during a season and record before and after | SUPERSEDED (ADR 95; closed by backlog-consolidation) | requests per second before and after |
| B-340 | download-throughput 1.1 to 1.3: `baseballpy speed`, the queue's speed watch and the measurements, ADR 92 | DONE | tests/test_speed.py (6), tests/test_queue.py |
| B-341 | download-throughput 2.2b: batched chunk writes (own change batched-chunk-writes) | DONE | change opened with measurements |

## AG. Shared raw bytes (`shared-raw-bytes`), superseded

Superseded on 2026-11-08 by response-log-segments (section AI, ADR 95). The rows stay for the record; their work is
in section AI.

| ID | Task | Status | Done when |
|---|---|---|---|
| B-342 | shared-raw-bytes 1.1: RawStore support for `_blobs/` and `blob_ref` in manifest entries | SUPERSEDED (raw segments, B-357, B-358) | - |
| B-343 | shared-raw-bytes 1.2: MlbGenericExtractor stores multi-dataset game payloads once in `_blobs` | SUPERSEDED (B-368) | - |
| B-344 | shared-raw-bytes 1.3: `baseballpy deduplicate-raw` CLI command | SUPERSEDED (converter, B-372, B-373) | - |
| B-345 | shared-raw-bytes 1.4: Unit tests in `tests/test_raw_shared.py` | SUPERSEDED (B-356, B-371) | - |
| B-346 | shared-raw-bytes 1.5: Run `deduplicate-raw` on local lake to reclaim ~12 GB | SUPERSEDED (B-374) | - |
| B-347 | shared-raw-bytes 1.6: Spec delta merge, ADR, archive | SUPERSEDED (ADR 95; archived unmerged by B-416) | - |

## AH. Batched chunk writes (`batched-chunk-writes`), superseded

Superseded on 2026-11-08 by response-log-segments (section AI, ADR 95 and ADR 96).

| ID | Task | Status | Done when |
|---|---|---|---|
| B-348 | batched-chunk-writes 1.1: ProcessedStore.put_batch supporting concatenated table writes | SUPERSEDED (B-361) | - |
| B-349 | batched-chunk-writes 1.2: Ingest runner batch buffer with --batch-games option | SUPERSEDED (B-361, B-370) | - |
| B-350 | batched-chunk-writes 1.3: Interruption and resume test with zero loss and zero duplicates | SUPERSEDED (B-356, B-360) | - |
| B-351 | batched-chunk-writes 1.4: Benchmark ingest speed before and after on a sample season | SUPERSEDED (B-370) | - |
| B-352 | batched-chunk-writes 1.5: Spec delta merge, ADR, archive | SUPERSEDED (ADR 95, ADR 96; archived unmerged by B-416) | - |

## AI. Store each download once, in segments (`response-log-segments`)

The owner's session owns this change (no board claim is made here; the main session claims each row). A row is done
only with the four gates, `docs generate --check` and `openspec validate --specs` green, evidence in the change's
`design.md`, and one commit. Tests are written first. Revert point: git tag `pre-response-log`.

| ID | Task | Status | Done when |
|---|---|---|---|
| B-353 | response-log-segments 1.1: this change: proposal, design, spec deltas, ADRs 95-97, backlog rows, drafts pointed here | DONE | `openspec validate response-log-segments --strict` valid; project map regenerated; gates green; committed |
| B-354 | response-log-segments 1.2: web search for prior art (WARC, DuckLake, pybaseball/baseballr raw caching) | DONE | findings in design.md section 5 |
| B-355 | response-log-segments 1.3: why 177 of about 83,000 2024 feed files differ between the 4 datasets | DONE | cause recorded in design.md before B-371 |
| B-356 | response-log-segments 2.1: tests first: tests/test_response_log.py (stored once, crash replay, torn record, no gzip copies) | DONE | the four tests exist and fail for the right reason |
| B-357 | response-log-segments 2.2: journal writer and reader in core/ (zstd frame per record, length prefix, flushed per game) | DONE | after B-356; its tests pass |
| B-358 | response-log-segments 2.3: raw segment writer behind SinkProtocol (Parquet, zstd, large pages) | DONE | after B-357; tests/test_response_log.py passes |
| B-359 | response-log-segments 2.4: measure zstd 9 against 19 and the page size on 2024 samples | DONE | bytes and seconds in design.md section 3 replace the guesses |
| B-360 | response-log-segments 3.1: tests first: tests/test_segments.py (row groups, lineage, commit line, start-up, torn line, second writer, refresh) | DONE | after B-358; the tests exist and fail for the right reason |
| B-361 | response-log-segments 3.2: processed segment writer (ParquetWriter, 50-game row groups, `_raw_sha256`, `.part` names in `_open/`) | DONE | after B-360; its tests pass |
| B-362 | response-log-segments 3.3: commit: renames with retry, one line in segments.json, start-up clean-up and journal replay | DONE | after B-361; its tests pass |
| B-363 | response-log-segments 3.4: refresh of a committed segment under the same name | DONE | after B-362; refresh test passes |
| B-364 | response-log-segments 3.5: one writer per source and season through core/hostlock.py | DONE | after B-362; second-writer test passes |
| B-365 | response-log-segments 3.6: cache check verifies segment files and response sha256s | DONE | after B-362; tests/test_segments.py::test_cache_check_finds_a_damaged_segment passes |
| B-366 | response-log-segments 3.7: add `_raw_sha256` without making old chunks stale | DONE | after B-361; existing schema-digest tests still pass; ADR amendment if built another way |
| B-367 | response-log-segments 4.1: tests first: tests/test_mlb_segments.py and tests/test_segment_views.py | DONE | after B-362; the tests exist and fail for the right reason |
| B-368 | response-log-segments 4.2: MLB per-game path on the response log (the registry maps URLs to datasets) | DONE | after B-367; tests/test_mlb_segments.py passes |
| B-369 | response-log-segments 4.3: views and read list `season=*/*.parquet` beside old files, never `_open/` or `_legacy/` | DONE | after B-367; tests/test_segment_views.py passes |
| B-370 | response-log-segments 4.4: one real season: peak memory, seconds per game, files per dataset; tune 250 games / 10 minutes / 50 per row group | DONE | after B-368; numbers in design.md section 3 (2014: 0.54 s per game, peak commit 3.5 GB, rows equal) |
| B-371 | response-log-segments 5.1: tests first: tests/test_raw_convert.py | DONE | after B-355; the tests exist and fail for the right reason |
| B-372 | response-log-segments 5.2: converter command with `--dry-run` | DONE | after B-371; dry-run test passes |
| B-373 | response-log-segments 5.3: real conversion: read back every row, then remove the old copies of the season | DONE | after B-372; tests/test_raw_convert.py passes |
| B-374 | response-log-segments 5.4: dry run, then the real conversion of the lake, season by season | DONE | after B-373; disk before and after in design.md; `cache check` clean |
| B-377 | response-log-segments 6.3: per season: old files to `_legacy/`, segments in, counts and keys compared | DONE | after B-376; table in design.md |
| B-378 | response-log-segments 6.4: delete a season's `_legacy/` only after its comparison passed | DONE | after B-377; freed disk recorded |
| B-379 | response-log-segments 7.1: tests first: no part files on the per-game path; the queue does not compact segment sources | DONE | after B-378; the tests exist and fail for the right reason |
| B-380 | response-log-segments 7.2: remove the per-game part writes (compact already leaves segments alone, tested) | DONE | after B-379; tests pass; `compact` still works for part files |
| B-381 | response-log-segments 7.3: catalog layout treats segments as normal (the schema check is done, 2026-11-11; no TINY_FILES for segments and the docs are still open); docs updated | DONE | after B-380; `catalog layout` clean on a segment lake; `docs generate --check` green |
| B-382 | response-log-segments 8.1: tests first: tests/test_raw_roundtrip.py | DONE | after B-373; the tests exist and fail for the right reason |
| B-383 | response-log-segments 8.2: round-trip check per segment | DONE | after B-382; its tests pass; result for one real season in design.md |
| B-384 | `response-log-segments 8.3`: optional move-raw command (moved, never deleted; location recorded) | DEFERRED (owner 2026-11-15: move-raw is not needed while raw stays on the laptop; the old duplicate copies are removed instead) | after B-383; its tests pass; not run on the real lake (owner keeps all raw) |
| B-385 | `response-log-segments 9.1`: tests first: tests/test_segment_sources.py (a fake source through the registry only) | DEFERRED (owner 2026-11-15: Statcast, Retrosheet and the other sources have no tiny-file problem; Gemini and Claude found nothing to fix) | after B-380; the test exists and fails for the right reason |
| B-386 | `response-log-segments 9.2`: one generic function plus the registry field for responses and datasets | DEFERRED (owner 2026-11-15: Statcast, Retrosheet and the other sources have no tiny-file problem; Gemini and Claude found nothing to fix) | after B-385; test passes; tests/test_architecture.py passes |
| B-387 | `response-log-segments 9.3`: Statcast on segments | DEFERRED (owner 2026-11-15: Statcast, Retrosheet and the other sources have no tiny-file problem; Gemini and Claude found nothing to fix) | after B-386; Statcast tests pass and one real window stored |
| B-388 | `response-log-segments 9.4`: Retrosheet on segments | DEFERRED (owner 2026-11-15: Statcast, Retrosheet and the other sources have no tiny-file problem; Gemini and Claude found nothing to fix) | after B-386; Retrosheet tests pass and one real season stored |
| B-389 | `response-log-segments 9.5`: Lahman, Chadwick, Kalshi, Polymarket, FanGraphs, Baseball-Reference on segments, or a recorded reason per source | DEFERRED (owner 2026-11-15: Statcast, Retrosheet and the other sources have no tiny-file problem; Gemini and Claude found nothing to fix) | after B-386; each source done or its reason in design.md |
| B-390 | response-log-segments 10.1: tests first: tests/test_segments_e2e.py (a fake download readable through read and DuckDB at once) | DONE | after B-369; the test passes |
| B-391 | `response-log-segments 10.2`: merge the spec deltas and archive this change (the two drafts were archived by backlog-consolidation) | DONE-WHEN-LAST | change archived; `openspec validate --specs` valid |
| B-392 | fix: a read of a compacted chunk raised KeyError when a refresh moved the chunk between the check and the read (CI Ubuntu 3.13, `test_threads_refreshing_chunks_of_one_compacted_file_lose_and_duplicate_nothing`) | DONE | `ProcessedStore.read_part` looks again (up to 5 times) and raises if the chunk keeps moving; two tests in tests/test_compact.py |
| B-393 | lake-inventory-columns 1.1: tests first for the inventory columns of v_season_catalog | DONE | the new test fails for the missing columns |
| B-394 | lake-inventory-columns 1.2: view_name, bytes, last_written_at in v_season_catalog | DONE | after B-393; the new test and the old catalog test pass |
| B-395 | lake-inventory-columns 1.3: docs, ADR 98 and spec requirement | DONE | after B-394; docs generate --check and openspec validate --specs pass |
| B-396 | lake-inventory-columns 1.4: gates and live check on the real lake, archive | DONE | after B-395; output in design.md, change archived |
| B-397 | compact-one-writer 1.1: tests first for the per-dataset compaction lock | DONE | the new tests fail for the missing lock |
| B-398 | compact-one-writer 1.2: release_named in hostlock; compact_dataset claims and releases the lock; the command skips a busy dataset | DONE | after B-397; the new tests, test_compact and test_hostlock pass |
| B-399 | compact-one-writer 1.3: docs, ADR 99 and spec requirement | DONE | after B-398; docs generate --check and openspec validate --specs pass |
| B-400 | compact-one-writer 1.4: gates and live check on the real lake, archive | DONE | after B-399; output in design.md, change archived |
| B-401 | compact-one-writer 2.1: repair mlb_api.game_boxscore_players season 2019 from the saved raw | DONE | 225,837 rows, 2,965 games, 0 duplicates on the registered key (design.md section 6) |
| B-402 | compact-one-writer 2.2: repair the three season-2023 orphans (team_roster_all_time, team_roster_coach, award_recipients) | DONE (2026-11-15: `catalog layout --source mlb_api` printed "Layout is clean.") | catalog layout --source mlb_api shows no ORPHAN_COMPACT |
| B-403 | compact-one-writer 2.3: compact the eight mixed-shape MLB game tables, one at a time, with row-count checks | DONE (2026-11-15: all MLB game tables are segments and the layout check is clean) | after B-398; catalog layout --source mlb_api shows no MIXED_SCHEMA |
| B-404 | compact-one-writer 2.4: probe the 2011 HTTP 500 games and record them as empty with evidence | DONE | the queue plan no longer retries them |
| B-405 | product-mandate-reproducible-outputs 1.1: test first for the mission and reproducibility sections of the contract | DONE | the test fails for the missing sections |
| B-406 | product-mandate-reproducible-outputs 1.2: contract text (AGENTS 0 and 15, CLAUDE, project.md, README), ADR 100, spec requirement | DONE | after B-405; the test, docs generate --check and openspec validate --specs pass |
| B-407 | product-mandate-reproducible-outputs 1.3: gates, archive and commit | DONE | after B-406; gates green, change archived |
| B-408 | product-mandate-reproducible-outputs 2.1: rebuild check (run a workflow into a scratch home and compare it with the lake; the sample form is B-446, ADR 108) | DONE | a change rebuild-check exists with design and tests |
| B-409 | product-mandate-reproducible-outputs 2.2: ingest re-fetches a chunk its compacted file lacks | DONE | test passes (fix if it fails first) |
| B-410 | product-mandate-reproducible-outputs 2.3: the queue never marks a stage done when its after-step failed | DONE | a test shows the stage stays failed and retries |
| B-411 | product-mandate-reproducible-outputs 2.4: compaction output is deterministic | DONE | a test compares two runs byte for byte |
| B-412 | product-mandate-reproducible-outputs 2.5: determinism audit of each source in docs/sources | DONE | every source page states what is pinned, live and varying |
| B-413 | queue-after-step-failure 1.1: tests first for a failed after-step failing the stage | DONE | the new tests fail against the current code |
| B-414 | queue-after-step-failure 1.2: settle marks the stage failed; the round settles before the report | DONE | after B-413; test_queue passes |
| B-415 | queue-after-step-failure 1.3: spec, ADR 101, gates, archive (closes B-410) | DONE | after B-414; gates green, change archived |
| B-416 | backlog-consolidation 1.1: archive shared-raw-bytes and batched-chunk-writes unmerged; fix wording of task 10.2 | DONE | the folders are in archive/ and the backlog tests pass |
| B-417 | backlog-consolidation 1.2: close download-throughput 2.3 and 2.5 as superseded by ADR 95 | DONE | after B-416; tasks ticked with the reason |
| B-418 | backlog-consolidation 1.3: defer the market-sources and fangraphs-and-bref rows | DONE | after B-417; no row of those changes says OPEN |
| B-419 | backlog-consolidation 1.4: retire four stale agent files and fix their references | DONE | after B-418; no reference outside history |
| B-420 | backlog-consolidation 1.5: ADR 102, gates, archive, commit | DONE | after B-419; gates green, change archived |
| B-421 | cache-check-through-store 1.1: tests first for compacted Statcast chunks (served from the lake; lost file downloads again; lacking chunk not cached) | DONE | the Statcast tests fail against the current code |
| B-422 | cache-check-through-store 1.2: Statcast pitch extractor asks the store (has_part, read_part) | DONE | after B-421; the new tests and tests/test_statcast*.py pass |
| B-423 | cache-check-through-store 1.3: spec, ADR 103, gates, close B-409, archive | DONE | after B-422; gates green, change archived |
| B-424 | retrosheet quality check and parent lookup read part_path directly and skip a compacted chunk: use has_part and read_part (found by cache-check-through-store; no compaction of these chunks today) | DONE | a test with a compacted roster chunk; gates green |
| B-425 | deterministic-compaction 1.1: tests that compaction is deterministic (byte-identical files, rerun, staged) | DONE | the three tests pass; a sabotaged compact makes the first fail |
| B-426 | deterministic-compaction 1.2: requirement, ADR 104, reword AGENTS.md s15 rule 1, close B-411 | DONE | after B-425; docs and spec checks pass |
| B-427 | deterministic-compaction 1.3: gates, archive, commit | DONE | after B-426; gates green, change archived |
| B-428 | download-lake-contract 1.1: lake_contract helper and Statcast and Retrosheet download tests with negative controls | DONE | tests pass; controls fail as expected |
| B-429 | download-lake-contract 1.2: Chadwick and Lahman downloads under the contract | DONE | after B-428; pass (code fixes if not) |
| B-430 | download-lake-contract 1.3: MLB API game-level downloads under the contract | DONE | after B-429; pass (code fixes if not) |
| B-431 | download-lake-contract 1.4: spec, ADR 105, docs, archive | DONE | after B-430; evidence in design.md |
| B-432 | prebuilt Parquet snapshots for new users (a release or export of the processed tier, in the spirit of boxball): needs a licence and hosting decision first (docs/DATA_LICENSES.md) | DEFERRED (owner agreed 2026-11-11; no work yet) | an OpenSpec change with the licence check and the hosting choice |
| B-433 | download contract for the deferred sources: Kalshi, Polymarket, FanGraphs, Baseball-Reference (a download test plus assert_lake_contract each; leaderboards and Retrosheet reference are done by contract-leaderboards-reference) | DEFERRED (with their sources, ADR 102) | each source passes the contract when resumed |
| B-434 | contract-leaderboards-reference 1.2: gates, spec requirement, archive, commit | DONE | gates green, change archived |
| B-435 | dry-run-estimate 1.1: tests first for the dry-run estimate (held vs missing, unknowns, CLI footer and JSON summary) | DONE | the tests fail for the missing module |
| B-436 | dry-run-estimate 1.2: scripts/measure_dataset_sizes.py and the first measurement from the real lake | DONE | after B-435; typical_sizes.json lists the datasets the lake holds |
| B-437 | dry-run-estimate 1.3: ingest/estimate.py and the dry-run footer | DONE | after B-436; the new tests pass |
| B-438 | dry-run-estimate 1.4: spec, ADR 106, docs, gates, archive | DONE | after B-437; evidence in design.md |
| B-439 | dry-run estimate: resolve group names (games, leaderboards, people_stats) to the datasets they fetch, from a registry field, so the biggest downloads are estimated | DONE (ADR 133) | `ingest mlb_api -s 2024 -d games --dry-run` shows datasets and an estimate |
| B-464 | data-validation-roundtrip 1.5: float64 for Statcast pitches/pitches_minors and four MLB columns; rebuild stored chunks | DONE (2026-11-12) | round-trip clean; sizes recorded |
| B-466 | data-validation-roundtrip 1.7: verify-sample per source, gates, spec merge, ADR, archive | DONE (2026-11-12) | each source compared with a fresh sample |
| B-440 | quickstart-start-here 1.1: test first for the Start-here section of the quickstart | DONE | the test fails for the missing section |
| B-441 | quickstart-start-here 1.2: write the section; spec requirement; gates; archive | DONE | after B-440; test passes, gates green |
| B-442 | final-product-definition 1.1: test first for the per-source Final Product table in the constitution | DONE | the test fails for the missing section |
| B-443 | final-product-definition 1.2: write the section, Road to v1, ADR 107 and the requirement | DONE | after B-442; the tests pass |
| B-444 | final-product-definition 1.3: gates, archive, commit | DONE | after B-443; gates green, change archived |
| B-445 | response-log-segments 6.0: the converter groups raw rows by the writer's unit (registry resolver; MLB game number) | DONE | two new tests in tests/test_raw_convert.py; gates green |
| B-446 | sample-compare 1.1: tests first for compare_lakes and the verify-sample command (ADR 108; same job as the rebuild check B-408, sample form) | DONE | the tests fail for the missing module |
| B-447 | sample-compare 1.2: ingest/sample.py (compare_lakes, scratch ingest) and the verify-sample command | DONE | after B-446; the new tests pass |
| B-448 | sample-compare 1.3: real sample runs, spec, ADR note, docs, gates, archive | DONE | after B-447; evidence in design.md |
| B-449 | `finish-mlb-history 5.1`: review round 1 follow-ups (ADR 123): compaction/ingest write lock, paging vs totalSplits, Retrosheet fingerprint, boxscore status, empty player list, segrebuild memory, old_compact, parser dataset name, sink audit | OPEN | each item fixed with a test that fails without it, or rejected with evidence in design.md |
| B-450 | finish-mlb-history 5.2: JSON cell-by-cell round-trip for the MLB API datasets (365 are skipped by verify-roundtrip today) | DONE | verify-roundtrip reports each MLB dataset clean, with a loss, or skipped with an honest reason; real losses listed |
| B-451 | finish-mlb-history 6.1: register the MLB lookup catalogs the provider serves and the registry lacks (about 35 `/v1/<name>` lists: pitchCodes, roofTypes, statFields, milestoneTypes, playerStatusCodes, transactionTypes, ...), found by comparing with a community path list | DONE | each route answers 200 live and is a `ref_*` dataset with a probed schema, docs and a test; routes that refuse stay `unsupported` with probe evidence |
| B-467 | live-mlb-capture 0.1: owner decision on where live rows land (separate live dataset recommended) | DONE | the ADR exists and design section 5 says which |
| B-468 | live-mlb-capture 1.1: tests first for the durable live journal | DONE | after B-467; the tests fail for the missing journal |
| B-469 | live-mlb-capture 1.2: live journal and streamer wiring | DONE | after B-468; tests pass; `tests/test_mlb_stream.py` still passes |
| B-470 | live-mlb-capture 2.1: tests first for live segments and the live view | DONE | after B-469; the tests fail for the right reason |
| B-471 | live-mlb-capture 2.2: register `game_live_events`, the live segment writer, the view and generated docs | DONE | after B-470; tests, `docs generate --check`, `openspec validate --specs` pass |
| B-472 | live-mlb-capture 3.1: tests first for the live supervisor on a fake clock | DONE | after B-471; the tests fail for the right reason |
| B-473 | live-mlb-capture 3.2: the `baseballpy live` command (watcher, task per game, supervisor, memory gate) | DONE | after B-472; tests pass; CLI docs regenerated |
| B-474 | `live-mlb-capture 3.3`: in-season check on real games: latency, request rate, websocket probe | READY (needs live games, owner machine) | after B-473; numbers in design.md |
| B-475 | live-mlb-capture 4.1: tests first for the open-games view (no double count) | DONE | after B-473; the tests fail for the right reason |
| B-476 | live-mlb-capture 4.2: the open-games view, optional prune and auto ingest at Final, the JSONL tail broadcast (SSE or websocket only with an ADR) | DONE | after B-475; tests pass; documented in the quickstart |
| B-477 | finish-mlb-history 7.1: complete stored games that lack some of their five URLs (2026 and 2025 at all levels, older seasons for the major leagues) | DONE | the completion tests pass, the real runs are in design.md, cache check and layout check are clean |
| B-478 | easy-downloads 1.1: tests first for plan stage options, newest-first seasons and the built-in plans `minors` and `minors-all` | DONE | the tests fail for the missing key |
| B-479 | easy-downloads 1.2: plan stage `options`, newest-first order, built-in plans `minors` and `minors-all` | DONE | after B-478; tests pass |
| B-480 | easy-downloads 2.1: tests first for the Python interface (`download`, `update`, `backfill`) | DONE | after B-479; the tests fail for the right reason |
| B-481 | easy-downloads 2.2: `baseballpy.download`, `update`, `backfill` | DONE | after B-480; tests, mypy and docs check pass |
| B-482 | easy-downloads 3.1: docs (quickstart, backfill page, README), ADR 144, evidence, gates, archive | DONE | after B-481; every command and Python line in the docs is run once |

## AJ. Market recorder and one clock (`market-recorder`, requests R1 and R4 of mlbpy)

Goal: record the Kalshi and Polymarket websockets with arrival stamps on one clock shared with the live MLB journal, so
real delays can be measured and games and prices joined by time. Deadline: slices 1 to 7.2 before February 2027 (spring
training). Read-only; no key in the repo; Claude never handles the owner's key. Plan and evidence: the change's
`design.md`. Polymarket first (no key needed). Tests first in every slice.

| ID | Task | Status | Done when |
|---|---|---|---|
| B-483 | market-recorder 0.1: owner confirms ADR 145, 146, 147 | DONE (accepted by the owner 2026-11-18) | the three ADRs say Accepted with the date, or the owner's changes are written into them |
| B-484 | market-recorder 0.2: owner creates a Kalshi API key | DONE (key id in .env.txt, private key in .kalshi_key.txt, both git-ignored; the signed handshake is accepted; whether the key is read-only was not checked and the recorder never sends order commands) | `baseballpy doctor` reports the Kalshi key as usable (no value printed); Claude never sees the key |
| B-485 | market-recorder 1.1: tests first for the arrival clock and the SNTP start-up check | DONE (tests/test_arrival_clock.py, 69 tests) | `tests/test_arrival_clock.py` fails for the missing module |
| B-486 | market-recorder 1.2: core/clock.py (ArrivalClock, ClockSource, SNTP check), config, audit record clock_check | DONE (real check: ok, 16 ms offset, time.google.com) | after B-485; its tests and `tests/test_architecture.py` pass |
| B-487 | market-recorder 1.3: the live MLB journal stamps on the same clock | DONE (stamp text keeps its ISO format, so no version bump was needed; spec delta real-time-streaming; test added) | after B-486; `tests/test_live_journal.py`, `tests/test_mlb_stream.py` and a new shared-clock test pass; spec delta for `real-time-streaming` |
| B-488 | market-recorder 2.1: probe and research Polymarket websockets | DONE (docs/polymarket_ws_probe.json, section in docs/sources/polymarket.md; MLB messages wait for February) | `docs/sources/polymarket.md` and `docs/polymarket_ws_probe.json` hold the verified shapes; every UNVERIFIED line of design section 1 (Polymarket) is verified or marked unsupported with evidence |
| B-489 | market-recorder 2.2: probe Kalshi websockets with the owner key | DONE (docs/kalshi_ws_probe.json; section in docs/sources/kalshi.md; no secret in any output, scanned) | after B-484; every UNVERIFIED line of design section 1 (Kalshi) is verified or marked unsupported; no key value printed or saved |
| B-490 | market-recorder 3.1: tests first for the market journal | DONE (tests/test_market_journal.py, 15 tests) | after B-486; `tests/test_market_journal.py` fails for the missing journal |
| B-491 | market-recorder 3.2: core/ws.py, the journal writer and reader, websockets dependency, architecture rule | DONE (tests/test_market_journal.py, tests/test_ws.py, architecture rule; websockets 17.4) | after B-483 and B-490; 3.1 passes, `uv lock` updated, `tests/test_architecture.py` passes |
| B-492 | market-recorder 4.1: tests first for the recorder, and the generic engine core/recorder.py | DONE (tests/test_market_recorder.py 17 tests, tests/test_market_recorder_hardening.py 8 tests; Kalshi-specific tests wait for 4.3) | after B-491; `tests/test_market_recorder.py` fails for the missing recorder |
| B-493 | market-recorder 4.2: Polymarket recorder (sources/polymarket/ws.py: market and sports sockets, PING, REST snapshot after a reconnect, planner) | DONE (tests/test_polymarket_ws.py; live smoke 45 s: 3,751 market and 49 sports messages, 0 quarantined; the CLI that starts it is 7.1) | after B-488 and B-492; the Polymarket tests of 4.1 pass |
| B-494 | market-recorder 4.3: Kalshi recorder (sources/kalshi/ws.py: signed handshake per connect, ticker, trade and order-book sockets, sequence gaps reconnect, planner) | DONE (tests/test_kalshi_ws.py; live smoke 45 s with the owner key: 108 ticker, 7 trade, 1,712 book frames, 0 gaps, 0 quarantined, no secret in any output file) | after B-489 and B-493; the Kalshi tests of 4.1 pass |
| B-495 | market-recorder 5.1: tests first for typed tables from the journal (schemas from probes, `_extras`, unique key, rebuild equality, DuckDB sees rows mid-run) | DONE (tests/test_market_normalize.py, tests/test_market_segments.py) | after B-488; `tests/test_market_normalize.py` fails for the right reason |
| B-496 | market-recorder 5.2: normalizers, registered datasets, segment writer, views, generated docs, `record convert` | DONE (round-trip coverage moved to B-513) | after B-493 and B-495; tests, `docs generate --check` and `openspec validate --specs` pass |
| B-497 | market-recorder 6.1: test and doc for joining a replayed game journal and market journal by time (DuckDB `ASOF JOIN`), clock check logged | DONE (tests/test_market_time_join.py; docs/QUICKSTART.md) | after B-487 and B-496; `tests/test_market_time_join.py` passes (request R4) |
| B-498 | market-recorder 7.1: `baseballpy record markets` and `record replay`, audit records, `doctor` lines, CLI docs | DONE (tests/test_cli_record.py; live runs on Polymarket and Kalshi, no secret in output; replay prints counts and JSON lines, typed tables come with B-496) | after B-496; `CliRunner` tests and the docs check pass |
| B-499 | market-recorder 7.2: one-hour plumbing run on real markets in the offseason (Polymarket, plus Kalshi with the key) and a replay of its journal | DONE (4.5 h soak 2026-11-19; design.md evidence log) | after B-498; typed tables produced, replay gives the same rows, rates and sizes in design (request R1) |
| B-500 | `market-recorder 7.3`: spring-training and Opening Day 2027 recording on the owner machine; measure delays on the shared clock | OWNER / EXTERNAL (needs games, February to March 2027) | after B-499; measured delays in design and in mlbpy `docs/data/LIVE_FEEDS.md` |
| B-501 | `market-recorder 8.1`: merge the spec and deltas, accept the ADRs, final docs, gates, archive | DONE-WHEN-LAST | after B-500 or the owner defers 7.3; `openspec validate --specs` passes; change archived |
| B-513 | `market-recorder 5.3`: `verify-roundtrip` count checks for the `ws_*` journal tables (independent JSON count of matching frames versus stored rows) | READY | after B-496; `verify-roundtrip kalshi polymarket` lists no `ws_*` table as skipped |
| B-515 | market-recorder 5.5: read the live feed while the reconnect snapshot runs (soak 2 slow-consumer loops) | DONE (ADR 151; test and live reconnect, first read after 0.6 s) | evidence in design.md |
| B-516 | market-recorder 5.6: a failed reconnect snapshot never stops the recorder (soak 2 HostBusyError crash) | DONE (ADR 152; test reproduces the crash and passes) | evidence in design.md |
| B-517 | duckdb-1x-season-filter 1.1 (archived): season filter over a windowed partitioned view crashes DuckDB 1.x (`bb.games(season=)`; found on the homelab) | DONE (ADR 153; only single-file views with a wide season column were affected, not the real lake) | `tests/test_season_filter.py` passes with duckdb 1.5.4 and the locked version |
| B-518 | `test-audit-isolation 1.1`: a test writes into the real lake's audit log | READY | a full test run leaves `~/.baseballpy/logs/audit.jsonl` unchanged |
| B-519 | market-recorder 5.7: Kalshi lifecycle messages missing from the sequence count cause reconnect loops; three message types reach no table | DONE (ADR 154; real journals and a 6 minute live run) | contract test covers them; re-read journals show no false gap |
| B-514 | market-recorder 5.4: close the gaps found against the official Kalshi and Polymarket websocket specs (contract test of spec fields against our `ws_*` columns, Polymarket `custom_feature_enabled` plus four new event tables, Kalshi `market_lifecycle_v2` channel and table) | DONE (tests/test_market_spec_contract.py; live run filled 4 of 5 new tables) | after B-496 and ADR 150 accepted; contract test passes and a short live run fills each new table |

## AK. Market history follow-ups (`market-history-followups`, requests R2, R3, R5, R6, R7 of mlbpy)

Small checks and fixes on the batch Kalshi and Polymarket sources. Measured evidence so far is in the change's
`design.md`. The old `market-sources` rows stay DEFERRED (section AC).

| ID | Task | Status | Done when |
|---|---|---|---|
| B-502 | market-history-followups 1.1: R2 answer on Polymarket price fidelity | DONE (2026-11-17, by hand) | the measured answer is in `docs/sources/polymarket.md` and design section 1 |
| B-503 | `market-history-followups 1.2`: `scripts/probe_polymarket_fidelity.py` and `docs/polymarket_probe.json` | READY | the script runs on lake tokens (new, old, thin, busy) and the JSON confirms or corrects design section 1; the hand figures in the source doc point to the JSON |
| B-504 | `market-history-followups 1.3`: tests first, then the opt-in dataset `polymarket.prices_fine` (ADR 149) | READY | after B-503; its tests, `docs generate --check` and `openspec validate --specs` pass; the hourly `prices` output is byte-identical |
| B-505 | `market-history-followups 1.4`: size estimate, owner approval, real download of minute prices for 2025 and 2026 MLB game markets | OWNER (approve the size) | after B-504; dataset stored, `verify-roundtrip` clean, numbers in design and the source doc |
| B-506 | `market-history-followups 2.1`: owner decision on Polymarket trades with wallet addresses (ADR 148; recommendation: not now) | OWNER | ADR 148 says Accepted with the choice; if ingest is chosen, new tasks are added before any code |
| B-507 | `market-history-followups 3.1`: `scripts/check_kalshi_candle_volume.py` with a test: `volume` and `volume_fp` (and open interest) never both set unequal, never both empty | READY | script exits 0 on the lake, result in `docs/sources/kalshi.md`, fixture test passes |
| B-508 | `market-history-followups 3.2`: one coalesced volume column in the `kalshi_candlesticks` view, stored columns unchanged | READY | after B-507; a DuckDB test shows the view column equals `COALESCE` for every row; `docs generate --check` passes; ADR if a registry field is added |
| B-509 | `market-history-followups 4.1`: inventory the `TODO` descriptions of the Kalshi and Polymarket docs by dataset with the provider page that defines each | READY | the inventory with sources, and the list of columns no provider page defines, is in design |
| B-510 | `market-history-followups 4.2`: fill `docs/columns/kalshi.json` and `polymarket.json` through the builder, regenerate, raise the coverage baseline | READY | after B-509; no `TODO` cell is left without an entry in the "no provider description" table; `docs coverage` passes |
| B-511 | `market-history-followups 5.1`: sweep Kalshi series (all categories), the historical-markets route before 2025-04-16 and an event title search for older MLB game series | READY | `docs/kalshi_series_probe.json` and the answer in `docs/sources/kalshi.md` (preliminary: no older game series in the Sports list, design section 5) |
| B-512 | `market-history-followups 6.1`: merge deltas, final ADRs 148 and 149, docs, gates, archive | DONE-WHEN-LAST | after the rest, or the owner defers R3; `openspec validate --specs` passes; change archived |
