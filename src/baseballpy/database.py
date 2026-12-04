"""Consolidated DuckDB catalog: views over the ``processed/`` tier of the data lake.

Views are registry-driven (:data:`baseballpy.core.datasets.DATASETS`), read only
``processed/`` Parquet (never ``raw/`` or ``cache/``), and hold no data copies.
"""

import json
import logging
import os
import re
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from baseballpy.core.audit import default_audit_logger
from baseballpy.core.config import LakeConfig
from baseballpy.core.datasets import DATASETS, LIVE_TO_STORED_DATASET, with_lineage
from baseballpy.core.layout import hint_if_legacy
from baseballpy.core.listing import dataset_files, dataset_glob, visible_parquet
from baseballpy.core.sql import quote_ident, quote_literal
from baseballpy.sources import catalog

logger = logging.getLogger(__name__)

_SEASON_DIR = re.compile(r"season=(\d{4})")
_SAFE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

CROSSWALK_VIEW = "v_player_crosswalk"
GAME_CROSSWALK_VIEW = "v_game_crosswalk"
TEAM_CROSSWALK_VIEW = "v_team_crosswalk"
VENUE_CROSSWALK_VIEW = "v_venue_crosswalk"
#: dataset view -> view with one row per dataset key (ADR 119). Savant sends every 2026 ``hit_into_play``
#: pitch twice, byte-identical; the dataset keeps the rows as sent, this view drops the repeats.
UNIQUE_KEY_VIEWS = {"statcast_pitches": "v_pitches_unique"}
#: suffix of the open-games view of a live dataset: its rows minus the games already stored (ADR 137)
OPEN_VIEW_SUFFIX = "_open"
#: the schedule lists a postponed or rescheduled game once per date it was on the calendar (same game_pk);
#: the crosswalk keeps the row of the date it was played (a postponed or cancelled row only when nothing else exists)
_ONE_ROW_PER_GAME = (
    "(SELECT * FROM mlb_schedule_hydrated QUALIFY row_number() OVER ("
    "PARTITION BY game_pk ORDER BY status_detailed_state IN ('Postponed', 'Cancelled', 'Scheduled'), "
    "official_date DESC) = 1)"
)
SEASON_CATALOG_VIEW = "v_season_catalog"
CROSSWALK_COLUMNS = (
    "key_person",
    "key_uuid",
    "key_mlbam",
    "key_retro",
    "key_bbref",
    "key_bbref_minors",
    "key_fangraphs",
    "name_first",
    "name_last",
    "mlb_played_first",
    "mlb_played_last",
)


class DatabaseReadOnlyError(RuntimeError):
    """Raised when a read-only connection needs views that have not been created yet."""


class DatabaseTooNewError(RuntimeError):
    """The database file was written by a newer DuckDB than the one installed."""


def is_newer_format(exc: BaseException) -> bool:
    """Whether a DuckDB error says the file comes from a newer DuckDB version."""
    return isinstance(exc, duckdb.IOException) and "newer version of DuckDB" in str(exc)


def _load_footer_cache(path: Path) -> dict[str, list[int]]:
    """Row counts of Parquet footers already read: ``relative path -> [size, mtime_ns, rows]`` (empty when unreadable)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_footer_cache(path: Path, entries: dict[str, list[int]]) -> None:
    """Write the footer cache atomically; a failure only costs the next run a re-read, so it is logged, not raised."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        staging = path.with_name(path.name + ".tmp")
        staging.write_text(json.dumps(entries), encoding="utf-8", newline="\n")
        staging.replace(path)
    except OSError as exc:
        logger.warning("could not save the footer cache %s: %s", path, exc)


def _schema_state(files: list[Path], schema: pa.Schema) -> tuple[str | None, bool]:
    """``(odd file, mixed kinds)`` from the files at the edges of a dataset (first and last folder, first
    and last file of each).

    A file is either a *legacy* file (exactly the registered columns) or a *segment* file (the registered
    columns plus the lineage column, ADR 95). ``odd`` is a file that is neither: a strict view takes its
    columns from one file, so such a file silently loses columns in SQL (ADR 87). ``mixed`` is true when
    both kinds are present: the view then merges columns by name, which is correct and needs no warning.
    ``baseballpy catalog layout`` checks every file.
    """
    by_folder: dict[Path, list[Path]] = {}
    for path in files:
        by_folder.setdefault(path.parent, []).append(path)
    folders = sorted(by_folder)
    edge = dict.fromkeys([folders[0], folders[-1]] if folders else [])
    kinds: set[str] = set()
    for folder in edge:
        group = by_folder[folder]
        for file in dict.fromkeys(group[:1] + group[-1:]):
            held = pq.read_schema(file)
            if held.equals(schema, check_metadata=False):
                kinds.add("legacy")
            elif held.equals(with_lineage(schema), check_metadata=False):
                kinds.add("segment")
            else:
                return file.name, False
    return None, len(kinds) > 1


#: files that carry a wider ``season`` column than the view's SMALLINT
_WIDE_SEASON_SQL = {pa.int32(): "INTEGER", pa.int64(): "BIGINT"}


def _view_sql(
    files_glob: Path, partitioned: bool, strict: bool, season_type: pa.DataType | None = None
) -> str:
    """``SELECT`` over a dataset's parquet parts (one consistent ``season`` column if hive).

    Registered datasets have one strict schema, so every part has the same columns and the view
    skips ``union_by_name`` (which makes DuckDB open every file to merge schemas). Datasets that
    are not registered yet (untyped) keep the merge.

    ``season_type`` is the type of the files' own ``season`` column. DuckDB 1.x raises an internal
    error when a wider integer is read as SMALLINT from a single file (window plus season filter),
    so such a column is read in its own type and cast afterwards.
    """
    wide = _WIDE_SEASON_SQL.get(season_type) if partitioned else None
    columns = "* REPLACE (CAST(season AS SMALLINT) AS season)" if wide else "*"
    parts: list[str] = []
    if partitioned:
        parts += ["hive_partitioning = true", f"hive_types = {{'season': '{wide or 'SMALLINT'}'}}"]
    if not strict:
        parts.append("union_by_name = true")
    options = "".join(f", {p}" for p in parts)
    return f"SELECT {columns} FROM read_parquet({quote_literal(files_glob.as_posix())}{options})"  # noqa: S608 - glob/options are quoted with quote_literal


class BaseballDatabase:
    """Manages an embedded DuckDB database whose views cover every ingested dataset."""

    def __init__(
        self,
        db_path: Path | str | None = None,
        cache_config: LakeConfig | None = None,
        read_only: bool = False,
    ) -> None:
        catalog.register_all()
        self.cache_config = cache_config or LakeConfig()
        hint_if_legacy(self.cache_config)
        if db_path is None:
            self.db_path = self.cache_config.database_path
        elif str(db_path) == ":memory:":
            self.db_path = Path(":memory:")
        else:
            self.db_path = Path(db_path)
        self.read_only = read_only

    def _open(self, read_only: bool) -> duckdb.DuckDBPyConnection:
        if not read_only and str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            return duckdb.connect(database=str(self.db_path), read_only=read_only)
        except duckdb.IOException as exc:
            if not is_newer_format(exc):
                raise
            # The catalog holds only views (no data), so a file from a newer DuckDB is rebuilt;
            # a file the user pointed us at by hand is never touched.
            if read_only or self.db_path != self.cache_config.database_path:
                raise DatabaseTooNewError(
                    f"{self.db_path} was written by a newer DuckDB than the installed {duckdb.__version__}. "
                    "Run `baseballpy db sync` (it rebuilds the view catalog) or upgrade duckdb."
                ) from exc
            aside = self.db_path.with_name(self.db_path.name + ".newer-duckdb")
            self.db_path.replace(aside)
            logger.warning(
                "%s was written by a newer DuckDB than %s; moved it to %s and rebuilt the views",
                self.db_path,
                duckdb.__version__,
                aside,
            )
            return duckdb.connect(database=str(self.db_path), read_only=read_only)

    def connect(self) -> duckdb.DuckDBPyConnection:
        """Open a connection; read-write syncs views, read-only requires them to exist."""
        con = self._open(self.read_only)
        if self.read_only:
            try:
                self._require_views(con)
            except DatabaseReadOnlyError:
                con.close()
                raise
        else:
            self.sync_views(con)
        return con

    @contextmanager
    def session(self) -> Generator[duckdb.DuckDBPyConnection, None, None]:
        """Context manager providing an active DuckDB connection."""
        con = self.connect()
        try:
            yield con
        finally:
            con.close()

    def _dataset_files(
        self, source: str, dataset: str, *, by_season: bool | None = None
    ) -> list[Path]:
        """The data files of a dataset: by the registered layout, or any layout when ``by_season`` is None."""
        root = self.cache_config.processed_dir(source, dataset)
        if by_season is None:
            return sorted(visible_parquet(root))
        return dataset_files(root, by_season=by_season)

    def expected_views(self) -> dict[str, tuple[Path, bool, bool]]:
        """``view -> (parquet glob, hive-partitioned, strict schema)`` for datasets with data.

        Registered datasets come first; directories under ``processed/`` that are not in the
        registry yet (untyped Lahman tables, Savant leaderboards) are discovered with a warning
        so their data stays queryable.
        """
        views: dict[str, tuple[Path, bool, bool]] = {}
        known: set[tuple[str, str]] = set()
        for spec in DATASETS.values():
            known.add((spec.source, spec.name))
            by_season = spec.partition == "season"
            if self._dataset_files(spec.source, spec.name, by_season=by_season):
                root = self.cache_config.processed_dir(spec.source, spec.name)
                views[spec.view] = (dataset_glob(root, by_season=by_season), by_season, True)
        processed = self.cache_config.processed_root
        if processed.exists():
            for source_dir in sorted(p for p in processed.iterdir() if p.is_dir()):
                for dataset_dir in sorted(p for p in source_dir.iterdir() if p.is_dir()):
                    if (source_dir.name, dataset_dir.name) in known:
                        continue
                    if not self._dataset_files(source_dir.name, dataset_dir.name):
                        continue
                    view = f"{source_dir.name}_{dataset_dir.name}".lower()
                    if not _SAFE_NAME.match(view) or view in views:
                        logger.warning("skipping unregistered dataset dir %s", dataset_dir)
                        continue
                    partitioned = any(
                        _SEASON_DIR.fullmatch(p.name) for p in dataset_dir.iterdir() if p.is_dir()
                    )
                    views[view] = (dataset_dir / "**" / "*.parquet", partitioned, False)
        return views

    def _require_views(self, con: duckdb.DuckDBPyConnection) -> int:
        existing = {
            row[0]
            for row in con.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_type = 'VIEW'"
            ).fetchall()
        }
        missing = sorted(set(self.expected_views()) - existing)
        if missing:
            raise DatabaseReadOnlyError(
                f"read-only database is missing views {missing}; "
                "run `baseballpy db sync` (read-write) first"
            )
        return len(existing)

    def _season_catalog_rows(
        self,
    ) -> list[tuple[str, str, int | None, int, int, str, int, float]]:
        """``(source, dataset, season, rows, files, view, bytes, newest_mtime)`` per season folder.

        Rows come from the Parquet footers; ``view`` is the registry view name (the lower-cased
        ``<source>_<dataset>`` for a folder the registry does not know, as ``expected_views`` does).
        """
        grouped: dict[tuple[str, str, int | None], list[float]] = {}
        processed = self.cache_config.processed_root
        if not processed.exists():
            return []
        cache_path = self.cache_config.home / "cache" / "footer_rows.json"
        known = _load_footer_cache(cache_path)
        found: list[tuple[Path, tuple[str, ...], int | None, os.stat_result]] = []
        for path in visible_parquet(processed):
            rel = path.relative_to(processed).parts
            if len(rel) < 3:
                continue
            match = next((m for part in rel if (m := _SEASON_DIR.fullmatch(part))), None)
            found.append((path, rel, int(match.group(1)) if match else None, path.stat()))
        # a footer is opened only for a new or changed file, and those reads (disk waits) run side by side
        todo = [
            f
            for f in found
            if not (
                (c := known.get("/".join(f[1]))) is not None
                and c[0] == f[3].st_size
                and c[1] == f[3].st_mtime_ns
            )
        ]
        with ThreadPoolExecutor(max_workers=16) as pool:
            counted = dict(
                zip(
                    ("/".join(f[1]) for f in todo),
                    pool.map(lambda f: pq.ParquetFile(f[0]).metadata.num_rows, todo),
                    strict=True,
                )
            )
        kept: dict[str, list[int]] = {}
        for _path, rel, season, stat in found:
            key = "/".join(rel)
            num_rows = counted[key] if key in counted else known[key][2]
            kept[key] = [stat.st_size, stat.st_mtime_ns, num_rows]
            entry = grouped.setdefault((rel[0], rel[1], season), [0, 0, 0, 0.0])
            entry[0] += num_rows
            entry[1] += 1
            entry[2] += stat.st_size
            entry[3] = max(entry[3], stat.st_mtime)
        _save_footer_cache(cache_path, kept)
        views = {(s.source, s.name): s.view for s in DATASETS.values()}
        return [
            (
                src,
                ds,
                season,
                int(rows),
                int(files),
                views.get((src, ds)) or f"{src}_{ds}".lower(),
                int(size),
                newest,
            )
            for (src, ds, season), (rows, files, size, newest) in sorted(
                grouped.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2] or 0)
            )
        ]

    def _create_season_catalog(self, con: duckdb.DuckDBPyConnection) -> None:
        """The lake inventory: what is held per dataset and season, where to query it, how big."""
        rows = self._season_catalog_rows()
        if not rows:
            con.execute(
                f"CREATE OR REPLACE VIEW {SEASON_CATALOG_VIEW} AS "
                "SELECT NULL::VARCHAR AS source, NULL::VARCHAR AS dataset, "
                "NULL::SMALLINT AS season, NULL::BIGINT AS row_count, "
                "NULL::BIGINT AS files, NULL::VARCHAR AS view_name, "
                "NULL::BIGINT AS bytes, NULL::TIMESTAMP AS last_written_at WHERE false"
            )
            return
        values = ", ".join(
            f"({quote_literal(src)}, {quote_literal(ds)}, "
            f"{'NULL' if season is None else season}, {n}, {files}, {quote_literal(view)}, "
            f"{size}, {quote_literal(datetime.fromtimestamp(newest, UTC).strftime('%Y-%m-%d %H:%M:%S'))})"
            for src, ds, season, n, files, view, size, newest in rows
        )
        con.execute(
            f"CREATE OR REPLACE VIEW {SEASON_CATALOG_VIEW} AS "  # noqa: S608 - constant view name
            f"SELECT source::VARCHAR AS source, dataset::VARCHAR AS dataset, "
            f"season::SMALLINT AS season, row_count::BIGINT AS row_count, files::BIGINT AS files, "
            f"view_name::VARCHAR AS view_name, bytes::BIGINT AS bytes, "
            f"last_written_at::TIMESTAMP AS last_written_at "
            f"FROM (VALUES {values}) AS t(source, dataset, season, row_count, files, view_name, "
            f"bytes, last_written_at)"
        )

    @staticmethod
    def _open_views() -> list[str]:
        """Names of the open-games views (one per live dataset in the registry)."""
        return [
            DATASETS[key].view + OPEN_VIEW_SUFFIX
            for key in LIVE_TO_STORED_DATASET
            if key in DATASETS
        ]

    def _drop_stale_views(self, con: duckdb.DuckDBPyConnection) -> None:
        """Drop views whose data folder is gone (after a rename or a deleted dataset).

        The database holds views only, so dropping loses nothing; without it a renamed table would
        leave its old view behind and every query of it would fail.
        """
        keep = {
            *self.expected_views(),
            CROSSWALK_VIEW,
            GAME_CROSSWALK_VIEW,
            TEAM_CROSSWALK_VIEW,
            VENUE_CROSSWALK_VIEW,
            SEASON_CATALOG_VIEW,
            *UNIQUE_KEY_VIEWS.values(),
            *self._open_views(),
        }
        for (name,) in con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_type = 'VIEW'"
        ).fetchall():
            if name not in keep:
                logger.info("dropping stale view %s (its data folder is gone)", name)
                con.execute(f"DROP VIEW IF EXISTS {quote_ident(name)}")

    def sync_views(self, con: duckdb.DuckDBPyConnection | None = None) -> int:
        """Create or replace a view per dataset that has Parquet on disk; returns the count."""
        if self.read_only and con is None:
            raise DatabaseReadOnlyError("cannot sync views on a read-only database")
        close_con = con is None
        if con is None:
            con = self._open(False)
        try:
            with default_audit_logger.track(
                operation="database_sync_views",
                source="database",
                destination=str(self.db_path),
            ) as tracker:
                views_registered = 0
                specs = {s.view: s for s in DATASETS.values()}
                for view, (pattern, partitioned, strict) in self.expected_views().items():
                    spec = specs.get(view)
                    season_type = None
                    if spec is not None and "season" in spec.schema.names:
                        season_type = spec.schema.field("season").type
                    if strict and spec is not None:
                        files = self._dataset_files(spec.source, spec.name, by_season=partitioned)
                        odd, mixed = _schema_state(files, spec.schema)
                        strict = not mixed
                        if odd is not None:
                            logger.warning(
                                "view %s: %s differs from the registered schema, so SQL may miss "
                                "columns; run `baseballpy compact` to rewrite old files",
                                view,
                                odd,
                            )
                    con.execute(
                        f"CREATE OR REPLACE VIEW {quote_ident(view)} AS "
                        f"{_view_sql(pattern, partitioned, strict, season_type)}"
                    )
                    views_registered += 1

                existing = {
                    row[0]
                    for row in con.execute(
                        "SELECT table_name FROM information_schema.tables WHERE table_type = 'VIEW'"
                    ).fetchall()
                }
                if "chadwick_register" in existing:
                    columns = {
                        row[0] for row in con.execute("DESCRIBE chadwick_register").fetchall()
                    }
                    wanted = [c for c in CROSSWALK_COLUMNS if c in columns]
                    if wanted:
                        con.execute(
                            f"CREATE OR REPLACE VIEW {CROSSWALK_VIEW} AS "  # noqa: S608 - identifiers are quoted with quote_ident
                            f"SELECT {', '.join(quote_ident(c) for c in wanted)} "
                            "FROM chadwick_register"
                        )
                        views_registered += 1

                if "mlb_schedule_hydrated" in existing:
                    if "retrosheet_box_games" in existing:
                        con.execute(
                            f"CREATE OR REPLACE VIEW {GAME_CROSSWALK_VIEW} AS "  # noqa: S608 - constant view name
                            "SELECT "
                            "    s.game_pk, "
                            "    r.game_id AS retro_game_id, "
                            "    s.official_date AS game_date, "
                            "    s.season, "
                            "    s.game_number, "
                            "    s.game_type, "
                            "    s.teams_home_team_id AS home_team_id_mlb, "
                            "    upper(s.teams_home_team_team_code) AS home_team_retro, "
                            "    s.teams_home_team_name AS home_team_name, "
                            "    s.teams_away_team_id AS away_team_id_mlb, "
                            "    upper(s.teams_away_team_team_code) AS away_team_retro, "
                            "    s.teams_away_team_name AS away_team_name, "
                            "    s.venue_id, "
                            "    s.venue_name "
                            f"FROM {_ONE_ROW_PER_GAME} s "  # noqa: S608 - constant text
                            "LEFT JOIN retrosheet_box_games r "
                            "  ON s.official_date = r.date "
                            "  AND s.sport_id = 1 "
                            "  AND s.status_detailed_state NOT IN ('Postponed', 'Cancelled', 'Scheduled') "
                            "  AND upper(s.teams_home_team_team_code) = r.hometeam "
                            "  AND s.game_number = (CASE WHEN right(r.game_id, 1) = '0' THEN 1 ELSE cast(right(r.game_id, 1) as INT) END)"
                        )
                    else:
                        con.execute(
                            f"CREATE OR REPLACE VIEW {GAME_CROSSWALK_VIEW} AS "  # noqa: S608 - constant view name
                            "SELECT "
                            "    s.game_pk, "
                            "    NULL::VARCHAR AS retro_game_id, "
                            "    s.official_date AS game_date, "
                            "    s.season, "
                            "    s.game_number, "
                            "    s.game_type, "
                            "    s.teams_home_team_id AS home_team_id_mlb, "
                            "    upper(s.teams_home_team_team_code) AS home_team_retro, "
                            "    s.teams_home_team_name AS home_team_name, "
                            "    s.teams_away_team_id AS away_team_id_mlb, "
                            "    upper(s.teams_away_team_team_code) AS away_team_retro, "
                            "    s.teams_away_team_name AS away_team_name, "
                            "    s.venue_id, "
                            "    s.venue_name "
                            f"FROM {_ONE_ROW_PER_GAME} s"  # noqa: S608 - constant text
                        )
                    views_registered += 1

                if "mlb_teams_season" in existing:
                    con.execute(
                        f"CREATE OR REPLACE VIEW {TEAM_CROSSWALK_VIEW} AS "  # noqa: S608 - constant view name
                        "SELECT DISTINCT "
                        "    id AS team_id_mlb, "
                        "    abbreviation AS team_abbr_mlb, "
                        "    upper(team_code) AS team_code_retro, "
                        "    name AS team_name, "
                        "    league_id AS league_id_mlb, "
                        "    division_id AS division_id_mlb, "
                        "    active "
                        "FROM mlb_teams_season"
                    )
                    views_registered += 1

                if "mlb_venues_hydrated" in existing:
                    con.execute(
                        f"CREATE OR REPLACE VIEW {VENUE_CROSSWALK_VIEW} AS "  # noqa: S608 - constant view name
                        "SELECT "
                        "    id AS venue_id, "
                        "    name AS venue_name, "
                        "    location_city AS city, "
                        "    location_state AS state, "
                        "    location_country AS country, "
                        "    location_default_coordinates_latitude AS latitude, "
                        "    location_default_coordinates_longitude AS longitude, "
                        "    location_elevation AS elevation, "
                        "    field_info_capacity AS capacity, "
                        "    field_info_roof_type AS roof_type, "
                        "    field_info_turf_type AS turf_type, "
                        "    field_info_left_line AS field_left_line, "
                        "    field_info_center AS field_center, "
                        "    field_info_right_line AS field_right_line, "
                        "    active "
                        "FROM mlb_venues_hydrated"
                    )
                    views_registered += 1
                for base, unique in UNIQUE_KEY_VIEWS.items():
                    spec = specs.get(base)
                    if base in existing and spec is not None and spec.keys:
                        have = {
                            row[0]
                            for row in con.execute(f"DESCRIBE {quote_ident(base)}").fetchall()
                        }
                        if not set(spec.keys) <= have:
                            continue  # files written with fewer columns than the key (a partial table)
                        con.execute(
                            f"CREATE OR REPLACE VIEW {quote_ident(unique)} AS "  # noqa: S608 - identifiers are quoted with quote_ident
                            f"SELECT * FROM {quote_ident(base)} QUALIFY row_number() OVER "
                            f"(PARTITION BY {', '.join(quote_ident(k) for k in spec.keys)}) = 1"
                        )
                        views_registered += 1
                for live_key, stored_key in LIVE_TO_STORED_DATASET.items():
                    live = DATASETS.get(live_key)
                    stored = DATASETS.get(stored_key)
                    if live is None or live.view not in existing:
                        continue
                    hide = (
                        f" WHERE NOT EXISTS (SELECT 1 FROM {quote_ident(stored.view)} s WHERE s.game_pk = l.game_pk)"  # noqa: S608 - identifiers are quoted with quote_ident
                        if stored is not None and stored.view in existing
                        else ""
                    )
                    con.execute(
                        f"CREATE OR REPLACE VIEW {quote_ident(live.view + OPEN_VIEW_SUFFIX)} AS "  # noqa: S608 - identifiers are quoted with quote_ident
                        f"SELECT * FROM {quote_ident(live.view)} l{hide}"
                    )
                    views_registered += 1
                self._create_season_catalog(con)
                views_registered += 1
                self._drop_stale_views(con)

                tracker.set_records(views_registered)
                return views_registered
        finally:
            if close_con:
                con.close()


def connect_db(
    db_path: Path | str | None = None,
    cache_config: LakeConfig | None = None,
    read_only: bool = False,
) -> duckdb.DuckDBPyConnection:
    """Connect to the consolidated DuckDB baseball database and return an active connection."""
    db = BaseballDatabase(db_path=db_path, cache_config=cache_config, read_only=read_only)
    return db.connect()


def sync_database(
    db_path: Path | str | None = None,
    cache_config: LakeConfig | None = None,
) -> int:
    """Synchronize every processed dataset into DuckDB views (read-write)."""
    db = BaseballDatabase(db_path=db_path, cache_config=cache_config)
    return db.sync_views()
