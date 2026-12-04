"""A season filter over a partitioned view whose single file carries its own integer ``season`` column.

DuckDB 1.x raised ``InternalException`` for this shape when the query also had a window function.
"""

from dataclasses import replace
from pathlib import Path

import pyarrow as pa
import pytest

from baseballpy.core.config import LakeConfig
from baseballpy.core.datasets import DATASETS, get_dataset
from baseballpy.core.stores import ProcessedStore
from baseballpy.database import BaseballDatabase
from baseballpy.sources import catalog


@pytest.mark.parametrize("season_type", [pa.int32(), pa.int64()])
def test_season_filter_with_a_window_over_one_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, season_type: pa.DataType
) -> None:
    catalog.register_all()
    cfg = LakeConfig(home=tmp_path)
    registered = get_dataset("mlb_api", "teams_season")
    schema = pa.schema(
        [pa.field("season", season_type) if f.name == "season" else f for f in registered.schema]
    )
    spec = replace(registered, schema=schema)
    monkeypatch.setitem(DATASETS, spec.key, spec)
    row = {f.name: [None, None] for f in spec.schema}
    row["id"] = [147, 111]
    row["season"] = [2024, 2024]
    ProcessedStore(cfg).put(spec, pa.table(row, schema=spec.schema), season=2024)

    database = BaseballDatabase(cache_config=cfg)
    database.sync_views()
    with database.session() as con:
        rows = con.execute(
            "SELECT id, typeof(season) FROM "
            "(SELECT * FROM mlb_teams_season QUALIFY row_number() OVER (PARTITION BY id) = 1) "
            "WHERE season = 2024 ORDER BY id"
        ).fetchall()
    assert rows == [(111, "SMALLINT"), (147, "SMALLINT")]
