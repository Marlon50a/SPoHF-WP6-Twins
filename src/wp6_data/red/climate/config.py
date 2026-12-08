"""Configuration for red's climate model.

Red-only config read from the top-level ``climate_model`` key in red's
``metadata.yaml`` (the shared metadata registry ignores it, keeping ``shared/``
twin-agnostic). Like ``risk/config.py``, the models declare **no defaults**: a
missing or malformed block fails loudly at load rather than training on guessed
dates and sensor ids.

Two things live here rather than in code because they are findings about the
greenhouse, not decisions about the software, and they will change without any
code changing:

- ``training_start`` — supersedes the former ``DEFAULT_TRAINING_START`` constant.
- ``exclusions`` — dated spans no fit may see. The dates are measured; the
  *cause* is recorded as prose and may be corrected independently.

Which wires exist and which heights they report is deliberately *not* here: the
wires come from upstream's ``wire_sensor_map`` (see ``red/wires.py``), and a
height the wire never filled simply has no readings to fit.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd  # type: ignore[import-untyped]
import yaml
from pydantic import BaseModel

from wp6_data.shared.artifacts import fingerprint


class OutdoorReference(BaseModel):
    """The local outdoor weather station link 1 calibrates the API against."""

    device: str
    sensors: list[str]


class GreenhouseReference(BaseModel):
    """A candidate greenhouse-level reference for per-height deviations.

    Several are declared and fitted against each other; which one gives the
    tighter deviations is reported rather than assumed.
    """

    key: str
    device: str
    sensors: dict[str, str]  # target name -> sensor tag on the device


class SensorRef(BaseModel):
    """One ``(device, sensor)`` pair."""

    device: str
    sensor: str


class ParReferences(BaseModel):
    """The two PAR references light needs.

    ``natural`` is the above-lamp sensor — the part of canopy light weather can
    explain, and what link 2 predicts. ``canopy`` is the under-lamp sensor, the
    reference link 3 measures per-height deviations against because the wire PAR
    sensors hang under the lamps too. Keeping both named separately is what
    stopped the chain predicting an operator's lamp schedule from the weather.
    """

    natural: SensorRef
    canopy: SensorRef


class Exclusion(BaseModel):
    """A dated span no fit may train on. ``end`` is exclusive."""

    start: date
    end: date
    reason: str

    def covers(self, day: date) -> bool:
        return self.start <= day < self.end


class ClimateModelConfig(BaseModel):
    """The full climate-model configuration block."""

    training_start: date
    outdoor: OutdoorReference
    references: list[GreenhouseReference]
    par: ParReferences
    horizons_hours: list[int]
    lag_hours: list[int]
    par_floor: float
    exclusions: list[Exclusion]

    def fit_fingerprint(self) -> str:
        """Identifies the configuration a model was fitted under.

        Every field that shapes the fit is included: the training window, the
        horizons, the lag set, the references, the PAR floor and the exclusions'
        dates. A model whose fingerprint does not match the config now on disk
        was fitted to answer a different question, and is refused rather than
        served — see `shared.artifacts`.

        An exclusion's ``reason`` is left out: it is prose explaining the span,
        and correcting it must not throw away a model fitted on the same data.
        """
        return fingerprint(
            self.model_dump(mode="json", exclude={"exclusions": {"__all__": {"reason"}}})
        )

    def reference(self, key: str) -> GreenhouseReference:
        """The declared reference named ``key``; raises if it isn't declared."""
        for candidate in self.references:
            if candidate.key == key:
                return candidate
        declared = ", ".join(r.key for r in self.references)
        raise KeyError(f"no reference {key!r}; declared: {declared}")

    def is_excluded(self, day: date) -> bool:
        """Whether ``day`` falls inside any excluded span."""
        return any(e.covers(day) for e in self.exclusions)

    def drop_excluded(self, df: pd.DataFrame, time_col: str = "time") -> pd.DataFrame:
        """Rows of ``df`` outside every excluded span.

        Dropped rather than masked: an excluded stretch is not low-quality data
        to be down-weighted, it is a period the sensors were not measuring what
        their names say.
        """
        if df.empty or not self.exclusions:
            return df
        days = pd.to_datetime(df[time_col], utc=True).dt.date
        keep = ~days.map(self.is_excluded).astype(bool)
        return df[keep]


def load_climate_model(yaml_path: Path) -> ClimateModelConfig:
    """Load and validate the ``climate_model`` block from a twin metadata YAML.

    Raises if the file or the key is absent, or if any value is missing — the
    model must never train on implicit defaults.
    """
    raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
    if "climate_model" not in raw:
        raise ValueError(f"no 'climate_model' block in {yaml_path}")
    return ClimateModelConfig(**raw["climate_model"])
