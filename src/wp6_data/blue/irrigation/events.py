"""Watering events for the irrigation twin, read from the farm's irrigation log.

The log is ingested as manual readings (``blue/irrigation_log.py``): one row
per watering run, at its real start time, with the volume per plant (rinse
included), the run length and the rinse. Here those readings become a frame
with **one row per run**. The daily model sums the runs per local day
(``daily.daily_frame``); the charts show every run at its time (:func:`describe_runs`).

The farm runs one irrigation program over the whole field, so runs from
different programs are not told apart: a second program would need per-program
handling here.
"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from typing import TYPE_CHECKING

import pandas as pd

if TYPE_CHECKING:
    from wp6_data.blue.irrigation.config import IrrigationConfig, WateringParams
    from wp6_data.shared.twin import SensorDataProvider

#: Columns of the frame :func:`watering_events` returns, indexed by run start (UTC).
EVENT_COLUMNS = ["volume_l_per_plant", "duration_min", "rinse_min"]

#: Columns of :func:`describe_runs`.
RUN_DETAIL_COLUMNS = ["label", "day_total_l"]

_ML_PER_L = 1000.0


def watering_events(readings: pd.DataFrame, params: WateringParams) -> pd.DataFrame:
    """Long irrigation readings (``device``/``sensor``/``time``/``value``) → one row per run."""
    empty = pd.DataFrame(columns=EVENT_COLUMNS, index=pd.DatetimeIndex([], tz=UTC))
    if readings.empty:
        return empty
    columns = {
        params.volume_sensor: "volume_l_per_plant",
        params.duration_sensor: "duration_min",
        params.rinse_sensor: "rinse_min",
    }
    rows = readings[readings["sensor"].isin(columns)].assign(
        time=lambda d: pd.to_datetime(d["time"], utc=True),
    )
    runs = rows.pivot_table(index="time", columns="sensor", values="value", aggfunc="sum")
    runs = runs.rename(columns=columns).reindex(columns=EVENT_COLUMNS)
    runs["volume_l_per_plant"] /= _ML_PER_L
    runs = runs[runs["volume_l_per_plant"] > 0]
    if runs.empty:
        return empty
    runs.index = pd.DatetimeIndex(runs.index).tz_convert(UTC)
    runs.index.name = None
    runs.columns.name = None
    return runs.sort_index()


def describe_runs(events: pd.DataFrame, timezone: str) -> pd.DataFrame:
    """For each run (same index as *events*): a one-line ``label`` and its local day's total.

    The label is the run's local start, litres and minutes, e.g.
    ``07:50 · 0.93 L · 5 min + 2 min rinse``.
    """
    if events.empty:
        return pd.DataFrame(columns=RUN_DETAIL_COLUMNS, index=events.index)
    local = events.index.tz_convert(timezone)
    rinse = events["rinse_min"]
    minutes = events["duration_min"].map("{:.0f} min".format) + [
        f" + {r:.0f} min rinse" if pd.notna(r) and r > 0 else "" for r in rinse
    ]
    label = (pd.Series(local.strftime("%H:%M"), index=events.index)
             + events["volume_l_per_plant"].map(" · {:.2f} L · ".format) + minutes)
    day_total = events["volume_l_per_plant"].groupby(local.date).transform("sum")
    return pd.DataFrame({"label": label, "day_total_l": day_total.to_numpy()},
                        index=events.index)


async def load_events(
    provider: SensorDataProvider, config: IrrigationConfig, *, now: datetime,
) -> pd.DataFrame:
    """All watering runs from ``history_start`` up to *now*."""
    params = config.watering
    start = datetime.combine(config.history_start, time.min, tzinfo=UTC)
    rows = await provider.fetch_data(
        sensor_tags=[params.volume_sensor, params.duration_sensor, params.rinse_sensor],
        start=start,
        end=now + timedelta(days=1),
    )
    return watering_events(rows, params)
