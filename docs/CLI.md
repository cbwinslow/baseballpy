# Command-line reference

Generated from the click help of `baseballpy` by `baseballpy docs generate`; do not edit by hand.
Every command and its options are listed below, one section per command.

## `baseballpy`

```text
Usage: baseballpy [OPTIONS] COMMAND [ARGS]...

  baseballpy: Fast, modular, and strongly-typed baseball data ingestion layer.

Options:
  --version   Show the version and exit.
  --licenses  Show the license/attribution terms of the upstream data sources and exit.
  --help      Show this message and exit.

Commands:
  agent             Coordinate parallel AI agent sessions with checkout locks and status board.
  audit             Inspect and analyze pipeline execution logs, benchmarks, and audit telemetry.
  backfill          Run a plan of ingest stages (sources, seasons, datasets) into the lake.
  cache             Inspect the raw download cache.
  catalog           Inspect and audit what the registry covers.
  compact           Merge each dataset's small chunk files into big ones (run when no ingest is...
  compress-raw      Gzip raw text files (json, csv) of the configured sources (run when no...
  convert-raw       Store a source's raw answers once, in raw segments (ADR 95), instead of...
  db                Manage the DuckDB catalog (views over processed/ Parquet).
  docs              Generate the per-dataset column dictionaries in docs/sources/*.md.
  doctor            Diagnose data lake layout, disk usage, package versions, and orphan files.
  export            Export cached datasets: SPECS are `source` or `source:dataset[,dataset]`.
  home              Show which data folder (the lake) is in use, why, and whether it exists.
  ingest            Execute ingestion jobs across registered adapters with planning and...
  live              Follow the games being played and keep their rows in the lake (Ctrl-C stops...
  migrate-layout    Migrate a v1 data lake (cache/<source>/...) to layout v2 (raw/ + processed/).
  probe             Check every provider route in seconds (run it before a long ingest).
  quarantine        Inspect and display dead-letter quarantine files and unparseable records.
  rebuild-segments  Rebuild a source's processed files from its raw segments (no download),...
  record            Record live prediction-market websocket feeds and inspect stored journals.
  refs              Show or update the pinned upstream commit SHAs (reproducible GitHub sources).
  run               Work through a plan and keep it going: retry what fails, repeat it on a timer.
  speed             Measure the download speed from the audit log and name what limits it.
  statcast          Download one date range of Statcast pitches into a single file (not the lake).
  status            Show what the lake holds per source, what is running and what needs attention.
  stream            Stream live pitch and play events for a game in real time or replay mode.
  update            Bring the lake up to date: this season of Statcast and the MLB API, and the...
  verify-roundtrip  Check that no value of the provider's text was lost or changed in our...
  verify-sample     Download a small sample into a scratch home and compare it with the lake.
```

## `baseballpy agent`

```text
Usage: baseballpy agent [OPTIONS] COMMAND [ARGS]...

  Coordinate parallel AI agent sessions with checkout locks and status board.

Options:
  --help  Show this message and exit.

Commands:
  board    Display active checkouts and recent handoffs from the agent board.
  claim    Claim a task lock on the Agent Board to prevent clobbering.
  release  Release a task lock and record completion in handoffs and machine log.
```

## `baseballpy agent board`

```text
Usage: baseballpy agent board [OPTIONS]

  Display active checkouts and recent handoffs from the agent board.

Options:
  --help  Show this message and exit.
```

## `baseballpy agent claim`

```text
Usage: baseballpy agent claim [OPTIONS] TASK_ID

  Claim a task lock on the Agent Board to prevent clobbering.

Options:
  --agent TEXT      Name of agent claiming the task.
  -f, --files TEXT  Comma-separated files or paths to lock.
  --note TEXT       Brief note or status.
  --force           Force override of an existing active lock.
  --help            Show this message and exit.
```

## `baseballpy agent release`

```text
Usage: baseballpy agent release [OPTIONS] TASK_ID SUMMARY

  Release a task lock and record completion in handoffs and machine log.

Options:
  --agent TEXT  Name of agent releasing the task.
  --help        Show this message and exit.
```

## `baseballpy audit`

```text
Usage: baseballpy audit [OPTIONS] COMMAND [ARGS]...

  Inspect and analyze pipeline execution logs, benchmarks, and audit telemetry.

Options:
  --help  Show this message and exit.

Commands:
  rotate   Rotate and gzip-compress the active audit log if exceeding threshold.
  speed    Check the real request speeds in the log against the caps; exit 1 when a cap was...
  stats    Compute and display aggregate throughput, success rate, and cache hit metrics.
  summary  Display a formatted summary table of recent operations.
  tail     Print detailed telemetry records for the most recent operations.
```

## `baseballpy audit rotate`

```text
Usage: baseballpy audit rotate [OPTIONS]

  Rotate and gzip-compress the active audit log if exceeding threshold.

Options:
  --max-mb INTEGER  Maximum uncompressed size in megabytes before rotation (default 100).
  --force           Force rotation even if current file size is below threshold.
  --help            Show this message and exit.
```

## `baseballpy audit speed`

```text
Usage: baseballpy audit speed [OPTIONS]

  Check the real request speeds in the log against the caps; exit 1 when a cap was broken.

  Reads the ``http_request`` events (one per real network attempt) and the ingest jobs: requests per
  second, requests in flight, retries, failures and rows per second, next to the rate and in-flight
  caps the client enforces (``BASEBALLPY_RATE_*``, ADR 67).

Options:
  --since TEXT  Only events at or after this ISO date/time.
  --host TEXT   Only requests to this host.
  --json        Print the result as JSON.
  --help        Show this message and exit.
```

## `baseballpy audit stats`

```text
Usage: baseballpy audit stats [OPTIONS]

  Compute and display aggregate throughput, success rate, and cache hit metrics.

Options:
  --help  Show this message and exit.
```

## `baseballpy audit summary`

```text
Usage: baseballpy audit summary [OPTIONS]

  Display a formatted summary table of recent operations.

Options:
  -n, --limit INTEGER  Number of recent events to display
  --source TEXT        Only events of this source.
  --status TEXT        Only events with this status (e.g. FAILURE).
  --since TEXT         Only events at or after this ISO date/time.
  --help               Show this message and exit.
```

## `baseballpy audit tail`

```text
Usage: baseballpy audit tail [OPTIONS]

  Print detailed telemetry records for the most recent operations.

Options:
  -n, --limit INTEGER  Number of recent events to inspect in detail
  --source TEXT        Only events of this source.
  --status TEXT        Only events with this status (e.g. FAILURE).
  --since TEXT         Only events at or after this ISO date/time.
  --help               Show this message and exit.
```

## `baseballpy backfill`

```text
Usage: baseballpy backfill [OPTIONS] PLAN

  Run a plan of ingest stages (sources, seasons, datasets) into the lake.

  PLAN is a TOML file, or the name of a built-in plan: `daily` (live sources, this season) or `full`
  (every free source, whole history). Re-running a plan resumes: the adapters skip every chunk that
  is already complete.

Options:
  --max-gb FLOAT RANGE            Stop when the lake has grown by this many GB (measured as the drop
                                  in free space).  [x>0]
  --min-free-gb FLOAT RANGE       Refuse to start, and stop, when less than this much space would
                                  stay free.  [default: 5.0; x>=0]
  --refresh                       Bypass local cache and force fresh download.
  --dry-run                       Plan the jobs and the disk check; run nothing.
  -c, --concurrency INTEGER RANGE
                                  Max concurrent worker threads (minimum 1).  [x>=1]
  --json                          Print one JSON object per stage.
  --stage TEXT                    Run only this stage of the plan (its name or 1-based number);
                                  repeatable.
  --seasons TEXT                  Run the plan for these seasons instead (for example 2014-2019,
                                  2024,current); the size estimate follows. Stages without seasons
                                  are unchanged.
  --help                          Show this message and exit.
```

## `baseballpy cache`

```text
Usage: baseballpy cache [OPTIONS] COMMAND [ARGS]...

  Inspect the raw download cache.

Options:
  --help  Show this message and exit.

Commands:
  check  Verify raw files and segment files against their recorded sha256, optionally against...
```

## `baseballpy cache check`

```text
Usage: baseballpy cache check [OPTIONS]

  Verify raw files and segment files against their recorded sha256, optionally against upstream.

  Exit code 1 when a file is missing or corrupt. Files whose upstream version changed are reported
  only: refresh them with ``baseballpy ingest <source> --refresh``.

Options:
  --source TEXT  Limit to a source (repeatable).
  --upstream     Also compare git file fingerprints with upstream's latest commit (needs the
                 network).
  --json         Print every checked file as JSON.
  --help         Show this message and exit.
```

## `baseballpy catalog`

```text
Usage: baseballpy catalog [OPTIONS] COMMAND [ARGS]...

  Inspect and audit what the registry covers.

Options:
  --help  Show this message and exit.

Commands:
  audit     Compare provider-listed items with the registry (exit 1 on MISSING/REVIVED/ERROR).
  coverage  Audit expected vs held entities (games, pitches, datasets) and show fix commands.
  layout    Check that the lake is still shaped for fast reads (offline; exit 1 on a failing...
  list      List registered datasets with schema, partition, and primary key metadata.
  show      Show detailed metadata, schema columns, and lake status for a registered dataset.
  status    Inspect local lake processed Parquet datasets and reporting status.
```

## `baseballpy catalog audit`

```text
Usage: baseballpy catalog audit [OPTIONS]

  Compare provider-listed items with the registry (exit 1 on MISSING/REVIVED/ERROR).

Options:
  --source [mlb_api|statcast]  Limit the audit to one source (repeatable). Default: all audited
                               sources.
  --json                       Print the findings as JSON.
  --help                       Show this message and exit.
```

## `baseballpy catalog coverage`

```text
Usage: baseballpy catalog coverage [OPTIONS]

  Audit expected vs held entities (games, pitches, datasets) and show fix commands.

Options:
  -s, --season INTEGER  Season year to audit (default: current year).
  --source TEXT         Filter by source (repeatable, e.g. --source mlb_api).
  --json                Output coverage audit as a JSON object.
  --fix                 Automatically execute remediation ingest jobs for missing entities.
  --help                Show this message and exit.
```

## `baseballpy catalog layout`

```text
Usage: baseballpy catalog layout [OPTIONS]

  Check that the lake is still shaped for fast reads (offline; exit 1 on a failing finding).

  Reports many small files, zero-row files, parts that differ from the registered schema, tiny row
  groups, compacted files no record points at, and raw text files that are not gzipped.

Options:
  --source TEXT  Limit to a source (repeatable).
  --json         Print the findings as JSON.
  --help         Show this message and exit.
```

## `baseballpy catalog list`

```text
Usage: baseballpy catalog list [OPTIONS]

  List registered datasets with schema, partition, and primary key metadata.

Options:
  --source TEXT  Filter by source (repeatable).
  --json         Output datasets as newline-delimited JSON objects.
  --help         Show this message and exit.
```

## `baseballpy catalog show`

```text
Usage: baseballpy catalog show [OPTIONS] SPEC

  Show detailed metadata, schema columns, and lake status for a registered dataset.

Options:
  --json  Output dataset details as a single JSON object.
  --help  Show this message and exit.
```

## `baseballpy catalog status`

```text
Usage: baseballpy catalog status [OPTIONS]

  Inspect local lake processed Parquet datasets and reporting status.

  The Ingest column says why a dataset is not in the lake: opt_in and on_demand datasets need an
  option or an input, api_only ones are filled by the Python API, and a default dataset can be empty
  for a season the provider does not publish (its note says which).

Options:
  --source TEXT  Filter by source (repeatable).
  --missing      Show only MISSING datasets.
  --gaps         Show only MISSING datasets that the default ingest selection should have filled.
  --json         Print status as JSON lines (one object per dataset).
  --verify       Count rows by opening every Parquet file (slow) instead of reading the manifests.
  --help         Show this message and exit.
```

## `baseballpy compact`

```text
Usage: baseballpy compact [OPTIONS]

  Merge each dataset's small chunk files into big ones (run when no ingest is running).

  Every new file is read back and compared with its source chunks before the small files are
  removed. Chunks stay known to the download records, so later ingests still resume.

  Files written before a schema gained columns are rewritten to the registered schema first; values
  that sat in the `_extras` column move to their new columns (ADR 87).

Options:
  --source TEXT             Limit to a source (repeatable).
  --dataset TEXT            Limit to a dataset name (repeatable).
  --dry-run                 Show what would be merged; change nothing.
  --migrate / --no-migrate  First rewrite files written under an older schema (slow the first time;
                            the download queue skips it and leaves it to a run of its own).
                            [default: migrate]
  --jobs INTEGER RANGE      Datasets compacted at the same time (they are independent; the file
                            reads release the interpreter lock). Each holds one season of one
                            dataset in memory: 4 at once ran out of committed memory beside a
                            download (pyarrow ArrowMemoryError), 2 does not.  [default: 2; x>=1]
  --help                    Show this message and exit.
```

## `baseballpy compress-raw`

```text
Usage: baseballpy compress-raw [OPTIONS]

  Gzip raw text files (json, csv) of the configured sources (run when no ingest is running).

  Each file is checked against its recorded sha256, written compressed, read back and checked again
  before the original is removed. The checksum stays that of the original bytes.

Options:
  --source TEXT  Limit to a source (repeatable).
  --dry-run      Show what would be compressed; change nothing.
  --help         Show this message and exit.
```

## `baseballpy convert-raw`

```text
Usage: baseballpy convert-raw [OPTIONS] SOURCE

  Store a source's raw answers once, in raw segments (ADR 95), instead of once per dataset.

  Run it when no ingest is running. Every old file is checked against its recorded sha256, every new
  segment is read back, and nothing is deleted unless --apply --remove-old is given and the whole
  season verified. Different bodies of one URL are all kept.

Options:
  --season INTEGER  Season (repeatable; default: every season held).
  --apply           Write the raw segments (the default is a dry run that only reports).
  --remove-old      After a verified conversion, delete the old raw files (their records then say
                    which segment holds the bytes). Needs --apply.
  --help            Show this message and exit.
```

## `baseballpy db`

```text
Usage: baseballpy db [OPTIONS] COMMAND [ARGS]...

  Manage the DuckDB catalog (views over processed/ Parquet).

Options:
  --help  Show this message and exit.

Commands:
  query  Run one SQL query read-only against the DuckDB database and print the results.
  shell  Open an interactive DuckDB CLI session connected to the catalog database.
  sync   Create or refresh a DuckDB view for every dataset that has processed data.
  views  List registered views in the DuckDB database along with their row counts.
```

## `baseballpy db query`

```text
Usage: baseballpy db query [OPTIONS] SQL

  Run one SQL query read-only against the DuckDB database and print the results.

Options:
  -l, --limit INTEGER RANGE  Maximum rows to display (0 = unlimited, default 100).  [x>=0]
  --json                     Output rows as newline-delimited JSON objects.
  --csv                      Output rows as CSV.
  --help                     Show this message and exit.
```

## `baseballpy db shell`

```text
Usage: baseballpy db shell [OPTIONS]

  Open an interactive DuckDB CLI session connected to the catalog database.

Options:
  --help  Show this message and exit.
```

## `baseballpy db sync`

```text
Usage: baseballpy db sync [OPTIONS]

  Create or refresh a DuckDB view for every dataset that has processed data.

Options:
  --help  Show this message and exit.
```

## `baseballpy db views`

```text
Usage: baseballpy db views [OPTIONS]

  List registered views in the DuckDB database along with their row counts.

Options:
  --json  Output views as newline-delimited JSON objects.
  --help  Show this message and exit.
```

## `baseballpy docs`

```text
Usage: baseballpy docs [OPTIONS] COMMAND [ARGS]...

  Generate the per-dataset column dictionaries in docs/sources/*.md.

Options:
  --help  Show this message and exit.

Commands:
  coverage  Show how many columns of each source have a cited description.
  generate  Render a column dictionary for every registered dataset between GENERATED markers.
```

## `baseballpy docs coverage`

```text
Usage: baseballpy docs coverage [OPTIONS]

  Show how many columns of each source have a cited description.

Options:
  --docs-dir DIRECTORY
  --write-baseline      Raise docs/columns/coverage_baseline.json to the current counts (never
                        lowers it).
  --help                Show this message and exit.
```

## `baseballpy docs generate`

```text
Usage: baseballpy docs generate [OPTIONS]

  Render a column dictionary for every registered dataset between GENERATED markers.

Options:
  --docs-dir DIRECTORY
  --check               Fail (exit 1) if any page is stale instead of writing.
  --help                Show this message and exit.
```

## `baseballpy doctor`

```text
Usage: baseballpy doctor [OPTIONS]

  Diagnose data lake layout, disk usage, package versions, and orphan files.

Options:
  --clean  Delete orphan .part files under raw and processed tiers.
  --json   Print system and lake diagnosis as a JSON object.
  --help   Show this message and exit.
```

## `baseballpy export`

```text
Usage: baseballpy export [OPTIONS] SPECS...

  Export cached datasets: SPECS are `source` or `source:dataset[,dataset]`.

  Reads only what `baseballpy ingest` already stored; every export is read back and compared with
  the source unless --no-verify is given. Exit code 1 when something failed or nothing was exported.

Options:
  --to [csv|duckdb|parquet|postgres]
                                  Where to send the data: parquet = typed zstd Parquet file(s); csv
                                  = UTF-8 CSV with a .schema.json type sidecar; duckdb = tables in a
                                  DuckDB file; postgres = tables in a PostgreSQL schema (via dlt)
                                  [required]
  --out PATH                      Folder for files (or a .duckdb file); default: the lake's
                                  exports/.
  --url TEXT                      PostgreSQL URL (default: the BASEBALLPY_POSTGRES_URL environment
                                  variable).
  --schema TEXT                   PostgreSQL schema.  [default: baseballpy]
  --mode [replace|append|merge]   replace, append, or merge on the registry key (databases only).
                                  [default: replace]
  --seasons TEXT                  Seasons of season-partitioned datasets, e.g. 2023 or 2015-2024
                                  (default: all cached).
  --no-verify                     Skip the read-back check.
  --json                          Print one JSON object per dataset.
  --help                          Show this message and exit.
```

## `baseballpy home`

```text
Usage: baseballpy home [OPTIONS]

  Show which data folder (the lake) is in use, why, and whether it exists.

Options:
  --help  Show this message and exit.
```

## `baseballpy ingest`

```text
Usage: baseballpy ingest [OPTIONS] [SOURCES]...

  Execute ingestion jobs across registered adapters with planning and concurrency.

Options:
  -s, --seasons TEXT        Season expression (e.g. 2020, 2015-2024, or all).
  -d, --datasets TEXT       Dataset(s) to ingest: name (one source) or source:name (repeatable,
                            comma-separated).
  --refresh                 Bypass local cache and force fresh download.
  --dry-run                 Plan jobs and print them without executing.
  -c, --concurrency TEXT    Max concurrent worker threads (minimum 1, or 'auto' to scale to
                            hardware; default: auto).
  --limit INTEGER RANGE     Bound the per-game, per-player or per-game-feed fan-out of opt-in
                            datasets (default: all).  [x>=1]
  -o, --option TEXT         A source-specific switch as KEY=VALUE, for example fangraphs:
                            download=yes (repeatable).
  --stop-on-error           Halt execution immediately when a job raises an error.
  --json                    Output results as newline-delimited JSON objects.
  --sync-db / --no-sync-db  Automatically update DuckDB views after successful ingestion (default:
                            true).
  --help                    Show this message and exit.
```

## `baseballpy live`

```text
Usage: baseballpy live [OPTIONS]

  Follow the games being played and keep their rows in the lake (Ctrl-C stops it cleanly).

  Every poll answer is kept in a journal under raw/mlb_api/_live; the rows are readable at once as
  the dataset game_live_events (view mlb_game_live_events). After a game, the normal `ingest -d
  games` stores it in the long-term tables. Settings: BASEBALLPY_STREAM_* (poll interval, lead time,
  queue size, restarts).

Options:
  --sports TEXT           Levels to follow: sport ids (1 = the major leagues).  [default: 1]
  --dry-run               List the games it would follow now and stop (one schedule request).
  --max-games INTEGER     Most games followed at once (default: the setting).
  --jsonl FILE            Also append every event as one JSON line to this file (follow it with tail
                          -f).
  --prune-days INTEGER    At start, delete live files of games the normal ingest has stored and that
                          are older than this (0 = never).  [default: 7]
  --commit-seconds FLOAT  Seconds between writes to the lake.
  --help                  Show this message and exit.
```

## `baseballpy migrate-layout`

```text
Usage: baseballpy migrate-layout [OPTIONS]

  Migrate a v1 data lake (cache/<source>/...) to layout v2 (raw/ + processed/).

Options:
  --dry-run     Print the plan without touching any file.
  --delete-old  Delete migrated v1 files after verification (unknown files are never touched).
  --help        Show this message and exit.
```

## `baseballpy probe`

```text
Usage: baseballpy probe [OPTIONS]

  Check every provider route in seconds (run it before a long ingest).

Options:
  --season INTEGER  Season to probe (default: last year).
  --help            Show this message and exit.
```

## `baseballpy quarantine`

```text
Usage: baseballpy quarantine [OPTIONS] COMMAND [ARGS]...

  Inspect and display dead-letter quarantine files and unparseable records.

Options:
  --help  Show this message and exit.

Commands:
  list  List dead-letter quarantine files and their error summaries.
  show  Display records from a quarantined dead-letter JSONL file.
```

## `baseballpy quarantine list`

```text
Usage: baseballpy quarantine list [OPTIONS]

  List dead-letter quarantine files and their error summaries.

Options:
  --source TEXT   Filter by data source.
  --dataset TEXT  Filter by dataset name.
  --since TEXT    Filter by date (YYYY-MM-DD) on or after.
  --json          Output results as newline-delimited JSON.
  --help          Show this message and exit.
```

## `baseballpy quarantine show`

```text
Usage: baseballpy quarantine show [OPTIONS] PATH

  Display records from a quarantined dead-letter JSONL file.

Options:
  -n, --limit INTEGER RANGE  Maximum records to display.  [default: 5; x>=1]
  --json                     Output raw full JSON lines.
  --help                     Show this message and exit.
```

## `baseballpy rebuild-segments`

```text
Usage: baseballpy rebuild-segments [OPTIONS] SOURCE

  Rebuild a source's processed files from its raw segments (no download), season by season.

  Run it when no ingest is running. The old part files are hidden in _legacy/ first and put back if
  anything fails; they are deleted only with --apply --remove-legacy and only when every rebuilt
  dataset has the same row count as the old files.

Options:
  --season INTEGER  Season (repeatable; default: every season held).
  --apply           Write the segments (the default is a dry run that only reports).
  --force           Rebuild every segment, also those that already have processed files (a schema
                    change).
  --remove-legacy   After the rebuilt row counts matched the old files, delete the hidden old files.
                    Needs --apply.
  --help            Show this message and exit.
```

## `baseballpy record`

```text
Usage: baseballpy record [OPTIONS] COMMAND [ARGS]...

  Record live prediction-market websocket feeds and inspect stored journals.

Options:
  --help  Show this message and exit.

Commands:
  convert  Rebuild the typed Parquet tables from the stored journals (safe to run while...
  markets  Record live Polymarket and Kalshi market websockets into raw journals.
  replay   Inspect stored market websocket journals without touching the network.
```

## `baseballpy record convert`

```text
Usage: baseballpy record convert [OPTIONS]

  Rebuild the typed Parquet tables from the stored journals (safe to run while recording).

Options:
  --source [polymarket|kalshi|all]
                                  Market source whose journals to convert.  [default: all]
  --date TEXT                     Only this UTC date (YYYY-MM-DD).
  --sync-db / --no-sync-db        Also refresh the DuckDB views so new tables can be queried at
                                  once.  [default: sync-db]
  --help                          Show this message and exit.
```

## `baseballpy record markets`

```text
Usage: baseballpy record markets [OPTIONS]

  Record live Polymarket and Kalshi market websockets into raw journals.

Options:
  --source [polymarket|kalshi|all]
                                  Market source(s) to record.  [default: all]
  --horizon-hours FLOAT RANGE     Select markets expiring or starting within this many hours.
                                  [default: 30.0; x>0]
  --dry-run                       Plan sockets and print the summary table without connecting.
  --duration-seconds FLOAT RANGE  Stop automatically after this many seconds (for smoke runs).
                                  [x>0]
  --require-clock-check / --no-require-clock-check
                                  Refuse to start when SNTP clock offset exceeds the configured
                                  limit.  [default: require-clock-check]
  --tag-id INTEGER                Override the Polymarket sport tag id.
  --series TEXT                   Override the Kalshi series ticker(s) (repeatable).
  --sports-socket / --no-sports-socket
                                  Include the Polymarket live sports-scores websocket.  [default:
                                  sports-socket]
  --max-tokens INTEGER RANGE      Maximum number of Polymarket tokens and Kalshi tickers to keep.
                                  [default: 2000; x>=1]
  --pages INTEGER RANGE           Maximum pages to fetch per market listing.  [default: 10; x>=1]
  --help                          Show this message and exit.
```

## `baseballpy record replay`

```text
Usage: baseballpy record replay [OPTIONS]

  Inspect stored market websocket journals without touching the network.

Options:
  --source [polymarket|kalshi]  Market source whose raw journals to inspect.  [required]
  --date TEXT                   Optional UTC date folder (YYYY-MM-DD). Default: all dates.
  --jsonl FILE                  Optional JSONL output file for decoded records.
  --limit INTEGER RANGE         Maximum number of records written to --jsonl.  [x>=1]
  --help                        Show this message and exit.
```

## `baseballpy refs`

```text
Usage: baseballpy refs [OPTIONS] COMMAND [ARGS]...

  Show or update the pinned upstream commit SHAs (reproducible GitHub sources).

Options:
  --help  Show this message and exit.

Commands:
  show    List the effective pinned ref of every GitHub-hosted source.
  update  Resolve the latest commit SHA of each source (set GITHUB_TOKEN to avoid rate limits).
```

## `baseballpy refs show`

```text
Usage: baseballpy refs show [OPTIONS]

  List the effective pinned ref of every GitHub-hosted source.

Options:
  --help  Show this message and exit.
```

## `baseballpy refs update`

```text
Usage: baseballpy refs update [OPTIONS]

  Resolve the latest commit SHA of each source (set GITHUB_TOKEN to avoid rate limits).

Options:
  --dry-run  Resolve and print the latest SHAs without writing.
  --help     Show this message and exit.
```

## `baseballpy run`

```text
Usage: baseballpy run [OPTIONS] PLAN

  Work through a plan and keep it going: retry what fails, repeat it on a timer.

  Each stage runs in its own child process, so a crash or a memory spike ends only that attempt. A
  failed stage is retried with growing waits and the next stage still runs. State is kept in
  `<home>/state/queue.json`; start the command again after a restart and it resumes the unfinished
  round. Stop it with Ctrl-C. It needs no operating-system scheduler, so it works the same on Linux,
  macOS and Windows.

Options:
  --every TEXT                    Start a new round this long after the last one began (30m, 6h, 1d)
                                  and keep going until stopped. Without it the command ends when the
                                  plan is done.
  --retries INTEGER RANGE         [default: 3; x>=0]
  --wait-initial FLOAT RANGE      [default: 60.0; x>=0]
  --wait-max FLOAT RANGE          [default: 900.0; x>=0]
  --speed-every TEXT              Every this often, measure the download speed from the audit log
                                  and say what limits it (`baseballpy speed`). 0 turns it off.
                                  [default: 10m]
  --max-gb FLOAT RANGE            [x>0]
  --min-free-gb FLOAT RANGE       [default: 5.0; x>=0]
  -c, --concurrency INTEGER RANGE
                                  [x>=1]
  --compact / --no-compact        After each finished stage, merge the small files it wrote (returns
                                  disk space).  [default: compact]
  --dry-run                       Show the stages and the settings; run nothing.
  --help                          Show this message and exit.
```

## `baseballpy speed`

```text
Usage: baseballpy speed [OPTIONS]

  Measure the download speed from the audit log and name what limits it.

  Per host: requests per second against the rate limit, how long an answer takes, how much of the
  in-flight allowance is used, and the limit in one sentence (the rate limit, the host, or the
  program's own work). It reads the log only; it changes nothing.

Options:
  --minutes FLOAT RANGE  Look at this many minutes of the audit log.  [default: 10.0; x>=0.5]
  --json                 Print the report as one JSON object.
  --help                 Show this message and exit.
```

## `baseballpy statcast`

```text
Usage: baseballpy statcast [OPTIONS]

  Download one date range of Statcast pitches into a single file (not the lake).

  To fill the lake use `baseballpy ingest statcast --seasons YYYY`.

Options:
  -s, --start TEXT               Start date (YYYY-MM-DD)  [required]
  -e, --end TEXT                 End date (YYYY-MM-DD)  [required]
  -d, --destination TEXT         Target file (default: exports/statcast_pitches.<duckdb|parquet>
                                 inside the lake).
  -f, --format [duckdb|parquet]  Output format
  -t, --table TEXT               DuckDB table name
  --refresh                      Bypass local cache and force fresh download
  --help                         Show this message and exit.
```

## `baseballpy status`

```text
Usage: baseballpy status [OPTIONS]

  Show what the lake holds per source, what is running and what needs attention.

  Fast (it reads manifests, not data). For one row per dataset use `catalog status`; for gaps in a
  season use `catalog coverage`; to fetch what is new use `update`.

Options:
  --json  Print the overview as one JSON object.
  --help  Show this message and exit.
```

## `baseballpy stream`

```text
Usage: baseballpy stream [OPTIONS] GAME_PK

  Stream live pitch and play events for a game in real time or replay mode.

Options:
  --replay               Ignore stored watermark and emit every event again.
  --jsonl FILE           Append events as JSON objects to this file.
  --duckdb FILE          Upsert events into a DuckDB file destination.
  --table TEXT           Target table name when saving to DuckDB.  [default: live_events]
  --poll-interval FLOAT  Polling interval override in seconds.
  --max-events INTEGER   Stop streaming after processing N events.
  --json                 Print events as JSON lines to stdout.
  --help                 Show this message and exit.
```

## `baseballpy update`

```text
Usage: baseballpy update [OPTIONS]

  Bring the lake up to date: this season of Statcast and the MLB API, and the live Kalshi and
  Polymarket markets (the built-in `daily` plan; a rerun fetches only what is new).

Options:
  --max-gb FLOAT RANGE            Stop when the lake has grown by this many GB (measured as the drop
                                  in free space).  [x>0]
  --min-free-gb FLOAT RANGE       Refuse to start, and stop, when less than this much space would
                                  stay free.  [default: 5.0; x>=0]
  --refresh                       Bypass local cache and force fresh download.
  --dry-run                       Plan the jobs and the disk check; run nothing.
  -c, --concurrency INTEGER RANGE
                                  Max concurrent worker threads (minimum 1).  [x>=1]
  --json                          Print one JSON object per stage.
  --stage TEXT                    Run only this stage of the plan (its name or 1-based number);
                                  repeatable.
  --seasons TEXT                  Run the plan for these seasons instead (for example 2014-2019,
                                  2024,current); the size estimate follows. Stages without seasons
                                  are unchanged.
  --help                          Show this message and exit.
```

## `baseballpy verify-roundtrip`

```text
Usage: baseballpy verify-roundtrip [OPTIONS] [SOURCES]...

  Check that no value of the provider's text was lost or changed in our processed tables.

  For each dataset it re-reads sampled raw files as text and compares every cell with the stored
  value (integers by their text, so a dropped leading zero shows; floats by value, so a 32-bit float
  shows; timestamps by the instant they name), lists non-empty raw cells stored as NULL, raw rows
  missing from the processed data, and raw columns or JSON keys no schema column or _extras holds.
  CSV files are read as they are; MLB API JSON answers (loose files and the raw response log) are
  flattened by the same code the ingest uses, each scalar kept as the text the provider sent.
  Offline and read-only. A dataset with no raw reader or no raw files is reported as skipped with
  the reason, never as clean; a dataset where an error stopped the check is reported as error. Exit
  code 1 when any dataset shows a loss or an error.

Options:
  -d, --datasets TEXT    Dataset name(s) to check (repeatable; default: all).
  --files INTEGER RANGE  Raw files compared per dataset, spread over its seasons.  [default: 3;
                         x>=1]
  --full                 Read every raw file (not a sample) and also check the other way: processed
                         rows no raw row explains.
  --json                 Print the verdicts as JSON.
  --help                 Show this message and exit.
```

## `baseballpy verify-sample`

```text
Usage: baseballpy verify-sample [OPTIONS] SOURCE

  Download a small sample into a scratch home and compare it with the lake.

  The real lake is not touched. Every completed processed chunk of the sample is compared with the
  same chunk of the lake (rows sorted by the registered keys) and every raw file by sha256. Exit
  code 1 when any chunk or raw file differs; a chunk the lake never fetched is reported but is not a
  difference. A provider answer can change over time, so a difference is information to explain or
  fix.

Options:
  -s, --seasons TEXT     Season expression of the sample (for example 2024).
  -d, --datasets TEXT    Dataset(s) of the sample (repeatable).
  --limit INTEGER RANGE  Bound the per-game or per-person fan-out.  [x>=1]
  --keep                 Keep the scratch home (its path is printed).
  --all                  Print every difference (default: the first 30).
  --help                 Show this message and exit.
```
