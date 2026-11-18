# Execution Order and Runbook (for the implementing agent)

Rules for the run (token-saving, per owner request):
- **Do not spawn subagents or workflows.** Work linearly in the main session; read files with targeted `Read`/`Grep`; run commands directly.
- Commit after each numbered section group (conventional commits). Do not push unless asked.
- After each change: `uv run pytest -m "not live"`, `uvx ruff check .`, `uvx ruff format --check .`, `uv run mypy --strict src`. Fix before moving on.
- Tick `tasks.md` boxes as you go; if you discover the spec is wrong, edit the spec/design in the same commit and note it in the ADR.
- Any task that says **Manual** must actually be run (live network) and its observed output summarized in the commit message or `docs/examples/`.
- Open questions that block progress: (1) license — default GPL-3.0-or-later per ADR 26, proceed unless owner says Apache-2.0; (2) Lahman source — decided: ONLY `cbwinslow/lahman-database-csv` or user-supplied data; never `chadwickbureau/baseballdatabank` (data stops ~2023).

## Order (dependencies)
1. `harden-ingestion-core` tasks 1 → 10 (HTTP, freshness, quarantine, manifest/atomic, audit, sinks, lazy singletons, property tests).
2. `repo-hygiene-and-docs-sync` tasks 1-3 and 5 (license, helpers `core/coerce.py`, dependency changes, CI) — can interleave with step 1.
3. `restructure-data-lake` tasks 1-6 (LakeConfig, registry skeleton, stores, DB rewrite, migration, pinned refs).
4. `complete-source-coverage` task 0, then sources in this order: **Chadwick (5) → Lahman (3) → Retrosheet (4) → Statcast (2) → MLB API (1)** (smallest to largest; MLB last because it is the biggest). Each source: fixtures → tests → live probe → docs generation.
5. `unified-pipeline-and-cli` tasks 1-4 (framework can start after coverage task 0; wire each source's `JobPlanner` as it lands), then task 5-6.
6. `repo-hygiene-and-docs-sync` tasks 4, 6, 7 (lint policy tightening, docs rewrite, spec merge, archive).

## Definition of done (whole program)
- All five changes' tasks checked; all deltas merged into `openspec/specs/*`; changes moved to `openspec/changes/archive/`.
- `baseballpy ingest all --seasons 2023` into an empty `BASEBALLPY_HOME` completes; `baseballpy catalog status` shows no `MISSING` (except rows marked `unsupported` with probe evidence); `baseballpy db sync` builds a view for every ingested dataset; `baseballpy doctor` is clean.
- `docs/sources/*.md` contain generated column dictionaries for every dataset; `baseballpy docs check` passes.
- CI workflow files exist; coverage ≥ 85%; architecture-boundary tests pass.

## Status (updated 2026-10-29; see the dated lines at the end)
- Done and archived (`archive/2026-10-27-*`): `harden-ingestion-core`, `restructure-data-lake`, `complete-source-coverage`, `statcast-minor-league-pitches`, `statcast-chunk-alignment` (found and fixed after the coverage change closed).
- `repo-hygiene-and-docs-sync`: tasks 1-3 done (license, coerce helpers, dependencies); 4-7 (lint policy, CI, docs rewrite, spec merge and archive) open.
- `unified-pipeline-and-cli`: complete and archived 2026-10-28 (spec `cli-and-ingest`).
- Proposed (not started), in suggested order: `catalog-completeness-audit` (needs `repo-hygiene-and-docs-sync` 5.1 for the weekly job), `retrosheet-box-accounts` (first task: obtain `boxfile.txt`), `column-descriptions-from-provider-metadata`, `historical-backfill-plan` (execution depends on `unified-pipeline-and-cli`).
- Done and archived since: `catalog-audit-first-run-fixes` (first audit run: 2 wrong `unsupported` verdicts, 3 roster types, 1 standings type, 6 game types), `agent-goal-seek-runbook` (`docs/agents/GOAL_SEEK_PROMPT.md`).
- Proposed since: `mlb-parameterized-stat-types` (26 stat types with no data; audit finding F-6). `catalog-completeness-audit` is partly implemented (library, CLI, evidence metadata): CI job and wider sampling remain.
- Done and archived since: `mlb-parameterized-stat-types` (ADR 38; combinations and `unsupported` entries live in `stat_combos.py`; the audit reports no unaccounted stat type). `retrosheet-box-accounts` is implemented as an interim (ADR 33) and stays open until the owner supplies `boxfile.txt`; no column names are guessed for `phline/prline/dline/pline/tline/line/event`.
- Done and archived since: `column-descriptions-from-provider-metadata` (ADR 34). Proposed: `column-descriptions-retrosheet-and-leaderboards` (retrosheet.org unreachable on 2026-10-27).
- 2026-10-28: archived `agy-delegation-and-agent-policy` and `mlb-sport-fanout-404`. Active: `verify-optin-paths` (per-game and per-player families verified on the homelab and their schemas widened; all-time pools, on-demand and game-feed runs in progress), `repo-hygiene-and-docs-sync` (4.3, 4.4, 5.3, 6.3, 7.2 done; 6.4 and 7.1 remain), `catalog-completeness-audit` (2.2 issue-opening step open), `historical-backfill-plan` (a 2015-2024 Statcast/Retrosheet/Lahman/Chadwick ingest is running on the homelab), `retrosheet-csv-bundles` (blocked: retrosheet.org times out from the PC and the homelab), `retrosheet-box-accounts` (needs `boxfile.txt`), `column-descriptions-retrosheet-and-leaderboards`.
- 2026-10-28: the remaining work is one ordered queue in `docs/agents/BACKLOG.md` (every open task of every change; a test fails if one is missing) with a generated overview in `docs/agents/PROJECT_MAP.md`; `docs/agents/NEXT_GOAL.md` is the standing prompt that works the queue. New change `spec-test-traceability` (39 of 89 spec scenarios cite no test). `verify-optin-paths` is down to the all-time pools run (running), the CLI check and the two non-unique `vs_player_*_opp_team` keys; the 2015-2024 window, the game feed and the on-demand datasets are verified.
- 2026-10-28 (later): `spec-test-traceability` is done and archived: every one of the 89 spec scenarios now ends with a `- Verified by` line and `tests/test_spec_scenarios.py::test_every_scenario_cites_a_test` enforces it. Also done: `baseballpy backfill` (B-07, B-08), the weekly audit issue step (B-11), the box-account live check (B-13), Statcast glossary descriptions (B-17), and the CSV-bundle consumer survey (B-22).
- 2026-10-29: owner rejected `retrosheet-csv-bundles` (ADR 41); archived unimplemented.
- 2026-10-29: ADR 40 (pybaseball User-Agent) unblocked MLB; 2024 season ingested; all-time pools run (42 of 57); B-01 and B-03 done; league-wide v1/stats answers 406 (B-30) and its work is the new change `mlb-stats-route-406-and-deep-pools`; `catalog-completeness-audit` needs ADR 35 and a spec merge (B-37); `historical-backfill-plan` needs ADR 36 (B-38). 96 commits are unpushed.
- 2026-10-29: owner asked for dlt as the extract-normalize-load core (ADR 4 intent); change `dlt-pipeline-core` opened with a bounded spike (B-39..B-44). Pushed to GitHub on the owner's instruction (97 commits).
- 2026-10-29 (later): owner asked for a review from the start and a source-by-source plan. Change `project-replan-and-agent-rails` adds `docs/agents/TOOLING.md`, `docs/agents/WORK_BREAKDOWN.md`, AGENTS.md section 14 and `tests/test_agent_rails.py`; change `chadwick-source-review` is the first source (order stays Chadwick, Lahman, Retrosheet, Statcast, MLB API; one source open at a time). The "Order (dependencies)" list above is historical: its changes are archived, and the live order is `docs/agents/BACKLOG.md`.
- 2026-10-29 (later still): source track 1 (Chadwick) is finished: `chadwick-source-review` archived as `archive/2026-10-29-chadwick-source-review` with its spec delta merged (`chadwick-register`: 6 requirements, 13 scenarios) and ADR 45; the ID crosswalk bug, per-dataset ingest, README, lazy index and learned nicknames are in. ADR 43 and 44 fixed the update-check rule and the dlt role (`data-workflow-standard`, tasks B-66..B-70). Next source in order: Lahman (`lahman-source-review`, to be opened when the owner says so).
- 2026-10-29 (final Chadwick audit): `chadwick-complete-access` archived. Found by the audit and fixed: `crosswalk()` reloaded the register on every call (now cached per process, 1000 calls 190 s -> 1.25 s); `catalog.register_all()` cost 5.6 ms per call (now immediate after the first pass); `PlayerRecord` carried 19 of 40 columns (now all); links and countries had no Python access (now `links_for`, `names_for`, `country` and tables); 7 more columns have cited descriptions (12 are undefined upstream). Specs merged: `chadwick-register` (8 requirements) and `caching-and-invalidation` (13). Chadwick is closed; only B-43 (export) and the Retrosheet use of the Chadwick tools remain nearby.
- 2026-10-29 (export): `export-workflow` archived (ADR 46; spec `data-export`, 15 specs now). `baseballpy export <source>[:<dataset>] --to parquet|csv|duckdb|postgres` exports any source's cached typed data through one registry-driven path, verified and audited; CSV carries a `.schema.json` type sidecar; PostgreSQL goes through `dlt` and is tested against an embedded server. `docs/DATA_WORKFLOW.md` has the onboarding checklist and exceptions every other source follows. Replaces B-43/B-44.
- 2026-10-29 (Lahman): source track 2 finished: `lahman-source-review` archived (ADR 47; specs `lahman-database` 12 requirements, `data-export` and `caching-and-invalidation` extended). Lahman is on the shared currency check at both cache tiers with git blob fingerprints, keeps README/LICENSE/data dictionary, imports whole releases safely, has one `lahman.table(name)` accessor, order-independent data-quality checks shown by `catalog status`, and exports all 27 tables to every target. Found by the export run and fixed for every source: `dlt` database exports keep identifier names. Next source in order: Retrosheet.
- 2026-10-30: `dlt-processed-tier-spike` done and archived (ADR 50: dlt stays the delivery layer; the processed tier stays ours; numbers in its design.md).
- 2026-10-30: `retrosheet-source-review` done and archived (ADRs 48-51; specs merged; live 2015-2026 run and four-target export verified). Next source review: Statcast.
- 2026-10-30: `verify-optin-paths` done and archived (final report in its design.md; the 15 failed pools moved to `mlb-stats-route-406-and-deep-pools`).
- 2026-10-30: `reference-docs` done and archived (route cross-check in `docs/references/ENDPOINT_CROSSCHECK.md`, generated by `scripts/endpoint_crosscheck.py`).
- 2026-10-30: `statcast-source-review` done and archived (ADR 52; specs merged; live 2025 run and four-target export verified). Next source review: MLB API.
- 2026-10-30: `mlb_api-source-review` done and archived (ADRs 52-53 and the MLB fixes; specs merged; all four export targets verified; the 406 on league-wide v1/stats is a provider fault with a fallback, `baseballpy probe` shows it in seconds). All five source reviews are done.
- 2026-10-30: `data-workflow-standard` done and archived (every source records fingerprints and decides with the shared check; ADR 43).
- 2026-10-31: the 406 investigation closed at path level: `/v1/stats` answers 406 with no agent, HTTP/1.1, no parameters and every `Accept` header, while `/v1/stats/leaders`, `/v1/teams` and `/v1/people/{id}/stats` answer 200; only the provider can clear it (B-30/B-32, retest at most hourly). Two changes opened from that work, both spec-first with ADR 54 and ADR 55: `mlb-live-feed-projection` (a `fields=` projection as a snapshot ability `snapshot()`/`snapshot_bytes()`, five measured field sets in a declarative table, never combined with `diffPatch` polling because the patch ignores `fields`) and `mlb-pool-fallback-completion` (list-encoded multi-value hydrate parameters, refusal for stat types with no person equivalent, 414 batch halving, live proof of every `stats_stat_splits_*` pool, probe canary). The single-season pools stay blocked and their season-by-season rebuild becomes its own change. Work order: `docs/agents/BACKLOG.md` section N (B-178..B-189).
- 2026-10-31 (later): both changes shipped, merged into `openspec/specs/real-time-streaming/spec.md` and `openspec/specs/mlb-api-ingestion/spec.md`, and archived (`archive/2026-10-31-*`). Profile: a projected snapshot of game 745000 is 141 B (`state`) to 12,500 B (`boxscore`) against 663,043 B complete; the ten 2025 split pools (sport 1) were stored through the fallback with 0 errors and 0 quarantine and a sampled subject's split codes equal the person route's. Two follow-ups are open as B-190 (regenerate the typed schemas through the fallback for the drift keys `gameType`, `numTeams`, `sport.abbreviation`) and B-191 (season-by-season rebuild of the single-season family).
- 2026-10-31 (audit trail): `mlb-api-audit-trail` closed and archived (`archive/2026-10-31-mlb-api-audit-trail`). Every MLB Stats API download path now has a test that reads its event back (`tests/test_mlb_audit.py`, six paths) and `docs/sources/mlb_api.md` has a Telemetry section. Two defects found and fixed while pinning it: `_ingest_raw_only` downloaded raw JSON with no event, and `mlb_stream` under-counted by one (the `game_status` event). Requirement merged into `mlb-api-ingestion`. Next: B-190.
- 2026-11-02: `mlb-schema-drift-regeneration` (B-190) closed and archived (`archive/2026-11-02-mlb-schema-drift-regeneration`). Generator falls back to hydrate when league-wide pool route is refused, skips deep offsets on refused routes, and excludes pool routes from the 20-sport fan-out. All ten `stats_stat_splits_*` datasets regenerated with typed `game_type`, `num_teams`, and `sport_abbreviation`. `KEY_OVERRIDES` updated for `stats_stat_splits_advanced_pitching`. Anti-drift test `test_every_fixture_key_has_a_typed_column` added. Requirements merged into `mlb-api-ingestion`.
- 2026-11-02 (later): `cross-source-catalog-audit` (B-195..B-198) closed and archived (`archive/2026-11-02-cross-source-catalog-audit`). Cross-source scanner `scripts/master_coverage_audit.py` built; `docs/MASTER_COVERAGE_MATRIX.md` generated with all 459 registered datasets and cross-tool mappings against pybaseball, baseballr, MLB-StatsAPI, and the MLB OpenAPI spec; test suite `tests/test_coverage_matrix.py` added (all 3 passing); requirement `Cross-Source Reference Parity` merged into `catalog-audit`.


- 2026-11-03: `statcast-season-bounds` (B-214..B-217) closed and archived (ADR 56: Statcast starts in 2008 for every dataset, the top end follows the lake clock; stray pre-2008 data deleted).
- 2026-11-03 (later): `request-parallelism-and-host-limits` (B-218..B-224) closed and archived (ADR 57: per-host in-flight limits with Savant at 8, MLB requests in parallel, `Job.needs` prerequisites that fix a silent job-ordering race, CLI states the network limit).
- 2026-11-03 (later): `mlb-drift-warn-once` (B-225) closed and archived: the MLB normalizer warned for every request (2,210 lines in a season run); it now warns once per dataset and field as the spec says.
- 2026-11-03 (later): `adaptive-host-concurrency` (B-226..B-230) built, measured live and REJECTED, archived with the evidence (ADR 58): the heavy MLB pools are rate-bound, the slow endpoint and Savant gain nothing from more concurrency. No code kept.
- 2026-11-03 (later): `mlb-rate-10` (B-231..B-234) closed and archived (ADR 59): MLB default rate 10 requests/s (the top of the AGENTS.md range); full 2024 season 1,749 s (54 min originally, 38 min at 8), 0 errors; one partial provider answer found (B-235).
- 2026-11-03 (later): `verify-small-answers` (B-235..B-239) closed and archived (ADR 60): small answers of low-volume MLB calls are fetched twice, the largest kept (0.7 percent more requests per season); found after the provider returned a partial standings document once.
- 2026-11-03 (later): `retrosheet-parallel-parse` (B-240..B-244) closed and archived (ADR 61): Retrosheet parses on up to 32 worker processes through one shared pool; a season 236.5 s -> 35.6 s, five seasons 98 s, identical tables.
- 2026-11-04: `project-local-data-folder` (B-245) closed and archived (ADR 62): default data folder is `.baseballpy` in the project folder; backfill ranges decided (Lahman/Chadwick/Retrosheet all history, Statcast/MLB API 2008 to now).
- 2026-11-04 (later): `readable-lake-names` (B-246) closed and archived (ADR 63): short part names, `_manifest.json`, every reader checked.
- 2026-11-05: `tolerant-box-cells` (B-247) closed and archived (ADR 64): first all-history Retrosheet run failed 22 seasons on bad cells; fixed and re-run.
- 2026-11-05: `underscore-table-names` (B-248) closed and archived (ADR 65): one underscore name per table, enforced by a test.
- 2026-11-05: `season-calendar` (B-249) closed and archived (ADR 66): the MLB calendar decides which seasons exist; January and February are safe.
- 2026-11-05: `audit-speed-check` (B-250) closed and archived (ADR 67): real requests are audited, `audit speed` checks the log against the caps.
- 2026-11-05: `lahman-folder-case` (B-251) closed and archived: fix for the Linux CI failures of the underscore-names commits.
- 2026-11-05: `mlb-backfill-fixes` (B-257, B-258) closed and archived (ADR 67 amendment): fast manifest saves, request duration inside the slot; MLB 2008-2012 complete.

- 2026-11-05: `mlb-stats-route-memory` (B-259) closed and archived (ADR 68): a refused /v1/stats is remembered for an hour.
- 2026-11-05: `code-tightening` (B-252 to B-256) closed and archived (ADR 69): 7 complexity warnings fixed without changing any output.
- 2026-11-06: `market-sources` (B-266 to B-277): Kalshi and Polymarket integrated, 126.8M Kalshi records + 16.7M Polymarket records ingested (ADR 70, ADR 71, ADR 77).
- 2026-11-06: `lake-access-and-compaction` (B-278 to B-286) closed and archived (ADR 73 to 76): compaction command, direct parquet read/sql helpers, compressed raw files.
- 2026-11-06: `fangraphs-and-bref` (B-288, B-289, B-291): BRef WAR and FanGraphs table import & slow downloader implemented (ADR 78, ADR 79, ADR 80).
- 2026-11-07: `folder-and-name-audit`, `fresh-install-verification`, `lake-workflows-and-cli`, `mlb-game-levels` closed and archived (ADRs 82 to 85).
- 2026-11-08: `modelling-data-needs` (B-260 to B-265) closed and archived: sabermetric formulas and predictive modeling belong strictly in `sabermetricspy`; baseballpy is exclusively an ingestion engine and data lake storage utility.
- 2026-11-08: `agent-coordination-and-audit-rotation` (B-293 to B-295) closed and archived (ADR 81): agent CLI coordination, 100 MB auto-rotation, OpenCode delegation.
- 2026-11-08: `mlb-game-memory` (B-301, B-308) closed and archived (ADR 88): msgspec zero-copy binary serialization for manifests preventing memory spikes.
- 2026-11-08: `crosswalk-suite` (B-311) closed and archived: unified crosswalk views (`v_game_crosswalk`, `v_team_crosswalk`, `v_venue_crosswalk`, `v_player_crosswalk`) and python accessors (`bb.games`, `bb.teams`, `bb.venues`, `bb.players`).
- 2026-11-08: `cross-platform-support` (B-312, B-314) closed and archived (ADR 89): LF line endings, gitattributes, spawn worker pool, UTF-8 console, macOS CI runner.
- 2026-11-08: `download-queue` (B-313, B-315 to B-319) closed and archived (ADR 90): unattended `baseballpy run` queue, stage compaction, state file, disk threshold.
- 2026-11-08: `finish-mlb-history`: Task 3.1 (unpopulated endpoint evidence), Task 3.4 (streamer replay test), Task 4.2 (macOS CI matrix) completed; Task 2.1 (history backfill) currently downloading in background.
- 2026-11-11: `queue-after-step-failure` (B-413 to B-415, B-410) closed and archived (ADR 101): a stage whose compaction failed is failed and retried.
- 2026-11-11: `backlog-consolidation` (B-416 to B-420, ADR 102): `shared-raw-bytes` and `batched-chunk-writes` archived unmerged; `download-throughput` 2.3 and 2.5 superseded; `market-sources` and `fangraphs-and-bref` open rows DEFERRED; four stale agent files retired.
- 2026-11-11: `cache-check-through-store` (B-421 to B-423, B-409) closed and archived (ADR 103): the Statcast pitch cache checks go through the store, so a compacted season is not downloaded again.
- 2026-11-11: `deterministic-compaction` (B-425 to B-427, B-411) closed and archived (ADR 104): compaction is guarded to give byte-identical files for the same chunks and the same rows for any history.
- 2026-11-11: `download-lake-contract` (B-428 to B-431, ADR 105): one lake-shape contract for a fresh download, tested for Statcast, Retrosheet, Chadwick, Lahman, the MLB game datasets and 274 MLB endpoints; compaction keeps an all-empty dataset's view.
- 2026-11-11: `contract-leaderboards-reference` (B-434, B-433 narrowed): Savant leaderboards and Retrosheet reference files pass the lake contract; Kalshi, Polymarket, FanGraphs and Baseball-Reference stay deferred.
- 2026-11-11: `dry-run-estimate` (B-435 to B-438, ADR 106): `ingest --dry-run` reports held and missing season folders and a typical size from a measured table.
- 2026-11-11: `quickstart-start-here` (B-440, B-441): the quickstart opens with a checked five-step Start-here path and a first command per core source.

## Road to v1 (written 2026-11-11; the owner's directive: finalize the download workflows, then rebuild)

The download queue (`baseballpy run`) stays **stopped** until step 5. Raw files are kept (ADR 97, ADR 107).

1. **Done:** the workflow is guarded: lake contract for Statcast, Retrosheet, Chadwick, Lahman and MLB
   (`download-lake-contract`, ADR 105); one compaction at a time (ADR 99); stage honesty (ADR 101); cache checks
   through the store (ADR 103); deterministic compaction (ADR 104); the estimate in `--dry-run` (ADR 106); the
   quickstart path; the raw converter and its dry run (`response-log-segments` 5.1 to 5.3).
2. **Next, code:** rebuild processed segments from raw with the current code (`response-log-segments` group 6);
   remove the old per-game path and make segments the MLB default (group 7); the rebuild check B-408; the
   round-trip check (group 8).
3. **Then the other sources on segments** (group 9: Statcast, Retrosheet, then Chadwick and Lahman or a recorded
   reason), each proved by the lake contract before and after.
4. **Replace or rebuild the real lake, either way (ADR 108):** where raw is kept and the rebuild is cheap, rebuild; where old files have drifted, move them to a compressed backup folder (the homelab if the laptop is short of disk) and download them again with the finished code. A small sample is downloaded and compared first (the raw bytes by sha256, processed rows and keys). **Owner decisions, with numbers shown first:** run the real raw conversion season by season (5.4, dry-run
   numbers in `response-log-segments` design 7.y; old files kept until the rebuild matches); rebuild the real
   lake (6.3); delete the old processed files of a season only after its comparison passed (6.4).
5. **Restart the queue** for current-season downloads once the lake is on the final layout; the 2011 per-game
   gaps (provider HTTP 500) are probed and recorded as empty with evidence (`compact-one-writer` 2.4).
6. **Release** (owner): `docs/RELEASING.md`.

Open improvements that do not block v1: group names in `--dry-run` (B-439), Retrosheet quality check through the
store (B-424), the contract for deferred sources (B-433), prebuilt snapshots (B-432), column descriptions for
Statcast and Retrosheet.
- 2026-11-11: `final-product-definition` (B-442 to B-444, ADR 107): the constitution defines the final product per source; Road to v1 written; a test keeps the table in step with the registry.
- 2026-11-11: `sample-compare` (B-446 to B-448, ADR 108): `baseballpy verify-sample` downloads a sample into a scratch home and compares it with the lake; Lahman, Chadwick and MLB team data match exactly, a 3-game MLB sample matches in 40 of 41 chunks (differences are provider changes).
- 2026-11-17: `market-recorder` (B-483 to B-501, ADR 145 to 147) and `market-history-followups` (B-502 to B-512, ADR 148 and 149) planned from the mlbpy requests R1 to R7: market websocket recorder on one clock with the live MLB journal, before spring training 2027; Polymarket minute prices measured available; plan only, nothing built.
