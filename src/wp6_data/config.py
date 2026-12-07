"""Configuration via environment variables."""

from datetime import date

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from WP6_* environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="WP6_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # SPoHF API
    api_base_url: str = "https://backoffice.spohf.com"
    api_token: str = ""  # SPoHF API bearer token (required for datalake sync)

    # TimescaleDB
    tsdb_url: str = "postgresql://wp6:wp6dev@localhost:5433/wp6_blue"

    # Sync behavior
    sync_page_size: int = 1000
    sync_mode: str = "incremental"  # "full" or "incremental"
    sync_window_days: int = 1  # Days per window

    # Bounds for a full sync. `sync_end` defaults to tomorrow; setting both scopes
    # a full sync to an arbitrary window, e.g. to backfill a known historical gap
    # without re-pulling the whole archive. Ignored in incremental mode.
    sync_start: date = date(2024, 1, 1)
    sync_end: date | None = None

    # Data-freshness budget for continuously-synced endpoints, used by /status to
    # distinguish a healthy feed from an upstream stall (the sync succeeds but no
    # new data arrives). Applies only to endpoints in `endpoint_list`; manual /
    # event-driven sources have no freshness expectation.
    sync_stale_hours: float = 2.0    # data lag over this → "stale"
    sync_outage_hours: float = 6.0   # data lag over this → "likely outage"

    # Endpoints to sync (comma-separated)
    endpoints: str = "yookr-data"

    # Chart query limit (max data points per series in /api/series)
    chart_query_limit: int = 100000

    # Time of day (UTC, "HH:MM") to refit the soil-forecast models. Models now
    # persist across a deploy, so this schedule is what keeps them current
    # rather than a cold boot. Empty disables it, which is the right default
    # off-cluster.
    blue_retrain_at: str = ""

    # Blue farm weather location for GDD modeled-weather lookups
    # via OpenMeteo. Override per-deployment with WP6_BLUE_WEATHER_LAT/LON.
    blue_weather_lat: float = 51.40642
    blue_weather_lon: float = 6.11714

    # Display
    display_timezone: str = "Europe/Amsterdam"

    # External reference links shown in the footer (same for all twins).
    # Override per-deployment with WP6_DOCS_URL / WP6_SOURCE_URL; empty = hidden.
    docs_url: str = "https://spohf.github.io/SPoHF-WP6-Twins/"
    source_url: str = "https://github.com/SPOHF/SPoHF-WP6-Twins"

    # Build version baked into the image by CI (Dockerfile ARG). Open pages poll
    # /version and badge the favicon when it changes. Empty disables the check,
    # which is what an un-built local run gets.
    app_version: str = ""

    # Logging
    log_level: str = "INFO"
    log_format: str = "json"  # "json" or "console"

    @property
    def endpoint_list(self) -> list[str]:
        """Parse endpoints string into list."""
        return [e.strip() for e in self.endpoints.split(",") if e.strip()]


class OIDCSettings(BaseSettings):
    """OIDC settings shared by both dashboards, loaded from WP6_OIDC_* environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="WP6_OIDC_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    issuer: str = "https://auth.fontysvenlo.dev/realms/spohf"
    client_id: str = "wp6-data"
    client_secret: str = ""  # Required at startup - set via WP6_OIDC_CLIENT_SECRET
    session_secret: str = ""  # Required at startup - set via WP6_OIDC_SESSION_SECRET
    redirect_base: str = ""  # Public base URL of the app, e.g. https://wp6-red.example.com
    dev_auth: bool = False  # Skip OIDC entirely and inject a fake user (development only)


class ObjectStoreSettings(BaseSettings):
    """S3-compatible object store, shared by both twins.

    One bucket serves every twin and every kind of artifact; the separation is
    by key prefix, not by bucket (see issue 061). Buckets are not directories.

    Leaving `bucket` empty disables object storage entirely and callers fall
    back to their existing on-disk directory, which is what a dev machine
    wants -- nothing here changes local behaviour until it is configured.
    """

    model_config = SettingsConfigDict(
        env_prefix="WP6_S3_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Empty bucket == object storage off. No default endpoint or bucket: those
    # are deployment facts and belong in the chart / .env, not in code.
    bucket: str = ""
    endpoint_url: str = ""
    access_key_id: str = ""
    secret_access_key: str = ""

    # The store ignores regions, but botocore refuses to sign without one.
    region: str = "us-east-1"

    # The store is not a virtual-host S3, so requests must be path-style --
    # the same reason the platform's backup CronJobs set
    # `default.s3.addressing_style path`.
    addressing_style: str = "path"

    # botocore does NOT use certifi: it ships its own vendored cacert.pem,
    # which carries the older Hellenic 2015 roots but not the
    # "HARICA TLS RSA Root CA 2021" that anchors the store's chain. Every call
    # fails with "unable to get local issuer certificate" unless botocore is
    # pointed at a bundle that has it. Empty resolves to certifi at runtime,
    # which does; a path here overrides that (e.g. an OS bundle in-container).
    ca_bundle: str = ""

    @property
    def enabled(self) -> bool:
        return bool(self.bucket)


class RedSettings(BaseSettings):
    """WP6 Red dashboard settings loaded from WP6_RED_* environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="WP6_RED_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    db_host: str = "localhost"
    db_port: int = 3306
    db_name: str = "spohf2"
    db_user: str = "root"
    db_password: str = ""

    # TimescaleDB connection for manually-uploaded measurements (Sijia, etc.)
    tsdb_url: str

    # Time of day (UTC, "HH:MM") to refit the DLI and climate models. Models now
    # persist on the models PVC across a deploy, so a cold boot no longer
    # refits them and this schedule is what keeps them current. Empty disables
    # the schedule, which is the right default off-cluster: a dev machine left
    # running overnight should not start training at 3 a.m.
    retrain_at: str = ""

