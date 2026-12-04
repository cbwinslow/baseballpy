# A test writes into the real audit log

## Why
Running the test suite on the homelab added a `database_sync_views` line (for a database under `/tmp/pytest-...`) to
`~/.baseballpy/logs/audit.jsonl`, the real lake's log. Seen with `test_a_write_that_fails_leaves...`.

## What Changes
Tests never write outside their temporary folders, the audit log included.
