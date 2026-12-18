# Contributing to baseballpy

Thank you for helping. Small, clear changes are the easiest to review.

## Set up

```text
git clone https://github.com/cbwinslow/baseballpy
cd baseballpy
uv sync --all-extras
uv run pytest -m "not live"
```

`pytest -m "not live"` makes no network calls. Tests marked `live` talk to real services; run them only when you
mean to. Before a pull request, also run `uv run ruff check .`, `uv run ruff format --check .` and `uv run pyright`.

## Rules

1. A new data source needs a typed schema, a download test using a recorded sample, and a row in
   `docs/DATA_LICENSES.md` that states the source's terms.
2. Be polite to servers: keep the rate limits, send an honest user agent and never retry a refusal.
3. A malformed row must raise an error. Never skip it silently.
4. Do not add third-party data files to the repository except small samples for tests, kept under `tests/fixtures`.
5. Add a line to `CHANGELOG.md`.

## Licence

baseballpy is GPL-3.0-or-later. By contributing you agree your change is released under the same licence.
