"""The climate refit reads the wire table once, not once per wire and measurement.

Each per-(wire, measurement) read re-fetched and re-unpivoted the whole training
span on the event loop; a dozen of them back to back starved the liveness probe
and got the pod restarted mid-refit.
"""

import pandas as pd

from wp6_data.red.climate import data as climate_data
from wp6_data.red.db import (
    WIRE_READING_COLUMNS,
    WIRE_SENSOR_HEIGHTS,
    wire_device_id,
    wire_readings_frame,
)

WIRES = ("WS_A", "WS_B")
MEASUREMENTS = ("temp", "hum")


def _readings() -> pd.DataFrame:
    times = pd.date_range("2026-01-01", periods=3, freq="5min", tz="UTC")
    records = [
        dict(zip(WIRE_READING_COLUMNS, (
            wire_device_id(wire, height), height, measurement, t, float(i),
        ), strict=True))
        for wire in WIRES
        for height in WIRE_SENSOR_HEIGHTS
        for measurement in MEASUREMENTS
        for i, t in enumerate(reversed(times))  # newest first: the split must sort
    ]
    return wire_readings_frame(records)


def test_split_keys_every_wire_and_measurement_by_height():
    frames = climate_data.split_wire_frames(_readings(), WIRE_SENSOR_HEIGHTS)

    assert set(frames) == {(w, m) for w in WIRES for m in MEASUREMENTS}
    for per_height in frames.values():
        assert set(per_height) == {f"h{h}" for h in WIRE_SENSOR_HEIGHTS}
        for frame in per_height.values():
            assert list(frame.columns) == ["time", "value"]
            assert frame["time"].is_monotonic_increasing


def test_split_leaves_out_heights_not_asked_for():
    asked = WIRE_SENSOR_HEIGHTS[:2]

    frames = climate_data.split_wire_frames(_readings(), asked)

    assert all(set(f) == {f"h{h}" for h in asked} for f in frames.values())


def test_split_of_no_readings_is_empty():
    assert climate_data.split_wire_frames(wire_readings_frame([]), WIRE_SENSOR_HEIGHTS) == {}


async def test_all_wire_frames_fetches_once(monkeypatch):
    calls = 0

    async def load(start=None, end=None):
        nonlocal calls
        calls += 1
        return _readings()

    monkeypatch.setattr(climate_data, "load_wire_readings", load)

    frames = await climate_data.all_wire_frames(WIRE_SENSOR_HEIGHTS)

    assert calls == 1
    assert len(frames) == len(WIRES) * len(MEASUREMENTS)


async def test_one_wire_frames_matches_the_split(monkeypatch):
    async def load(start=None, end=None):
        return _readings()

    monkeypatch.setattr(climate_data, "load_wire_readings", load)

    one = await climate_data.wire_frames(WIRES[0], MEASUREMENTS[0], WIRE_SENSOR_HEIGHTS)
    split = climate_data.split_wire_frames(_readings(), WIRE_SENSOR_HEIGHTS)

    assert one.keys() == split[(WIRES[0], MEASUREMENTS[0])].keys()
    for key, frame in one.items():
        pd.testing.assert_frame_equal(frame, split[(WIRES[0], MEASUREMENTS[0])][key])
