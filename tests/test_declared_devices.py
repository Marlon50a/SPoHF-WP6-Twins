"""DeclaredDevicesOnly: a twin's views show only the devices its metadata declares."""

from datetime import timedelta
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from wp6_data.shared.aggregation import BUCKETED_COLUMNS
from wp6_data.shared.declared import DeclaredDevicesOnly
from wp6_data.shared.metadata import MetadataRegistry
from wp6_data.shared.routes.status import _undeclared_note

DECLARED = "SPoHF_EC-BV_rij1"
WILDCARD_MATCH = "Org1 / plant 3"
UNDECLARED = "Natte bol <test>"
SENSOR = "temperature"
OTHER_SENSOR = "humidity"


class FakeProvider:
    """Records what reached it, and serves one declared and one undeclared device."""

    def __init__(self) -> None:
        self.fetch_calls: list[dict[str, Any]] = []

    async def fetch_available_sensors(self) -> list[dict[str, Any]]:
        return [
            {"device": DECLARED, "sensor": SENSOR, "readings": 1},
            {"device": WILDCARD_MATCH, "sensor": SENSOR, "readings": 1},
            {"device": UNDECLARED, "sensor": SENSOR, "readings": 1},
            {"device": UNDECLARED, "sensor": OTHER_SENSOR, "readings": 1},
        ]

    async def fetch_daily_coverage(self) -> list[dict[str, Any]]:
        return [{"device": d, "sensor": SENSOR, "day": None} for d in (DECLARED, UNDECLARED)]

    async def fetch_device_data(self) -> dict[str, dict]:
        return {DECLARED: {"sensors": [SENSOR]}, UNDECLARED: {"sensors": [SENSOR]}}

    async def fetch_data(self, **kwargs: Any) -> pd.DataFrame:
        self.fetch_calls.append(kwargs)
        return pd.DataFrame({"device": kwargs["device_names"]})

    def twin_specific(self) -> str:
        return "passed through"


@pytest.fixture
def metadata(tmp_path: Path) -> MetadataRegistry:
    yaml_path = tmp_path / "metadata.yaml"
    yaml_path.write_text(
        f'devices:\n  "{DECLARED}":\n    type: x\n  "Org1 / plant *":\n    type: y\n',
    )
    return MetadataRegistry(yaml_path)


@pytest.fixture
def inner() -> FakeProvider:
    return FakeProvider()


@pytest.fixture
def provider(inner: FakeProvider, metadata: MetadataRegistry) -> DeclaredDevicesOnly:
    return DeclaredDevicesOnly(inner, metadata)


async def test_listings_drop_undeclared_devices(provider: DeclaredDevicesOnly) -> None:
    sensors = await provider.fetch_available_sensors()
    assert {s["device"] for s in sensors} == {DECLARED, WILDCARD_MATCH}
    coverage = await provider.fetch_daily_coverage()
    assert {r["device"] for r in coverage} == {DECLARED}
    assert set(await provider.fetch_device_data()) == {DECLARED}


async def test_unfiltered_fetch_names_the_declared_devices(
    provider: DeclaredDevicesOnly, inner: FakeProvider,
) -> None:
    """Pushed down, so undeclared rows cannot use up the row limit."""
    await provider.fetch_data(sensor_tags=[SENSOR])
    assert inner.fetch_calls[0]["device_names"] == sorted([DECLARED, WILDCARD_MATCH])
    assert inner.fetch_calls[0]["sensor_tags"] == [SENSOR]


async def test_explicit_devices_lose_the_undeclared_ones(
    provider: DeclaredDevicesOnly, inner: FakeProvider,
) -> None:
    await provider.fetch_data(device_names=[DECLARED, UNDECLARED])
    assert inner.fetch_calls[0]["device_names"] == [DECLARED]


@pytest.mark.parametrize(
    ("bucket", "agg", "columns"),
    [
        (None, None, BUCKETED_COLUMNS[:4]),
        (timedelta(hours=1), "avg", BUCKETED_COLUMNS),
    ],
)
async def test_only_undeclared_devices_returns_empty_without_querying(
    provider: DeclaredDevicesOnly,
    inner: FakeProvider,
    bucket: timedelta | None,
    agg: str | None,
    columns: list[str],
) -> None:
    """An empty device list means "no filter" to a provider, so it never gets one."""
    df = await provider.fetch_data(device_names=[UNDECLARED], bucket=bucket, agg=agg)
    assert df.empty
    assert list(df.columns) == columns
    assert inner.fetch_calls == []


async def test_undeclared_devices_lists_what_is_hidden(provider: DeclaredDevicesOnly) -> None:
    assert await provider.undeclared_devices() == {UNDECLARED: [OTHER_SENSOR, SENSOR]}


def test_twin_specific_methods_pass_through(provider: DeclaredDevicesOnly) -> None:
    assert provider.twin_specific() == "passed through"


async def test_status_note_names_hidden_devices_escaped(provider: DeclaredDevicesOnly) -> None:
    note = await _undeclared_note(provider)
    assert "1 device has data" in note
    assert "Natte bol &lt;test&gt;" in note
    assert UNDECLARED not in note


async def test_status_note_is_empty_for_an_unwrapped_provider(inner: FakeProvider) -> None:
    assert await _undeclared_note(inner) == ""
