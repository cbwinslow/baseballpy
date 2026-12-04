# DuckDB 1.x crashes on a season filter over some partitioned views

## Why
With DuckDB 1.4.4 and 1.5.4 (not 2.0.0), `bb.games(season=...)` raises `InternalException: SetMin or SetMax called with
Value that does not match statistics' column value`. `pyproject.toml` allows `duckdb>=1.0.0`, and a machine without
AVX2 (the homelab) cannot run 2.0.0, so users can hit it.

## What is known (2026-12-04)
- Seen on Linux without AVX2 and on the Windows PC: not a CPU problem.
- Needs: a partitioned view with `hive_types season SMALLINT`, Parquet files that carry their own `season` column of
  another type (`mlb_api/schedule_hydrated` stores it as string; the registry fixture does too), a window function
  (`QUALIFY row_number()`), and a filter on `season`. `statcast/pitches` has no `season` column in the file and is not
  affected.
- `SET disabled_optimizers='statistics_propagation'` avoids it. Rewriting the window (DISTINCT ON, subquery) does not.

## What Changes
Make the views give one consistent `season` column that does not trigger the bug (or require a fixed DuckDB where the
CPU allows it), with a test that runs the failing query on DuckDB 1.x.
