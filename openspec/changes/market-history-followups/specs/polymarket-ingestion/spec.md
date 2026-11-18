## ADDED Requirements

### Requirement: Finer Price History Is An Opt-In Separate Dataset
The `prices_fine` dataset MUST be opt-in, keyed by `(token_id, t)` with a `fidelity` column, fetched in windows of at most 14 days for MLB game markets only, and MUST NOT change the rows, raw files or keys of the hourly `prices` dataset.

#### Scenario: Minute prices without touching hourly prices
- **WHEN** `prices_fine` is ingested for a closed game market with a mocked `prices-history` that answers per `fidelity`
- **THEN** the rows have the key and the fidelity column, no request spans more than 14 days, and the hourly `prices` output is byte-identical to a run without `prices_fine`
- Will be verified by `tests/test_polymarket_prices_fine.py::test_prices_fine_is_keyed_and_windowed` and `tests/test_polymarket_prices_fine.py::test_hourly_prices_are_unchanged`.
