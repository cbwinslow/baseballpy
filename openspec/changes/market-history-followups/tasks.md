# Tasks: market-history-followups

Order: 1.1 (done), 1.2, 3.x, 5.1, 4.x, then 1.3 and 1.4; 2.1 waits for the owner. Tests first in every slice.

- [x] 1.1 R2: measured answer written into `docs/sources/polymarket.md` (fidelity accepted down to 1 minute, minute data
  back to April 2025 on the sample token, 14-day window limit holds). Done 2026-11-17 by hand with `curl`; evidence in
  design section 1.
- [ ] 1.2 R2: `scripts/probe_polymarket_fidelity.py` (through the shared HTTP client) repeats the probe on tokens chosen
  from the lake (new, old, thin, busy) and writes `docs/polymarket_probe.json`; the hand figures in the source doc are
  replaced by a pointer to it. Done when the script runs and the JSON confirms or corrects design section 1.
- [ ] 1.3 R2: tests first and then the opt-in dataset `polymarket.prices_fine` (ADR 149: separate dataset, key
  `(token_id, t)`, `fidelity` column, windows of at most 14 days, game markets only, dry-run estimate), view, generated
  docs, spec delta. Done when its tests, `docs generate --check` and `openspec validate --specs` pass and the hourly
  `prices` output is byte-identical to before.
- [ ] 1.4 R2: size estimate for minute prices of the 2025 and 2026 MLB game markets, owner approval, the real download
  into the lake, `verify-roundtrip`, counts in design. Done when the dataset is stored, round-trip is clean and the
  numbers are in design and `docs/sources/polymarket.md`.
- [ ] 2.1 R3: owner decision on Polymarket trades with wallet addresses (ADR 148): not now, trades without personal
  fields, or trades with keyed hashing. Done when ADR 148 says Accepted with the choice; if the choice is to ingest,
  the new tasks are added here and to the backlog before any code.
- [ ] 3.1 R5: tests first, `scripts/check_kalshi_candle_volume.py`: for `volume`/`volume_fp` (and
  `open_interest`/`open_interest_fp`) no candle has both unequal values or neither; the script exits 1 otherwise.
  Done when the script runs on the lake, the result is in `docs/sources/kalshi.md` and the test (on a small fixture) passes.
- [ ] 3.2 R5: expose one coalesced column (`volume_coalesced`, and open interest if 3.1 shows the same pattern) in the
  `kalshi_candlesticks` view through a declarative view-column mechanism (ADR if a new registry field is needed),
  stored columns unchanged, documented in the generated source doc. Done when a DuckDB test shows the view column
  equals `COALESCE` of the two for every row and `docs generate --check` passes.
- [ ] 4.1 R6: inventory every `TODO` description of `docs/sources/kalshi.md` and `polymarket.md` by dataset, find the
  provider page that defines each (Kalshi OpenAPI pages, Polymarket Gamma and CLOB references), and list the columns no
  provider page defines. Done when the inventory with sources is written into design.
- [ ] 4.2 R6: fill `docs/columns/kalshi.json` and `docs/columns/polymarket.json` (with `_sources`) through
  `scripts/build_column_descriptions.py`, regenerate the docs, raise `docs/columns/coverage_baseline.json`, and add a
  "no provider description" table with evidence to each source doc for what remains. Done when no `TODO` cell is
  left without an entry in that table and `docs coverage` passes with the higher baseline.
- [ ] 5.1 R7: probe the series list in all categories, the historical-markets route for `KXMLBGAME` before 2025-04-16 and
  an event title search for "MLB" and "baseball"; write `docs/kalshi_series_probe.json`; write the answer (older
  series exist or not, in scope or not) into `docs/sources/kalshi.md`. Done when the answer and the probe JSON are
  committed; if an older game series exists, a new task is added to ingest it.
- [ ] 6.1 Close: spec deltas merged (`polymarket-ingestion`, `kalshi-ingestion`) with `Verified by` lines, ADRs 148 and
  149 final, docs synced, gates green, change archived. Done when `openspec validate --specs` passes and the change is
  under `openspec/changes/archive/`.
