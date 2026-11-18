# Design: market-history-followups

Status: PLAN plus first measurements (2026-11-17). Counts below are evidence for this change only; the documents get
numbers from probe JSON and generated dictionaries (AGENTS.md section 12.3), written by the scripts in the tasks.

## 1. R2: finer Polymarket price history (MEASURED 2026-11-17)

Method: public `GET https://clob.polymarket.com/prices-history?market=<token>&startTs&endTs&fidelity=<n>` (read-only,
no key), by hand with `curl`, a handful of requests, 1 s apart. Tokens came from the lake (`polymarket.prices`):
a closed game market of 2026-10-25 and a closed game market of 2025-04-30.

| Probe | Result |
|---|---|
| 2026 token, 1 day window, fidelity 60 / 30 / 10 / 5 / 1 | HTTP 200; points 22 / 44 / 135 / 278 / 1,392, so fidelity is accepted at every value tried, down to 1 minute |
| fidelity 2 and fidelity 0 | HTTP 200 (0 returned the same 1,392 points as 1: the finest the provider keeps) |
| 2025 token (April 2025), 1 day window, fidelity 1 | HTTP 200, 1,440 points (one per minute): minute data exists for 2025 games, at least for this token |
| 2026 token, 14 day window, fidelity 1 | HTTP 200, 2,944 points |
| 2026 token, 16 day window, fidelity 1 | HTTP 400, empty (the 15-day rule of `docs/sources/polymarket.md` holds at fidelity 1) |

Answer: **yes, `prices-history` serves minute-level prices for closed markets**, back to at least April 2025 on the one old
token tried; the hourly table in the lake is our own choice, not a provider limit. Not yet known: whether every
token has minute data (low-volume markets may have gaps: 1,392 of 1,440 points for the 2026 token), the size of
a full download, and whether very old markets keep minute data.

Decisions:
- A **separate opt-in dataset `prices_fine`** (ADR 149), not a changed `prices`: the hourly table, its raw files and its
  keys stay identical (section 15 reproducibility), and the user who wants minutes asks for them. Key
  `(token_id, t)`, plus `fidelity` as a column so a coarser run is distinguishable. Windows of at most 14 days.
- Size first: 1,440 rows per token-day. Which tokens (game markets only, `KXMLBGAME`-like scope: the MLB game
  moneyline markets of 2025 and 2026, not season-long markets) and the estimate come from the dry-run estimator before
  any download; the owner approves the run (task 1.4).
- The batch route (`POST /batch-prices-history`) stays unused (the client sends GET only), as in ADR 77.
- Evidence is reproduced by `scripts/probe_polymarket_fidelity.py` writing `docs/polymarket_probe.json`; once it exists,
  the hand figures in `docs/sources/polymarket.md` are replaced by a pointer to the JSON.

## 2. R3: Polymarket trades (OPEN, owner decision; ADR 148)

Personal data question: the v2 trades route returns trader wallet addresses and profile names. Options:
(a) do not ingest (recommended now: hourly or minute prices are enough until a model beats the closing price);
(b) ingest without personal fields (trade price, size, side, time, market only);
(c) ingest with wallet addresses hashed. A plain hash of a public address can be reversed by hashing the public
addresses, so (c) is pseudonymization, not anonymity, and needs a keyed hash with a secret kept outside the lake.
Nothing is built until the owner decides. If the answer is (b) or (c), new tasks are added to this change and the
backlog. The existing batch trades route (`data-api.polymarket.com/trades`) is already registered `unsupported`/deferred in `market-sources` task 2.5.

## 3. R5: Kalshi candle volume

Check run by hand on the lake, 2026-11-17 (DuckDB over `processed/kalshi/candlesticks`): the two columns are two separate
fills of one quantity: no candle has both, no candle has neither, and the two together cover every candle; so they can
never disagree. Both are `decimal(18,2)`. (The same pattern is expected for `open_interest` and `open_interest_fp`:
checked in task 3.1.)

Decisions:
- The stored columns stay exactly as the provider wrote them (zero-drop, AGENTS.md section 3).
- The coalesced column lives in the **DuckDB view**, not in Parquet: `volume_coalesced` = `COALESCE(volume, volume_fp)`
  (and the same for open interest if it holds). `volume` itself cannot be redefined because users already read it. If the
  dataset registry has no place for a computed view column, the minimal mechanism is a declarative `view_columns`
  field on the dataset spec with one generic builder (no per-dataset special case), and an ADR.
- The check is a script (`scripts/check_kalshi_candle_volume.py`) that fails when the columns ever disagree or both are
  empty, so a future provider change is noticed.

## 4. R6: TODO column descriptions

Mechanism that already exists: `docs/columns/<source>.json` with a `_sources` map, built by
`scripts/build_column_descriptions.py`, the coverage ratchet in `docs/columns/coverage_baseline.json`. Generated blocks of
`docs/sources/*.md` are never edited by hand. Kalshi descriptions already come from the official OpenAPI pages
(`kalshi_get_market` and similar); Polymarket has the largest gap. Plan: read the provider's own reference
(Gamma and CLOB API pages, OpenAPI) and cite it per column; a column whose meaning no provider page states stays
undescribed and is listed in a short table in the source doc with the evidence (so no cell says `TODO` without a recorded
reason). Never invent a description from the column name (same rule as ADR 34 and the Statcast work). The request's
"no TODO cells left" is therefore met as: every cell is either cited or sits on an explicit "no provider description" list.

## 5. R7: older or differently named Kalshi MLB game series

Preliminary evidence, 2026-11-17 (one request to `GET /series?category=Sports`, read-only, no key; compared with the lake's
`kalshi.series`): the live list holds 4,300 Sports series; every non-esports series with `MLB` in its ticker (186) is
already in the lake (189 in the lake: the extra three are league and World Series tickers by the scope rule); there is no
non-`KX` game series for MLB. The only pre-2025 MLB-named series in the lake is `MLBCBA` (one market opened
2021-11-02, a collective-bargaining market, not a game). Retired series do appear in the list (that one does), so this
suggests no older MLB game series exists on the platform. Not yet checked: other categories (MLB markets filed
outside Sports), the historical-markets route for `KXMLBGAME` before 2025-04-16, and a title search for "baseball" in
events. Those are task 5.1; the answer then goes into `docs/sources/kalshi.md` with a probe JSON.

Also seen: the live list includes game-like series the lake already has but mlbpy may not use yet
(`KXMLBSTGAME` spring training, `KXMLBF5` first five innings, `KXMLBRFI`, `KXMLBSPREAD`, `KXMLBTOTAL`); relevant for
the recorder's February plan.

## 6. Order

R2 (cheap, and the doc part is done) -> R5 -> R7 -> R6 -> R3 (waits for the owner). The tasks are independent
except 1.3 after 1.2 and 1.4 after 1.3.
