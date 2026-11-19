"""Configuration models for downloaders, cache managers, and sinks powered by Pydantic Settings."""

import os
import tomllib
import warnings
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from baseballpy.core.freshness import DEFAULT_TTLS, is_fresh

if TYPE_CHECKING:
    from baseballpy.core.atomic import ManifestTracker


ENV_FILE_VAR = "BASEBALLPY_ENV_FILE"


class EnvSettings(BaseSettings):
    """Settings base: reads ``BASEBALLPY_*`` variables, and a dotenv file only if ``BASEBALLPY_ENV_FILE`` names one.

    Nothing is read implicitly from the working directory (a stray ``.env`` must not change a run).
    """

    def __init__(self, **values: Any) -> None:
        values.setdefault("_env_file", os.environ.get(ENV_FILE_VAR))
        super().__init__(**values)


#: marks the root of a project folder (ADR 62)
PROJECT_MARKERS = ("pyproject.toml", ".git")
#: the global data folder in the user's home (ADR 135; a project folder only with [tool.baseballpy] home)
DATA_DIRNAME = ".baseballpy"
#: manifest file name: the leading underscore makes pandas/pyarrow folder reads skip it (ADR 63)
MANIFEST_NAME = "_manifest.json"
#: folder below ``raw/<source>/`` that holds the journals of live games (ADR 138); hidden by its underscore
LIVE_DIRNAME = "_live"
#: folder of the websocket market journals (hidden like ``_live``; ADR 145)
MARKET_WS_DIRNAME = "_market_ws"
LEGACY_MANIFEST_NAME = "manifest.json"


def find_project_root(start: Path | None = None) -> Path | None:
    """The nearest folder at or above ``start`` (default: the working directory) with a project marker."""
    here = (start or Path.cwd()).resolve()
    for folder in (here, *here.parents):
        if any((folder / marker).exists() for marker in PROJECT_MARKERS):
            return folder
    return None


def _project_setting(start: Path | None = None) -> tuple[Path, Path] | None:
    """``(home, pyproject)`` from the nearest ``[tool.baseballpy] home`` setting at or above ``start``.

    A relative ``home`` is taken relative to the folder of that ``pyproject.toml``. A file that cannot
    be read as TOML is skipped.
    """
    here = (start or Path.cwd()).resolve()
    for folder in (here, *here.parents):
        pyproject = folder / "pyproject.toml"
        if not pyproject.is_file():
            continue
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        tool = data.get("tool")
        section = tool.get("baseballpy") if isinstance(tool, dict) else None
        value = section.get("home") if isinstance(section, dict) else None
        if isinstance(value, str) and value.strip():
            return (folder / Path(value.strip()).expanduser()).resolve(), pyproject
    return None


def resolve_home() -> tuple[Path, str]:
    """The data folder and the reason it was chosen, in this order (ADR 135):

    1. the ``BASEBALLPY_HOME`` environment variable;
    2. the legacy ``BASEBALLPY_CACHE_DIR`` variable (its parent folder);
    3. ``home = "..."`` under ``[tool.baseballpy]`` in the nearest ``pyproject.toml`` (a project that
       wants its own copy of the data);
    4. the global folder ``~/.baseballpy``, shared by every project (like pybaseball's global cache).
    """
    if env_home := os.getenv("BASEBALLPY_HOME"):
        return Path(env_home).expanduser().resolve(), "the BASEBALLPY_HOME environment variable"
    if env_cache := os.getenv("BASEBALLPY_CACHE_DIR"):
        return (
            Path(env_cache).expanduser().resolve().parent,
            "the legacy BASEBALLPY_CACHE_DIR environment variable",
        )
    if setting := _project_setting():
        return setting[0], f"[tool.baseballpy] home in {setting[1]}"
    return (Path.home() / DATA_DIRNAME).resolve(), "the global default"


def get_default_base_dir() -> Path:
    """The data folder (see :func:`resolve_home`): no project folder is used unless it says so."""
    return resolve_home()[0]


LAYOUT_VERSION = 2

_LEGACY_ENV = {
    "enabled": "BASEBALLPY_CACHE_ENABLED",
    "ttl_seconds": "BASEBALLPY_CACHE_TTL_SECONDS",
}


#: most parse workers by default: 32 measured best, 48 no better (ADR 61)
PARSE_WORKERS_CEILING = 32


def default_parse_workers() -> int:
    """Parse worker processes when none are configured: the CPU count, capped."""
    return min(os.cpu_count() or 1, PARSE_WORKERS_CEILING)


class LakeConfig(EnvSettings):
    """Layout and freshness settings for the local data lake, loadable via BASEBALLPY_* env.

    Layout v2 (``$BASEBALLPY_HOME``): ``raw/``, ``processed/``, ``quarantine/``,
    ``cache/http/``, ``databases/baseball.duckdb``, ``logs/`` and a ``VERSION`` file.
    Path helpers never create directories; writers create them when they write.
    """

    model_config = SettingsConfigDict(
        env_prefix="BASEBALLPY_",
        extra="ignore",
        env_file_encoding="utf-8",
        populate_by_name=True,
    )

    home: Path = Field(
        default_factory=get_default_base_dir,
        description="Lake root (BASEBALLPY_HOME; else [tool.baseballpy] home of the project; else ~/.baseballpy)",
    )
    enabled: bool = Field(default=True, description="Whether persisting to the lake is enabled")
    ttl_seconds: int = Field(
        default=86400 * 30, description="Fallback time-to-live for mutable data in seconds"
    )
    ttl_overrides: dict[str, int | None] = Field(
        default_factory=dict,
        description="Per-dataset TTL seconds (None = immutable); keys match freshness.DEFAULT_TTLS",
    )
    today: date | None = Field(
        default=None, description="Override for 'today' (deterministic tests); None = real date"
    )
    parse_workers: int = Field(
        default_factory=default_parse_workers,
        ge=0,
        description=(
            "Worker processes for CPU-bound parsing (default: the CPU count, at most "
            f"{PARSE_WORKERS_CEILING}; 0 or 1 = parse in the calling process; ADR 61)"
        ),
    )
    raw_compress_sources: tuple[str, ...] = Field(
        default=("mlb_api", "statcast", "bref", "fangraphs"),
        description=(
            "Sources whose raw text files (json, csv) are stored gzipped (checksum of the "
            "original bytes); sources whose parsers open raw files by path are left plain"
        ),
    )
    raw_root_override: Path | None = Field(default=None, description="Override for raw/")
    processed_root_override: Path | None = Field(
        default=None, description="Override for processed/"
    )
    quarantine_root_override: Path | None = Field(
        default=None, description="Override for quarantine/"
    )
    http_cache_root_override: Path | None = Field(
        default=None, description="Override for cache/http/"
    )
    database_path_override: Path | None = Field(
        default=None, description="Override for databases/baseball.duckdb"
    )
    exports_root_override: Path | None = Field(default=None, description="Override for exports/")

    def __init__(self, **values: Any) -> None:
        """Build the config; ``base_dir=`` is accepted as a deprecated alias of ``home=``."""
        if "base_dir" in values:
            values.setdefault("home", values.pop("base_dir"))
        super().__init__(**values)

    @model_validator(mode="before")
    @classmethod
    def _legacy_inputs(cls, data: Any) -> Any:
        """Accept the pre-v2 BASEBALLPY_CACHE_* env vars (deprecated)."""
        if not isinstance(data, dict):
            return data
        values = dict(data)
        for field, env_name in _LEGACY_ENV.items():
            if field not in values and (raw := os.getenv(env_name)) is not None:
                warnings.warn(
                    f"{env_name} is deprecated; use BASEBALLPY_{field.upper()}",
                    DeprecationWarning,
                    stacklevel=2,
                )
                values[field] = raw
        return values

    @property
    def base_dir(self) -> Path:
        """Alias of ``home`` (kept for pre-v2 callers)."""
        return self.home

    @property
    def raw_root(self) -> Path:
        """Root of immutable upstream bytes."""
        return self.raw_root_override or (self.home / "raw")

    @property
    def processed_root(self) -> Path:
        """Root of typed Parquet datasets (the only tier DuckDB views read)."""
        return self.processed_root_override or (self.home / "processed")

    @property
    def quarantine_root(self) -> Path:
        """Root of dead-letter JSONL files."""
        return self.quarantine_root_override or (self.home / "quarantine")

    @property
    def http_cache_root(self) -> Path:
        """ETag/TTL bookkeeping only; always safe to delete."""
        return self.http_cache_root_override or (self.home / "cache" / "http")

    @property
    def locks_root(self) -> Path:
        """One lock file per remote host: only one baseballpy process downloads from a host at a time."""
        return self.home / "locks"

    @property
    def state_root(self) -> Path:
        """Small state files of long-running commands (the download queue); never created here."""
        return self.home / "state"

    @property
    def exports_root(self) -> Path:
        """Root of exported files (Parquet, CSV, DuckDB) written by ``baseballpy export``."""
        return self.exports_root_override or (self.home / "exports")

    @property
    def database_path(self) -> Path:
        """Location of the DuckDB catalog (views only)."""
        return self.database_path_override or (self.home / "databases" / "baseball.duckdb")

    @property
    def version_file(self) -> Path:
        """Path of the layout ``VERSION`` file."""
        return self.home / "VERSION"

    def _dir(self, root: Path, source: str, dataset: str, season: int | None, create: bool) -> Path:
        path = root / source / dataset
        if season is not None:
            path = path / f"season={season}"
        if create:
            path.mkdir(parents=True, exist_ok=True)
        return path

    def raw_dir(
        self, source: str, dataset: str, season: int | None = None, *, create: bool = False
    ) -> Path:
        """``raw/<source>/<dataset>/[season=YYYY/]`` (created only when ``create``)."""
        return self._dir(self.raw_root, source, dataset, season, create)

    def live_journal_path(self, source: str, game_pk: int) -> Path:
        """``raw/<source>/_live/<game_pk>.journal.zst``: the append-only journal of one live game (ADR 138).

        The underscore folder is hidden from readers and the converter; never created here.
        """
        return self.raw_root / source / LIVE_DIRNAME / f"{game_pk}.journal.zst"

    def market_journal_path(self, source: str, utc_date: str, connection_id: str) -> Path:
        """``raw/<source>/_market_ws/<UTC date>/<connection_id>.journal.zst``: one websocket connection (ADR 145).

        The underscore folder is hidden from readers and the converter; never created here.
        """
        return (
            self.raw_root / source / MARKET_WS_DIRNAME / utc_date / f"{connection_id}.journal.zst"
        )

    def processed_dir(
        self, source: str, dataset: str, season: int | None = None, *, create: bool = False
    ) -> Path:
        """``processed/<source>/<dataset>/[season=YYYY/]`` (created only when ``create``)."""
        return self._dir(self.processed_root, source, dataset, season, create)

    def export_dir(
        self, source: str, dataset: str, season: int | None = None, *, create: bool = False
    ) -> Path:
        """``exports/<source>/<dataset>/[season=YYYY/]`` (created only when ``create``)."""
        return self._dir(self.exports_root, source, dataset, season, create)

    def dataset_manifest(
        self,
        source: str,
        dataset: str,
        tier: Literal["raw", "processed"] = "processed",
        season: int | None = None,
    ) -> "ManifestTracker":
        """Manifest tracker at ``<tier>/<source>/<dataset>/[season=YYYY/]_manifest.json``.

        Raw files are tracked per season directory (one manifest rewrite per file would otherwise
        grow quadratically with the number of seasons); processed chunks per dataset.
        """
        from baseballpy.core.atomic import ManifestTracker

        root = self.raw_dir if tier == "raw" else self.processed_dir
        folder = root(source, dataset, season)
        legacy = folder / LEGACY_MANIFEST_NAME
        if legacy.exists() and not (folder / MANIFEST_NAME).exists():
            legacy.replace(folder / MANIFEST_NAME)  # one-time rename of a pre-ADR-63 manifest
        return ManifestTracker.for_path(folder / MANIFEST_NAME)

    def manifest_for_path(self, path: Path) -> "ManifestTracker":
        """The shared tracker of an existing manifest file."""
        from baseballpy.core.atomic import ManifestTracker

        return ManifestTracker.for_path(path)

    def inbox_dir(self, source: str) -> Path:
        """``inbox/<source>/``: files the user supplies for a source that has no download."""
        return self.home / "inbox" / source

    def today_or_now(self) -> date:
        """The configured ``today`` or the real current date."""
        return self.today or date.today()

    def ttl_for(self, dataset: str) -> int | None:
        """TTL seconds for a dataset family (None = immutable); falls back to ``ttl_seconds``."""
        if dataset in self.ttl_overrides:
            return self.ttl_overrides[dataset]
        if dataset in DEFAULT_TTLS:
            return DEFAULT_TTLS[dataset]
        return self.ttl_seconds

    def is_fresh(
        self,
        entry: dict[str, Any] | None,
        dataset: str,
        *,
        season: int | None = None,
        refresh: bool = False,
    ) -> bool:
        """Apply the freshness policy for ``dataset`` to a manifest ``entry``."""
        return is_fresh(
            entry,
            ttl_seconds=self.ttl_for(dataset),
            season=season,
            today=self.today,
            refresh=refresh,
        )


class CacheConfig(LakeConfig):
    """Deprecated alias of :class:`LakeConfig`; construct ``LakeConfig`` instead."""

    def __init__(self, **values: Any) -> None:
        """Warn about the deprecated name, then behave exactly like ``LakeConfig``."""
        warnings.warn(
            "CacheConfig is deprecated; use LakeConfig (layout v2)",
            DeprecationWarning,
            stacklevel=2,
        )
        super().__init__(**values)


class AuditConfig(EnvSettings):
    """Audit logging and telemetry configuration, loadable via BASEBALLPY_AUDIT_* env."""

    model_config = SettingsConfigDict(
        env_prefix="BASEBALLPY_AUDIT_",
        extra="ignore",
        env_file_encoding="utf-8",
    )

    base_dir: Path = Field(
        default_factory=get_default_base_dir,
        description="Root base directory for logs",
    )
    enabled: bool = Field(default=True, description="Whether audit logging is enabled")
    log_dir_override: Path | None = Field(
        default=None, description="Explicit directory override for audit logs"
    )
    max_bytes: int = Field(
        default=100 * 1024 * 1024,
        description="Maximum uncompressed size of audit.jsonl before rotation (default 100 MB)",
    )
    auto_rotate: bool = Field(
        default=True,
        description="Whether to automatically rotate and compress audit.jsonl when exceeding max_bytes",
    )

    @property
    def log_dir(self) -> Path:
        """Directory for logs."""
        return self.log_dir_override or (self.base_dir / "logs")

    @property
    def audit_file(self) -> Path:
        """Path to audit.jsonl telemetry file."""
        return self.log_dir / "audit.jsonl"


#: hosts the extractors name when they ask the client for their in-flight limit
SAVANT_HOST = "baseballsavant.mlb.com"
STATSAPI_HOST = "statsapi.mlb.com"
KALSHI_HOST = "api.elections.kalshi.com"
BREF_HOST = "www.baseball-reference.com"
FANGRAPHS_HOST = "www.fangraphs.com"
POLYMARKET_GAMMA_HOST = "gamma-api.polymarket.com"
POLYMARKET_CLOB_HOST = "clob.polymarket.com"
POLYMARKET_DATA_HOST = "data-api.polymarket.com"


class ClockConfig(EnvSettings):
    """Arrival-clock start-up check settings (``BASEBALLPY_CLOCK_*``; ADR 147)."""

    model_config = SettingsConfigDict(
        extra="ignore", env_prefix="BASEBALLPY_CLOCK_", env_file_encoding="utf-8"
    )

    #: SNTP servers; the median offset of the ones that answer is used
    servers: tuple[str, ...] = Field(
        default=("time.cloudflare.com", "time.google.com", "pool.ntp.org"), min_length=1
    )
    #: offset above this (ms) is a warning
    warn_ms: float = Field(default=100.0, ge=0.0, allow_inf_nan=False)
    #: offset above this (ms) refuses to start a recording
    refuse_ms: float = Field(default=250.0, ge=0.0, allow_inf_nan=False)
    #: seconds to wait for one server
    timeout_s: float = Field(default=2.0, gt=0.0, allow_inf_nan=False)
    #: seconds between re-checks during a run
    recheck_interval_s: float = Field(default=3600.0, gt=0.0, allow_inf_nan=False)
    #: a change of the offset above this (ms) between two checks is logged
    drift_warn_ms: float = Field(default=50.0, ge=0.0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _warn_below_refuse(self) -> "ClockConfig":
        if self.warn_ms > self.refuse_ms:
            raise ValueError("warn_ms must not be above refuse_ms")
        return self


class KalshiAuthConfig(EnvSettings):
    """Kalshi request-signing credentials, from the user's own environment (never logged or stored).

    ``BASEBALLPY_KALSHI_KEY_ID`` (alias ``KALSHI_TOKEN``) is the API key id and
    ``BASEBALLPY_KALSHI_PRIVATE_KEY_PATH`` (alias ``KALSHI_PRIVATE_KEY_PATH``) the RSA private key
    file. A dotenv file is read only when ``BASEBALLPY_ENV_FILE`` names it. Without both, requests
    are unsigned (public market data needs no key; signing only raises the read budget).
    """

    model_config = SettingsConfigDict(extra="ignore", env_file_encoding="utf-8")

    key_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("BASEBALLPY_KALSHI_KEY_ID", "KALSHI_TOKEN"),
        repr=False,
    )
    private_key_path: Path | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "BASEBALLPY_KALSHI_PRIVATE_KEY_PATH", "KALSHI_PRIVATE_KEY_PATH"
        ),
    )

    @property
    def configured(self) -> bool:
        """True when a key id is set and the private key file exists."""
        return (
            bool(self.key_id)
            and self.private_key_path is not None
            and self.private_key_path.is_file()
        )


class RateLimitConfig(EnvSettings):
    """Rate limit, concurrency, and retry configuration for network extractors, loadable via BASEBALLPY_RATE_* env."""

    model_config = SettingsConfigDict(
        env_prefix="BASEBALLPY_RATE_",
        extra="ignore",
        env_file_encoding="utf-8",
    )

    default_requests_per_second: float = Field(
        default=5.0, description="Default max outbound HTTP requests per second"
    )
    savant_rps: float = Field(
        default=2.5, description="Token bucket rate limit for baseballsavant.mlb.com"
    )
    statsapi_rps: float = Field(
        default=10.0,
        description="Token bucket rate limit for statsapi.mlb.com (AGENTS.md allows 8-10; ADR 59)",
    )
    github_rps: float = Field(
        default=15.0, description="Token bucket rate limit for raw.githubusercontent.com"
    )
    kalshi_rps: float | None = Field(
        default=None,
        description=(
            "Token bucket rate limit for api.elections.kalshi.com. Unset: 20/s when signed requests "
            "are configured (the documented Basic tier, 200 tokens/s at 10 per request), else 4/s "
            "(unsigned pages of 200 to 1,000 records were throttled with HTTP 429 at about 10/s)"
        ),
    )
    kalshi_concurrency: int | None = Field(
        default=None,
        description="In-flight limit for api.elections.kalshi.com. Unset: 16 when signed, else 4",
    )
    bref_rps: float = Field(
        default=0.1,
        description=(
            "Rate limit for www.baseball-reference.com: 6 requests a minute. Sports Reference "
            "blocks a session for up to a day above 20 a minute (bot-traffic page); the WAR files "
            "are a handful of requests, so the cap is far below that"
        ),
    )
    fangraphs_rps: float = Field(
        default=0.5,
        description=(
            "Rate limit for www.fangraphs.com: one request every two seconds, one in flight. "
            "FanGraphs says it supports no scraping and that most of its traffic is bots, so the "
            "downloader is slow, identifies itself and stops at the first refusal"
        ),
    )
    polymarket_gamma_rps: float = Field(
        default=24.0,
        description="Rate limit for gamma-api.polymarket.com (documented 500 per 10 s on /events, 300 on /markets; 80% of the lower)",
    )
    polymarket_clob_rps: float = Field(
        default=80.0,
        description="Rate limit for clob.polymarket.com (documented 1,000 per 10 s on /prices-history; 80%)",
    )
    polymarket_data_rps: float = Field(
        default=16.0,
        description="Rate limit for data-api.polymarket.com (documented 200 per 10 s on /trades; 80%)",
    )
    host_rates: dict[str, float] = Field(
        default_factory=dict,
        description="Host-specific token bucket rate limits in requests per second",
    )
    max_concurrency: int = Field(
        default=4,
        description="Maximum simultaneous outbound requests per host (each host has its own limit)",
    )
    savant_concurrency: int = Field(
        default=8,
        description=(
            "In-flight limit for baseballsavant.mlb.com: its pitch CSVs take seconds each, so 4 "
            "in flight cannot reach the 2.5 requests/second rate (ADR 57)"
        ),
    )
    host_concurrency: dict[str, int] = Field(
        default_factory=dict,
        description="Host-specific in-flight limits that override the defaults above",
    )
    verify_max_requests: int = Field(
        default=5,
        description=(
            "An MLB call of at most this many requests has each small answer fetched twice and "
            "compared (partial provider answers, ADR 60); 0 disables the check"
        ),
    )
    verify_max_bytes: int = Field(
        default=1_000_000, description="Only answers up to this many bytes are verified"
    )
    allow_parallel_processes: bool = Field(
        default=False,
        description=(
            "Speed caps are per process, so by default a second process is refused on a host "
            "another one is already using (set true only if the host allows the sum of both)"
        ),
    )
    max_retries: int = Field(default=5, description="Maximum retry attempts on 429/5xx errors")
    host_max_attempts: dict[str, int] = Field(
        default_factory=lambda: {BREF_HOST: 1, FANGRAPHS_HOST: 1},
        description=(
            "Attempts per request for a host that must not be asked again after a refusal "
            "(Baseball-Reference jails a session for up to a day, FanGraphs challenges bots: "
            "1 means no retry)"
        ),
    )
    backoff_factor: float = Field(default=1.5, description="Exponential backoff factor")
    timeout_seconds: float = Field(default=30.0, description="HTTP request timeout in seconds")

    @model_validator(mode="after")
    def populate_host_rates(self) -> "RateLimitConfig":
        """Merge host-specific defaults if not explicitly provided."""
        signed = KalshiAuthConfig().configured
        defaults = {
            SAVANT_HOST: self.savant_rps,
            STATSAPI_HOST: self.statsapi_rps,
            KALSHI_HOST: self.kalshi_rps
            if self.kalshi_rps is not None
            else (20.0 if signed else 4.0),
            "raw.githubusercontent.com": self.github_rps,
            BREF_HOST: self.bref_rps,
            FANGRAPHS_HOST: self.fangraphs_rps,
            POLYMARKET_GAMMA_HOST: self.polymarket_gamma_rps,
            POLYMARKET_CLOB_HOST: self.polymarket_clob_rps,
            POLYMARKET_DATA_HOST: self.polymarket_data_rps,
        }
        for host, rate in defaults.items():
            if host not in self.host_rates:
                self.host_rates[host] = rate
        self.host_concurrency.setdefault(SAVANT_HOST, self.savant_concurrency)
        for host, limit in (
            (BREF_HOST, 1),
            (FANGRAPHS_HOST, 1),
            (POLYMARKET_GAMMA_HOST, 8),
            (POLYMARKET_CLOB_HOST, 16),
            (POLYMARKET_DATA_HOST, 8),
        ):
            self.host_concurrency.setdefault(host, limit)
        self.host_concurrency.setdefault(
            KALSHI_HOST,
            self.kalshi_concurrency
            if self.kalshi_concurrency is not None
            else (16 if signed else 4),
        )
        return self


class StreamingConfig(EnvSettings):
    """Configuration for real-time live game event streaming, loadable via BASEBALLPY_STREAM_* env."""

    model_config = SettingsConfigDict(
        env_prefix="BASEBALLPY_STREAM_",
        extra="ignore",
        env_file_encoding="utf-8",
    )

    poll_interval_seconds: float = Field(
        default=5.0, description="Interval in seconds between polling live game feeds"
    )
    max_inactivity_minutes: int = Field(
        default=60, description="Timeout in minutes after which inactive games cease polling"
    )
    enable_conditional_etag: bool = Field(
        default=True, description="Whether to send If-None-Match ETag headers to minimize bandwidth"
    )
    schedule_interval_seconds: float = Field(
        default=60.0, description="`baseballpy live`: seconds between looks at today's schedule"
    )
    commit_seconds: float = Field(
        default=10.0,
        description="`baseballpy live`: seconds between writes of live rows to the lake",
    )
    max_live_games: int = Field(
        default=20, description="`baseballpy live`: most games followed at the same time"
    )
    lead_minutes: int = Field(
        default=30,
        description="`baseballpy live`: start following a game this long before its first pitch",
    )
    queue_size: int = Field(
        default=50,
        description="`baseballpy live`: events waiting for the writer; when full, polling slows down",
    )
    restart_limit: int = Field(
        default=3,
        description="`baseballpy live`: restarts of one game's stream before it is given up",
    )
    restart_backoff_seconds: float = Field(
        default=5.0, description="`baseballpy live`: wait before a game's stream is restarted"
    )
    journal: bool = Field(
        default=False,
        description=(
            "Keep every poll answer of a live game in an append-only journal under "
            "raw/<source>/_live (ADR 138); `baseballpy live` turns it on"
        ),
    )


class QuarantineConfig(EnvSettings):
    """Configuration for dead-letter quarantine of corrupted records, loadable via BASEBALLPY_QUARANTINE_* env."""

    model_config = SettingsConfigDict(
        env_prefix="BASEBALLPY_QUARANTINE_",
        extra="ignore",
        env_file_encoding="utf-8",
    )

    base_dir: Path = Field(
        default_factory=get_default_base_dir,
        description="Root base directory for quarantine",
    )
    enabled: bool = Field(default=True, description="Whether to capture unparseable records")
    quarantine_dir_override: Path | None = Field(
        default=None, description="Explicit directory override for quarantine"
    )

    @property
    def quarantine_dir(self) -> Path:
        """Directory for persisting unparseable or malformed payloads."""
        return self.quarantine_dir_override or (self.base_dir / "quarantine")


class PipelineConfig(EnvSettings):
    """Top-level pipeline configuration combining all subsystem settings."""

    model_config = SettingsConfigDict(
        env_prefix="BASEBALLPY_",
        extra="ignore",
        env_file_encoding="utf-8",
    )

    lake: LakeConfig = Field(default_factory=LakeConfig)
    audit: AuditConfig = Field(default_factory=AuditConfig)
    rate_limit: RateLimitConfig = Field(default_factory=RateLimitConfig)
    streaming: StreamingConfig = Field(default_factory=StreamingConfig)
    quarantine: QuarantineConfig = Field(default_factory=QuarantineConfig)


@lru_cache(maxsize=1)
def get_config() -> PipelineConfig:
    """Return the lazily-built singleton PipelineConfig (call ``reset_config`` after env changes)."""
    return PipelineConfig()


def reset_config() -> None:
    """Drop the cached PipelineConfig so the next ``get_config()`` re-reads the environment."""
    get_config.cache_clear()
