"""The daily frame the model works on: one probe's soil moisture, per local day."""

from datetime import UTC

import numpy as np
import pandas as pd
import yaml

from wp6_data.blue.irrigation.config import CONFIG_PATH, IrrigationConfig
from wp6_data.blue.irrigation.daily import MIN_HOURS, daily_frame
from wp6_data.blue.irrigation.events import EVENT_COLUMNS
from wp6_data.blue.irrigation.moisture import FusedMoisture
from wp6_data.blue.irrigation.weather import IrrigationWeather

HOURS = pd.date_range("2025-06-01", periods=3 * 24, freq="h", tz=UTC)


def _config() -> IrrigationConfig:
    with CONFIG_PATH.open(encoding="utf-8") as f:
        return IrrigationConfig(**yaml.safe_load(f))


def _moisture(scaled: pd.DataFrame) -> FusedMoisture:
    return FusedMoisture(
        fused=scaled.median(axis=1), coverage=scaled.notna().sum(axis=1),
        low=scaled.quantile(0.25, axis=1), high=scaled.quantile(0.75, axis=1),
        scaled=scaled, reasons=scaled.notna().map(lambda ok: "" if ok else "missing"),
        references={}, raw=scaled,
    )


def _weather() -> IrrigationWeather:
    hourly = pd.DataFrame({"rain_mm": 0.0, "et0_mm": 0.1}, index=HOURS)
    return IrrigationWeather(actual=hourly, forecast=hourly.iloc[:0])


def _no_events() -> pd.DataFrame:
    return pd.DataFrame(columns=EVENT_COLUMNS, index=pd.DatetimeIndex([], tz=UTC))


def test_soil_moisture_is_the_model_probe_not_the_median():
    config = _config()
    probe = config.model.probe
    others = [p for p in config.probes if p != probe]
    scaled = pd.DataFrame(0.8, index=HOURS, columns=list(config.probes))
    scaled[probe] = 0.3

    frame = daily_frame(_moisture(scaled), _weather(), _no_events(), config.watering, probe)

    assert np.allclose(frame["s"].dropna(), 0.3)
    assert scaled[others].median(axis=1).eq(0.8).all()  # the median would have said 0.8


def test_a_day_with_too_few_probe_hours_has_no_reading():
    config = _config()
    probe = config.model.probe
    scaled = pd.DataFrame(0.5, index=HOURS, columns=list(config.probes))
    local_days = HOURS.tz_convert(config.watering.timezone).date
    thin_day = sorted(set(local_days))[1]
    thin = np.flatnonzero(local_days == thin_day)
    scaled.iloc[thin[: len(thin) - MIN_HOURS + 1], scaled.columns.get_loc(probe)] = np.nan

    frame = daily_frame(_moisture(scaled), _weather(), _no_events(), config.watering, probe)

    assert np.isnan(frame.loc[pd.Timestamp(thin_day), "s"])
