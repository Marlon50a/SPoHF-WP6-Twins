"""The soil page's fertigation overlay reads ingested events, not the CSV."""

from datetime import UTC, date, datetime, timedelta

import pandas as pd
import pytest

from wp6_data.blue.fertigation_events import VOLUME_TAG
from wp6_data.blue.routes.monitor.soil import _load_fertigation_event_days


class _Provider:
    """Stands in for the blue provider; records what the overlay asked for."""

    def __init__(self, frame: pd.DataFrame | None = None, error: Exception | None = None):
        self.frame = frame
        self.error = error
        self.calls: list[dict] = []

    async def fetch_data(self, **kwargs) -> pd.DataFrame:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.frame


def _event(device: str, day: date, value: float, ordinal: int = 1) -> dict:
    # Same stamp the ingest writes: the day's UTC midnight plus an ordinal second.
    ts = datetime(day.year, day.month, day.day, tzinfo=UTC) + timedelta(seconds=ordinal)
    return {"device": device, "sensor": VOLUME_TAG, "time": ts, "value": value}


@pytest.mark.asyncio
async def test_dosed_days_across_treatments_are_unique_and_sorted():
    frame = pd.DataFrame([
        _event("Org1", date(2025, 6, 3), 250.0),
        _event("Ca", date(2025, 6, 3), 300.0),
        _event("Ca", date(2025, 6, 3), 120.0, ordinal=2),
        _event("K", date(2025, 4, 29), 200.0),
    ])
    provider = _Provider(frame)

    days = await _load_fertigation_event_days(provider)

    assert days == [date(2025, 4, 29), date(2025, 6, 3)]
    assert provider.calls == [{"sensor_tags": [VOLUME_TAG]}]


@pytest.mark.asyncio
async def test_zero_volume_rows_are_not_events():
    frame = pd.DataFrame([
        _event("Org1", date(2025, 6, 3), 0.0),
        _event("Ca", date(2025, 6, 17), 300.0),
    ])

    assert await _load_fertigation_event_days(_Provider(frame)) == [date(2025, 6, 17)]


@pytest.mark.asyncio
async def test_no_ingested_events_means_no_overlay():
    empty = pd.DataFrame(columns=["device", "sensor", "time", "value"])

    assert await _load_fertigation_event_days(_Provider(empty)) == []


@pytest.mark.asyncio
async def test_failed_lookup_hides_the_overlay_instead_of_the_chart():
    provider = _Provider(error=RuntimeError("pool exhausted"))

    assert await _load_fertigation_event_days(provider) == []
