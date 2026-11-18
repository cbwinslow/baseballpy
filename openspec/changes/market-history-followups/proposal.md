# Proposal: market-history-followups

Requests R2, R3, R5, R6 and R7 of the `mlbpy` project (`mlbpy/docs/BASEBALLPY_REQUESTS.md`, 2026-11-17): the
cheap checks and fixes on the batch Kalshi and Polymarket sources. (R1 and R4 are in `market-recorder`.) The old change
`market-sources` stays as it is (its remaining rows are DEFERRED by the owner, 2026-11-11); this change takes the new,
specific items so they are not forgotten and do not wait for it.

## Why
- **R2.** Polymarket price history in the lake is hourly (`fidelity=60`, ADR 77). A lag study needs finer prices. A probe
  on 2026-11-17 showed the route accepts finer fidelity for closed markets (design section 1), so a finer dataset is
  possible today, from history, without waiting for the recorder.
- **R3.** The Polymarket trades route carries wallet addresses and profile names: personal data. Nobody has decided
  whether to ingest it; the question must be on record so it is not decided by accident.
- **R5.** Kalshi candles have two volume columns filled in different periods; users cannot use `volume` alone.
- **R6.** Many column descriptions in `docs/sources/kalshi.md` and `polymarket.md` are `TODO`.
- **R7.** Kalshi MLB game contracts start on 2025-04-16 in the lake; we must know whether older or differently named
  game series exist.

## What changes
1. R2: record the measured answer (done in this pass), add a reproducible probe script and probe JSON, and add an
   opt-in finer price dataset (`prices_fine`, a separate dataset, ADR 149) so the hourly table is unchanged.
2. R3: an open ADR question (ADR 148); nothing is ingested until the owner decides.
3. R5: prove the columns never disagree (done once by hand, to be a script) and expose one coalesced column in the
   view, leaving the stored columns exactly as written.
4. R6: fill the descriptions through the existing mechanism (`docs/columns/<source>.json`,
   `scripts/build_column_descriptions.py`), citing provider pages only.
5. R7: a sweep of the series list across categories plus the historical-market route, answer written into
   `docs/sources/kalshi.md`.

## Not in this change
- Any recorder or websocket work (`market-recorder`).
- Linking markets to games (mlbpy).
- The deferred `market-sources` rows (homelab import, contract check against the OpenAPI spec).

## Impact
- Specs: `polymarket-ingestion` (fine prices), `kalshi-ingestion` (coalesced volume view column).
- Code: a Polymarket dataset and option, a view column, a script and probe JSON per check.
- Docs: `docs/sources/polymarket.md`, `docs/sources/kalshi.md`, `docs/columns/*.json`.
- Rollback: the new dataset and the view column are additive.

## Owner needs
- R3: one decision (ingest wallet-level trades, and how), recommended "not now".
- R2: approve the real fine-price download once its size estimate is shown (task 1.4).

Handoff for a new session: `openspec/changes/market-recorder/HANDOFF.md` (shared context for both changes).
