## ADDED Requirements

### Requirement: A Season Filter Works On Every Supported DuckDB
A season-partitioned view MUST answer a query that combines a window function with a filter on `season` on every DuckDB version the package allows, MUST give `season` as SMALLINT, and MUST keep pruning files by season. Where the files carry their own `season` column as INTEGER or BIGINT, the view MUST read it in that type and cast it afterwards.

#### Scenario: One file with a wider season column
- **WHEN** a dataset with one file and an integer `season` column is queried with `QUALIFY row_number()` and `WHERE season = 2024`
- **THEN** the rows come back and `season` is SMALLINT
- Verified by `tests/test_season_filter.py::test_season_filter_with_a_window_over_one_file`.
