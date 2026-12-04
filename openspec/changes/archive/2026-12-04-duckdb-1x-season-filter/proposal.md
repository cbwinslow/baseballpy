# DuckDB 1.x crashes on a season filter over some partitioned views

## Why
With DuckDB 1.4.4 and 1.5.4 (not 2.0.0), `bb.games(season=...)` raises `InternalException: SetMin or SetMax called with
Value that does not match statistics' column value`. `pyproject.toml` allows `duckdb>=1.0.0`, and a machine without
AVX2 (the homelab) cannot run 2.0.0, so users can hit it.

## What is known (2026-12-04)
- Not a CPU problem: seen on Linux without AVX2 and on the Windows PC.
- Needs: a season-partitioned view reading **one** Parquet file whose own `season` column is INTEGER or BIGINT, a
  window function (`QUALIFY row_number()`), and a filter on `season`. Two or more files, SMALLINT or text do not fail.
- Of the registered datasets in the owner's lake only `mlb_api/teams_season` and `mlb_api/team_affiliates` carry an
  integer `season`, and both have many files, so the owner's data was not affected. A new user with one season would be.
- The first report was a test fixture that wrote `schedule_hydrated.season` as a number; real files store text, and
  `bb.games(season=...)` works on the real lake. The fixture now uses the registered types.

## What Changes
The view reads such a column in its own type and casts it to SMALLINT, so the answer is the same on every version.
