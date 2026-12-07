"""E2E: blue hides devices its metadata does not declare, and /status names them.

Issue 031: the relay carries devices blue never declared (test rigs, a forecast
feed, a raw IMEI). They must not reach /api/series or /explore, and must still
be listed on /status so a new undeclared device is noticed rather than lost.
"""

import os

import httpx
import pytest
from httpx import ASGITransport

from wp6_data.db import close_pool, init_pool
from wp6_data.db.queries import refresh_sensor_summary

from .conftest import E2E_UNDECLARED_PREFIX, TSDB_DSN

pytestmark = pytest.mark.e2e

HIDDEN = f"{E2E_UNDECLARED_PREFIX}rig"
SHOWN = "e2e-declared-probe"
SENSOR = "e2e-temperature"
DAY = "2026-03-10"


@pytest.fixture()
async def _seeded(tsdb_conn):
    async with tsdb_conn.cursor() as cur:
        await cur.executemany(
            "INSERT INTO readings (time, device_name, sensor_tag, value) "
            "VALUES (%s, %s, %s, %s)",
            [(f"{DAY}T10:00:00Z", device, SENSOR, 1.0) for device in (HIDDEN, SHOWN)],
        )
    await tsdb_conn.commit()
    pool = await init_pool(TSDB_DSN)
    try:
        await refresh_sensor_summary(pool)
    finally:
        await close_pool()


async def _get(path: str) -> httpx.Response:
    os.environ["WP6_TSDB_URL"] = TSDB_DSN
    from wp6_data.blue.dashboard import app

    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test", follow_redirects=True,
    ) as client:
        resp = await client.get(path)
    assert resp.status_code == 200, resp.text
    return resp


async def test_undeclared_device_returns_no_series(_seeded):
    window = f"sensor={SENSOR}&start={DAY}&end={DAY}"
    hidden = await _get(f"/api/series?device={HIDDEN}&{window}")
    shown = await _get(f"/api/series?device={SHOWN}&{window}")
    assert hidden.json()["data"] == []
    assert len(shown.json()["data"]) == 1


async def test_status_lists_the_undeclared_device_and_explore_hides_it(_seeded):
    status = (await _get("/status")).text
    explore = (await _get("/explore")).text
    assert HIDDEN in status
    assert HIDDEN not in explore
    assert SHOWN in explore
