## ADDED Requirements

### Requirement: The Candlestick View Exposes One Coalesced Volume Column
The `kalshi_candlesticks` view MUST expose `volume_coalesced` equal to `COALESCE(volume, volume_fp)` for every row, leave the stored columns `volume` and `volume_fp` as the provider wrote them, and a check MUST fail when a candle has both columns set to different values or neither set.

#### Scenario: Coalesced column and the disagreement check
- **WHEN** a fixture holds candles with only `volume`, only `volume_fp`, both equal, both different and neither
- **THEN** the view column equals the coalesced value in every row and the check reports exactly the both-different and the neither rows
- Will be verified by `tests/test_kalshi_volume_view.py::test_the_view_coalesces_volume` and `tests/test_kalshi_volume_view.py::test_the_check_reports_disagreement_and_empty_rows`.
