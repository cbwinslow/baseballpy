# Design

## Compared (DuckDB 1.5.4, one file)
| View definition | INTEGER | BIGINT |
|---|---|---|
| `hive_types season SMALLINT` (before) | InternalException | InternalException |
| hive type = file type, no cast | works, but `season` is INTEGER | InternalException |
| hive type = file type, then `REPLACE (CAST(season AS SMALLINT))` | works, SMALLINT | works, SMALLINT |

`SET disabled_optimizers='statistics_propagation'` also avoids the error, but only on connections baseballpy opens and
at a cost to every query, so it was not used.

## Evidence
- New test failed with the InternalException on 1.5.4 before the fix.
- After it: season filter, crosswalk, access and schema evolution tests: 29 passed, 1 skipped on 1.5.4 and on 2.0.0.
- A two-file probe still read 1 of 2 files for one season (pruning kept).
