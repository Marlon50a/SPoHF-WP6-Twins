"""Watering events: irrigation-log readings → one row per run, and its chart labels."""

from datetime import UTC, datetime

import pandas as pd
import pytest
import yaml

from wp6_data.blue.irrigation.config import CONFIG_PATH, IrrigationConfig
from wp6_data.blue.irrigation.events import (
    EVENT_COLUMNS,
    RUN_DETAIL_COLUMNS,
    describe_runs,
    load_events,
    watering_events,
)
from wp6_data.blue.irrigation_log import PROGRAM_MAP

DEVICE = next(iter(PROGRAM_MAP.values()))


def _config() -> IrrigationConfig:
    with CONFIG_PATH.open(encoding="utf-8") as f:
        return IrrigationConfig(**yaml.safe_load(f))


def _rows(runs: list[tuple[datetime, float, float, float]]) -> list[dict]:
    """Readings as the irrigation-log ingest stores them: one per measure per run,
    at the run's start (UTC). Each run is (start, mL, minutes, rinse minutes)."""
    params = _config().watering
    rows = []
    for at, ml, minutes, rinse in runs:
        for sensor, value in ((params.volume_sensor, ml), (params.duration_sensor, minutes),
                              (params.rinse_sensor, rinse)):
            rows.append({"device": DEVICE, "sensor": sensor, "time": at, "value": value})
    return rows


def test_one_row_per_run_in_litres_at_its_start():
    params = _config().watering
    morning = datetime(2026, 7, 2, 5, 50, tzinfo=UTC)
    noon = datetime(2026, 7, 2, 10, 50, tzinfo=UTC)
    rows = pd.DataFrame(_rows([(noon, 1066.56, 6, 2), (morning, 933.24, 5, 2)]))

    events = watering_events(rows, params)

    assert list(events.columns) == EVENT_COLUMNS
    assert list(events.index) == [morning, noon]
    assert events.iloc[0]["volume_l_per_plant"] == pytest.approx(0.93324)
    assert events.iloc[1][["duration_min", "rinse_min"]].tolist() == [6, 2]


def test_zero_volume_rows_are_not_events():
    params = _config().watering
    rows = pd.DataFrame(_rows([(datetime(2025, 5, 1, 6, 50, tzinfo=UTC), 0.0, 0, 0)]))

    assert watering_events(rows, params).empty


def test_each_run_is_labelled_in_local_time_with_its_day_total():
    config = _config()
    # 23:30 UTC on 1 July is 01:30 on 2 July in the field's summer time.
    late = datetime(2026, 7, 1, 23, 30, tzinfo=UTC)
    morning = datetime(2026, 7, 2, 5, 50, tzinfo=UTC)
    next_day = datetime(2026, 7, 3, 5, 50, tzinfo=UTC)
    events = watering_events(pd.DataFrame(_rows([
        (late, 500.0, 3, 0), (morning, 933.24, 5, 2), (next_day, 933.24, 5, 2),
    ])), config.watering)

    runs = describe_runs(events, config.watering.timezone)

    assert list(runs.columns) == RUN_DETAIL_COLUMNS
    assert list(runs.index) == [late, morning, next_day]
    assert runs["label"].tolist() == [
        "01:30 · 0.50 L · 3 min",
        "07:50 · 0.93 L · 5 min + 2 min rinse",
        "07:50 · 0.93 L · 5 min + 2 min rinse",
    ]
    assert runs["day_total_l"].tolist() == pytest.approx([1.43324, 1.43324, 0.93324])


def test_describing_no_runs_is_empty():
    config = _config()
    empty = watering_events(pd.DataFrame(), config.watering)
    assert describe_runs(empty, config.watering.timezone).empty


@pytest.mark.asyncio
async def test_load_events_asks_for_the_configured_sensors():
    config = _config()
    calls = {}

    class FakeProvider:
        async def fetch_data(self, **kwargs):
            calls.update(kwargs)
            return pd.DataFrame(_rows([(datetime(2025, 4, 29, 6, 50, tzinfo=UTC), 666.6, 5, 0)]))

    events = await load_events(FakeProvider(), config, now=datetime(2025, 5, 1, tzinfo=UTC))

    assert set(calls["sensor_tags"]) == {
        config.watering.volume_sensor, config.watering.duration_sensor,
        config.watering.rinse_sensor,
    }
    assert events.iloc[0]["volume_l_per_plant"] == pytest.approx(0.6666)


@pytest.mark.asyncio
async def test_irrigation_page_shows_each_run_with_its_day_total(monkeypatch):
    import numpy as np
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from wp6_data.blue.irrigation.moisture import fuse
    from wp6_data.blue.routes import irrigation
    from wp6_data.shared.auth import verify_session_user
    from wp6_data.shared.templates.config import configure_dashboard

    configure_dashboard("blue")
    config = _config()
    hours = pd.date_range("2025-06-01", periods=60 * 24, freq="h", tz=UTC)
    probes = pd.DataFrame({p: 20.0 + np.sin(np.arange(len(hours)) / 40) * (i + 1)
                           for i, p in enumerate(config.probes)}, index=hours)
    fused = fuse(probes, config)
    events = watering_events(pd.DataFrame(_rows([
        (datetime(2025, 7, 2, 6, 50, tzinfo=UTC), 1199.88, 9, 0),
        (datetime(2025, 7, 2, 14, 50, tzinfo=UTC), 1199.88, 9, 0),
    ])), config.watering)

    async def fake_fused():
        return fused

    async def fake_events():
        return events

    async def no_weather():
        raise ConnectionError("offline")

    monkeypatch.setattr(irrigation, "fused_moisture", fake_fused)
    monkeypatch.setattr(irrigation, "irrigation_events", fake_events)
    monkeypatch.setattr(irrigation, "irrigation_weather", no_weather)

    app = FastAPI()
    app.include_router(irrigation.router)
    app.dependency_overrides[verify_session_user] = lambda: "test-user"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/irrigation?year=2025")

    assert response.status_code == 200
    assert "Drip watering (log)" in response.text
    # The hover text sits in the figure's JSON, which escapes "·", "<" and "/";
    # check the parts without those.
    assert "day total 2.40 L" in response.text
    assert "1.20 L" in response.text and "9 min" in response.text
