"""Shared fixtures for e2e tests requiring a real TimescaleDB instance."""

import os

# Blue is an authenticated twin (require_auth=True), so building its app
# enters a lifespan that runs OIDC startup. e2e runs in a clean env with no
# OIDC secrets and no reachable issuer; dev-auth mode makes startup_oidc
# short-circuit before any secret check or network call. setdefault so a
# real OIDC env still wins. Must be set before the blue app is imported.
os.environ.setdefault("WP6_OIDC_DEV_AUTH", "true")

# Object storage is mandatory, and importing a twin's deps builds its export
# store. Point at the local container so an imported twin is usable; individual
# fixtures still build their own settings explicitly rather than reading these.
os.environ.setdefault("WP6_S3_BUCKET", "wp6-e2e")
os.environ.setdefault("WP6_S3_ENDPOINT_URL", "http://localhost:9100")
os.environ.setdefault("WP6_S3_ACCESS_KEY_ID", "wp6")
os.environ.setdefault("WP6_S3_SECRET_ACCESS_KEY", "wp6devsecret")

import asyncio  # noqa: E402

import psycopg  # noqa: E402
import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from botocore.exceptions import ClientError  # noqa: E402
from psycopg_pool import AsyncConnectionPool  # noqa: E402

from wp6_data.blue.tsdb import ensure_schema_blue  # noqa: E402
from wp6_data.config import ObjectStoreSettings  # noqa: E402
from wp6_data.shared import sensor_summary  # noqa: E402
from wp6_data.shared.blob import S3BlobStore  # noqa: E402
from wp6_data.shared.metadata import MetadataRegistry  # noqa: E402

# e2e gets its own two databases, not the ones `.env` points the dashboards at.
#
# The red suite bootstraps and DROPS its schema per test, so sharing meant a
# local e2e run deleted the dev data you were working with and left you
# re-ingesting uploads-red/ afterwards — which made the suite something you
# avoided running before a push, the one moment it is worth most. The s3mock
# container already separates wp6-e2e from wp6-dev for exactly this reason
# (docker-compose.tsdb.yml); the databases simply never got the same treatment.
TSDB_DSN = "postgresql://wp6:wp6dev@localhost:5433/wp6_blue_e2e"
RED_TSDB_DSN = "postgresql://wp6_red:wp6dev@localhost:5433/wp6_red_e2e"

# Superuser connection, used only to create the two above when absent.
MAINTENANCE_DSN = "postgresql://wp6:wp6dev@localhost:5433/postgres"
E2E_DATABASES = (("wp6_blue_e2e", "wp6"), ("wp6_red_e2e", "wp6_red"))

E2E_PREFIX = "e2e-"
_TSDB_HINT = "Start it with: docker compose -f docker-compose.tsdb.yml up -d"


async def remove_cagg_refresh_policy(conn) -> None:
    """Delete the cagg refresh policy so no background job races the tests.

    `ensure_aggregates` installs a continuous-aggregate refresh policy: a
    TimescaleDB background job the scheduler picks up the moment it is created
    (`next_start` is NULL until its first run). On a *fresh* database — which
    CI always has, and a developer rarely does — that puts a refresh in flight
    exactly while the first tests run. It then either holds the cagg lock that
    a foreground `refresh_continuous_aggregate` needs (`LockNotAvailable:
    concurrent refresh`) or touches the catalog row a teardown DROP is removing
    (`InternalError: tuple concurrently updated`). Local runs usually win the
    race because the policy already exists from an earlier run, so its next
    start is up to 15 minutes away.

    `ensure_aggregates` now defers the policy's first run (issue 058), so a
    freshly created policy no longer fires at once — but one created by an
    earlier run, or a worker the scheduler already launched, still can.

    e2e refreshes the cagg explicitly wherever it needs fresh data, so the
    policy earns nothing here. Removing it only deletes the job: it does *not*
    stop or wait for a worker already running (measured on TimescaleDB 2.26 —
    the worker stays `active` in pg_stat_activity). So this commits the removal,
    so the scheduler cannot relaunch it, then waits for any in-flight refresh
    worker in this database to finish. Callers are then genuinely unraced, not
    merely usually-unraced. It also deletes refresh jobs orphaned by an earlier
    failed teardown (`hypertable_name IS NULL`): they keep firing every
    interval and make a long-lived database progressively flakier.

    **Commits** `conn`'s open transaction.

    Guarded inside PL/pgSQL, not with a plain `WHERE EXISTS`: the function
    takes a REGCLASS, and Postgres resolves 'sensors_daily_summary'::regclass
    at *plan* time — so a top-level SELECT fails to plan at all when the view
    is absent (the normal case on a pre-test drop against a fresh database),
    however the WHERE clause is written. Inside a DO block the inner statement
    is only planned once the IF is reached.
    """
    await conn.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM timescaledb_information.continuous_aggregates
                WHERE view_name = 'sensors_daily_summary'
            ) THEN
                PERFORM remove_continuous_aggregate_policy(
                    'sensors_daily_summary', if_exists => true);
            END IF;
            PERFORM delete_job(job_id) FROM timescaledb_information.jobs
            WHERE proc_name = 'policy_refresh_continuous_aggregate'
              AND hypertable_name IS NULL;
        END $$;
        """
    )
    await conn.commit()
    await _wait_for_cagg_refresh_workers(conn)


# A refresh over e2e's handful of rows takes milliseconds; this only bounds a hang.
_REFRESH_DRAIN_TIMEOUT_S = 30.0
_REFRESH_DRAIN_POLL_S = 0.05


async def _wait_for_cagg_refresh_workers(conn) -> None:
    """Block until no cagg refresh-policy worker runs in `conn`'s database."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _REFRESH_DRAIN_TIMEOUT_S
    while True:
        cur = await conn.execute(
            "SELECT count(*) FROM pg_stat_activity "
            "WHERE datname = current_database() "
            "AND backend_type LIKE 'Refresh Continuous Aggregate Policy%'"
        )
        row = await cur.fetchone()
        await conn.commit()  # a fresh snapshot of pg_stat_activity each poll
        if not row or row[0] == 0:
            return
        if loop.time() > deadline:
            raise RuntimeError(
                f"cagg refresh worker still running after {_REFRESH_DRAIN_TIMEOUT_S}s"
            )
        await asyncio.sleep(_REFRESH_DRAIN_POLL_S)


@pytest_asyncio.fixture(scope="session", loop_scope="session", autouse=True)
async def _ensure_e2e_databases():
    """Create the e2e databases when the container predates them.

    ``scripts/init-tsdb.sh`` provisions them, but the Postgres entrypoint runs
    it only on first volume initialisation and a developer's volume is rarely
    fresh. Creating them here means an existing container gains them without
    ``down -v`` — which would destroy the very dev data this separation exists
    to protect.
    """
    try:
        conn = await psycopg.AsyncConnection.connect(MAINTENANCE_DSN, autocommit=True)
    except Exception as exc:
        raise RuntimeError(
            f"TimescaleDB is not reachable at {MAINTENANCE_DSN}. {_TSDB_HINT}"
        ) from exc
    try:
        for name, owner in E2E_DATABASES:
            found = await conn.execute(
                "SELECT 1 FROM pg_database WHERE datname = %s", (name,)
            )
            if await found.fetchone():
                continue
            # Interpolated, not parameterised: these are identifiers, and CREATE
            # DATABASE cannot run inside a transaction. Both names are literals
            # in E2E_DATABASES above.
            await conn.execute(f'CREATE DATABASE "{name}" OWNER "{owner}"')
            created = await psycopg.AsyncConnection.connect(
                MAINTENANCE_DSN.replace("/postgres", f"/{name}"), autocommit=True
            )
            try:
                await created.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
            finally:
                await created.close()
    finally:
        await conn.close()


@pytest_asyncio.fixture(scope="session", loop_scope="session", autouse=True)
async def _bootstrap_blue_schema(_ensure_e2e_databases):
    """Create blue tables once per session so cleanup_e2e_data has something to delete from."""
    pool = AsyncConnectionPool(TSDB_DSN, min_size=1, max_size=1, open=False)
    await pool.open()
    try:
        await ensure_schema_blue(pool)
        yield
    finally:
        await pool.close()


@pytest_asyncio.fixture()
async def tsdb_conn():
    """Async psycopg connection for e2e tests. Fails hard if TimescaleDB is unreachable."""
    try:
        conn = await psycopg.AsyncConnection.connect(TSDB_DSN)
    except Exception as exc:
        raise RuntimeError(
            f"TimescaleDB is not reachable at {TSDB_DSN}. {_TSDB_HINT}"
        ) from exc
    yield conn
    await conn.close()


@pytest_asyncio.fixture()
async def red_tsdb_conn():
    """Async psycopg connection to the red wp6_red database."""
    try:
        conn = await psycopg.AsyncConnection.connect(RED_TSDB_DSN)
    except Exception as exc:
        raise RuntimeError(
            f"Red TimescaleDB is not reachable at {RED_TSDB_DSN}. {_TSDB_HINT}"
        ) from exc
    yield conn
    await conn.close()


async def _delete_e2e_data(conn) -> None:
    """Delete all rows whose identifying properties start with the e2e prefix."""
    async with conn.cursor() as cur:
        await cur.execute(
            "DELETE FROM readings WHERE device_name LIKE %(prefix)s",
            {"prefix": f"{E2E_PREFIX}%"},
        )
        await cur.execute(
            "DELETE FROM sync_metadata WHERE endpoint LIKE %(prefix)s",
            {"prefix": f"{E2E_PREFIX}%"},
        )
    await conn.commit()


#: e2e devices under this prefix stay undeclared, to test that they are hidden.
E2E_UNDECLARED_PREFIX = f"{E2E_PREFIX}undeclared-"


@pytest.fixture(autouse=True)
def declare_e2e_devices(monkeypatch):
    """Count the suite's synthetic devices as declared in every twin's metadata.

    Blue shows only declared devices (``shared/declared.py``); the e2e devices
    exist only for the run, so they cannot live in the real metadata. Devices
    under ``E2E_UNDECLARED_PREFIX`` are left undeclared.
    """
    is_declared = MetadataRegistry.is_declared

    def declared(self, device_key: str) -> bool:
        if device_key.startswith(E2E_UNDECLARED_PREFIX):
            return False
        return device_key.startswith(E2E_PREFIX) or is_declared(self, device_key)

    monkeypatch.setattr(MetadataRegistry, "is_declared", declared)


@pytest.fixture(autouse=True)
def fresh_sensor_summary():
    """Start every test with an empty sensor-list cache.

    The cache lives for minutes and is process-wide, while every test seeds its
    own rows: a list cached by an earlier test would hide this test's devices.
    """
    sensor_summary.invalidate()
    yield
    sensor_summary.invalidate()


@pytest_asyncio.fixture(autouse=True)
async def cleanup_e2e_data(tsdb_conn):
    """Delete all e2e-prefixed data before and after each test."""
    await _delete_e2e_data(tsdb_conn)
    yield
    await _delete_e2e_data(tsdb_conn)


@pytest_asyncio.fixture(autouse=True)
async def disarm_cagg_refresh_policy(tsdb_conn):
    """Keep blue's cagg refresh policy disarmed for the whole run.

    Removing it once at bootstrap is not enough: every test that enters the
    blue app's lifespan runs `init_db` -> `ensure_schema_blue` ->
    `ensure_aggregates`, which re-adds the policy — freshly armed, so the
    scheduler fires it immediately. Disarming around each test means a re-arm
    lives only until that test ends, instead of leaving a background refresh
    running under everything that follows.

    Red's policy is handled by that suite's own schema teardown, which
    bootstraps and drops the red schema per test.
    """
    await remove_cagg_refresh_policy(tsdb_conn)
    await tsdb_conn.commit()
    yield
    await remove_cagg_refresh_policy(tsdb_conn)
    await tsdb_conn.commit()


# --- Object store ------------------------------------------------------------
# Exercises the real S3 code path -- botocore, path-style addressing, S3 error
# shapes, pagination -- which the LocalBlobStore unit tests cannot reach.
#
# The container is `adobe/s3mock`, a mock rather than a real store: MinIO's
# images stopped being anonymously pullable, so the "same implementation as
# production" property is gone (see docker-compose.tsdb.yml). That makes this a
# test of OUR CLIENT. The real store is covered by the probe harness in the
# wp6-data issue 061, run against the actual bucket.

S3_ENDPOINT = "http://localhost:9100"
S3_ACCESS_KEY = "wp6"       # s3mock accepts any credentials
S3_SECRET_KEY = "wp6devsecret"
S3_BUCKET = "wp6-e2e"
_S3_HINT = (
    "Start it with: docker compose -f docker-compose.tsdb.yml up -d s3mock"
)


def object_store_settings(bucket: str = S3_BUCKET) -> ObjectStoreSettings:
    """Settings pointed at the local MinIO.

    Built explicitly rather than read from the environment so an e2e run never
    picks up a developer's real bucket credentials from .env and writes test
    objects into production storage.
    """
    return ObjectStoreSettings(
        bucket=bucket,
        endpoint_url=S3_ENDPOINT,
        access_key_id=S3_ACCESS_KEY,
        secret_access_key=S3_SECRET_KEY,
    )


@pytest_asyncio.fixture()
async def s3_store():
    """An :class:`S3BlobStore` on a freshly-emptied local bucket.

    Fails hard rather than skipping, matching the TimescaleDB fixtures: CI
    gates the image build on e2e, so a silently-skipped object-store test
    would let a broken S3 path ship.
    """
    settings = object_store_settings()
    try:
        store = S3BlobStore(settings)
        await asyncio.to_thread(_ensure_bucket, store)
    except Exception as exc:
        raise RuntimeError(
            f"Object store is not reachable at {S3_ENDPOINT}. {_S3_HINT}"
        ) from exc

    await _empty(store)
    yield store
    await _empty(store)


def _ensure_bucket(store) -> None:
    client = store._client  # noqa: SLF001 - test setup reaches past the interface
    try:
        client.head_bucket(Bucket=store.bucket)
    except ClientError:
        client.create_bucket(Bucket=store.bucket)


async def _empty(store) -> None:
    keys = await store.list("")
    if keys:
        await store.delete(*keys)
