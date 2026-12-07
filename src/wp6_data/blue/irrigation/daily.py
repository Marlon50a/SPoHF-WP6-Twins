"""The daily frame the irrigation models work on.

Models step one day at a time (the FAO-56 resolution), on:

- ``s``: daily mean soil moisture of the **model probe** (``model.probe``), on
  its own 0–1 scale (0 dry – 1 wet), with the fusion's masks applied. One
  probe, not the fused median: the median flattens what single probes show,
  and forecast worse out of sample (research note §13). NaN on a day with
  fewer than :data:`MIN_HOURS` usable hours.
- ``rain_mm``, ``et0_mm``: daily sums of the fused rain and Open-Meteo ET0.
- ``irrigation_l``: drip dose that day, litres per plant. NaN before the
  irrigation log starts: the farm watered then too, so the dose is unknown,
  not zero.
- ``coverage``: mean probes used per hour in the fused stream, for inspection.
- ``soil_temp_c``: daily mean of the hourly *median* soil temperature across
  probes. A median, so one faulty probe can't move it (``03`` reported −3.7 °C
  in Nov 2026 while the others stayed above 1.3 °C).

The day is the field's local calendar day, so an evening watering and the night
after it fall on the dates the farm would name.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd

if TYPE_CHECKING:
    from wp6_data.blue.irrigation.config import WateringParams
    from wp6_data.blue.irrigation.moisture import FusedMoisture
    from wp6_data.blue.irrigation.weather import IrrigationWeather

#: Columns of :func:`daily_frame`.
DAILY_COLUMNS = ["s", "rain_mm", "et0_mm", "irrigation_l", "coverage", "soil_temp_c"]

#: A day's soil moisture needs at least this many usable hours.
MIN_HOURS = 18


def _local_day(index: pd.DatetimeIndex, timezone: str) -> pd.Index:
    return pd.Index(index.tz_convert(timezone).date, name="day")


def daily_frame(
    fused: FusedMoisture,
    weather: IrrigationWeather,
    events: pd.DataFrame | None,
    watering: WateringParams,
    probe: str,
) -> pd.DataFrame:
    """One row per local day with *probe*'s soil moisture, weather and watering."""
    timezone = watering.timezone
    used = fused.scaled[probe]
    by_day = _local_day(used.index, timezone)
    s_mean = used.groupby(by_day).mean()
    s_hours = used.notna().groupby(by_day).sum()
    coverage = fused.coverage.groupby(by_day).mean()
    s = s_mean.where(s_hours >= MIN_HOURS)

    hours = pd.concat([weather.actual, weather.forecast])
    weather_day = _local_day(hours.index, timezone)
    rain = hours["rain_mm"].groupby(weather_day).sum(min_count=1)
    et0 = hours["et0_mm"].groupby(weather_day).sum(min_count=1)

    if events is None or events.empty:
        irrigation = pd.Series(dtype=float)
    else:
        irrigation = events["volume_l_per_plant"].groupby(
            _local_day(events.index, timezone),
        ).sum()

    if fused.soil_temperature is not None:
        hourly_t = fused.soil_temperature.median(axis=1)
        soil_temp = hourly_t.groupby(_local_day(hourly_t.index, timezone)).mean()
    else:
        soil_temp = pd.Series(dtype=float)

    days = s.index.union(rain.index)
    frame = pd.DataFrame({
        "s": s.reindex(days),
        "rain_mm": rain.reindex(days),
        "et0_mm": et0.reindex(days),
        "irrigation_l": irrigation.reindex(days).fillna(0.0).where(
            pd.Index(days) >= watering.log_start,
        ),
        "coverage": coverage.reindex(days),
        "soil_temp_c": soil_temp.reindex(days),
    })
    frame.index = pd.DatetimeIndex(frame.index, name="day")
    return frame[DAILY_COLUMNS]
