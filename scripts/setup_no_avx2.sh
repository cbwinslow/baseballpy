#!/bin/sh
# Install the project on a CPU without AVX2 (the current duckdb and polars wheels stop with "Illegal instruction").
# Run from the repository root. Afterwards call .venv/bin/baseballpy: a plain `uv run` or `uv sync` puts the locked
# versions back (set UV_NO_SYNC=1 if you must use `uv run`).
set -eu
uv=$(command -v uv || echo "$HOME/.local/bin/uv") # uv is not on PATH in a non-interactive ssh shell
"$uv" sync --all-extras --python 3.12
polars_version=$(.venv/bin/python -c 'from importlib.metadata import version; print(version("polars"))')
"$uv" pip install --python .venv/bin/python "duckdb==1.5.4" "polars[rtcompat]==${polars_version}"
.venv/bin/python -W ignore -c 'import duckdb, polars; print("duckdb", duckdb.__version__, "polars", polars.__version__, "ok")'
