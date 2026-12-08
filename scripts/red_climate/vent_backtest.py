"""Does the greenhouse vent position improve link 2 of red's climate chain? (issue 083)

A backtest, not a model change. Link 2 predicts the greenhouse-level indoor state
(temp, hum, CO2, natural PAR) from its own recent lags plus link-1 weather at the
target hour. Vent position is the one controlled input it lacks, and the model is
weakest exactly in the vented hours (MODEL_PAPER §7.3). LetsGrow logs the vent
position every 5 minutes, so it can be tried directly.

Variants, all scored out of fold (day-blocked folds, red/fitting.py) on the
**same rows**, so a variant cannot look better by losing the hard hours:

- ``base``      link 2 as trained today
- ``vent_lag``  + vent position at t and its lags. Known at forecast time
                (LetsGrow is live), so servable without forecasting the vent.
- ``vent_ahead`` + vent position at t + horizon. Not servable: an oracle, the
                upper bound of what a perfect vent forecast would add.

The configured exclusions are dropped from the indoor series for every variant
(``--keep-excluded`` reproduces what link 2 does today, which does not drop them).

usage (repo root, .env with the red MySQL settings and WP6_RED_TSDB_URL):

    uv run python scripts/red_climate/vent_backtest.py fetch <dir>
    uv run python scripts/red_climate/vent_backtest.py score <dir> [--keep-excluded]

``fetch`` caches weather, outdoor, indoor and LetsGrow vent as pickles in <dir>;
``score`` reads only the cache.
"""

from __future__ import annotations

import argparse
import asyncio
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import psycopg

from wp6_data.red import deps
from wp6_data.red.climate import data as climate_data
from wp6_data.red.climate.config import load_climate_model
from wp6_data.red.climate.features import build_supervised, hourly_frame
from wp6_data.red.climate.model import (
    OUTDOOR_PREFIX,
    WEATHER_VARIABLES,
    IndoorClimateModel,
)
from wp6_data.red.db import MySQLConnection
from wp6_data.red.fitting import out_of_fold_predictions, rmse

#: LetsGrow tags that describe how open the house is, as `readings.sensor_tag`.
VENT_TAGS = ("lg_vent_lee", "lg_vent_wind")

#: Horizons reported (a subset of the configured ones keeps the table readable).
HORIZONS = (1, 3, 6, 12, 24)

#: UTC hours treated as "midday" when summarising, matching the hours where
#: MODEL_PAPER §7.3 found the error peaks (it reports UTC hours too).
MIDDAY_UTC = range(9, 15)

# ── fetch ───────────────────────────────────────────────────────────────────


def _tsdb_url() -> str:
    if url := os.environ.get("WP6_RED_TSDB_URL"):
        return url
    for line in Path(".env").read_text().splitlines():
        if line.startswith("WP6_RED_TSDB_URL="):
            return line.split("=", 1)[1].strip().strip('"')
    raise SystemExit("set WP6_RED_TSDB_URL (or run from the repo root with a .env)")


def _vent_hourly(start: datetime, end: datetime) -> pd.DataFrame:
    sql = """
        SELECT time_bucket('1 hour', time) AS time, sensor_tag, avg(value) AS value
        FROM readings
        WHERE sensor_tag = ANY(%s) AND time >= %s AND time < %s
        GROUP BY 1, 2
    """
    with psycopg.connect(_tsdb_url()) as conn:
        rows = conn.execute(sql, (list(VENT_TAGS), start, end)).fetchall()
    return pd.DataFrame(rows, columns=["time", "sensor", "value"])


async def fetch(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    config = load_climate_model(deps._METADATA_PATH)
    deps.db = MySQLConnection(
        host=deps.DB_HOST, port=deps.DB_PORT, user=deps.DB_USER,
        password=deps.DB_PASSWORD, database=deps.DB_NAME,
    )
    await deps.db.connect()

    today = datetime.now(UTC).date()
    start = datetime.combine(config.training_start, datetime.min.time(), tzinfo=UTC)
    end = datetime.combine(today, datetime.min.time(), tzinfo=UTC) + timedelta(days=1)

    weather = await deps.get_weather_client().get_hourly(
        list(WEATHER_VARIABLES), start=config.training_start, end=today
    )
    weather.to_pickle(out / "weather.pkl")

    outdoor = await climate_data.sensor_frames(
        {name: (config.outdoor.device, name) for name in config.outdoor.sensors},
        start, end,
    )
    for name, df in outdoor.items():
        df.to_pickle(out / f"outdoor__{name}.pkl")

    for reference in config.references:
        indoor = await climate_data.sensor_frames(
            {name: (reference.device, sensor) for name, sensor in reference.sensors.items()},
            start, end,
        )
        par = await climate_data.sensor_series(
            config.par.natural.device, config.par.natural.sensor, start, end,
        )
        if not par.empty:
            indoor["par"] = par
        for name, df in indoor.items():
            df.to_pickle(out / f"indoor__{reference.key}__{name}.pkl")

    _vent_hourly(start, end).to_pickle(out / "vent.pkl")
    await deps.db.close()
    print("cached in", out)


# ── score ───────────────────────────────────────────────────────────────────


def _load(out: Path, prefix: str) -> dict[str, pd.DataFrame]:
    return {
        p.stem.split("__")[-1]: pd.read_pickle(p)
        for p in sorted(out.glob(f"{prefix}*.pkl"))
    }


def _variants(targets: list[str], exogenous: list[str], vent: list[str]) -> dict:
    return {
        "base": (targets, exogenous),
        "vent_lag": ([*targets, *vent], exogenous),
        "vent_ahead": (targets, [*exogenous, *vent]),
    }


def score(out: Path, *, keep_excluded: bool) -> pd.DataFrame:
    config = load_climate_model(deps._METADATA_PATH)
    weather = pd.read_pickle(out / "weather.pkl")
    outdoor = _load(out, "outdoor__")
    vent_long = pd.read_pickle(out / "vent.pkl")
    vent = hourly_frame({
        tag: vent_long.loc[vent_long["sensor"] == tag, ["time", "value"]]
        for tag in VENT_TAGS
    })
    vent_cols = list(vent.columns)

    rows: list[dict] = []
    for reference in config.references:
        indoor = _load(out, f"indoor__{reference.key}__")
        if not indoor:
            continue
        if not keep_excluded:
            indoor = {name: config.drop_excluded(df) for name, df in indoor.items()}
        targets = list(indoor)

        model = IndoorClimateModel(config, reference.key)
        weather_hourly = model._weather_frame(weather)
        outdoor_hourly = hourly_frame({f"{OUTDOOR_PREFIX}{n}": df for n, df in outdoor.items()})
        _, predicted_outdoor = model._train_link1(weather_hourly, outdoor_hourly)
        exogenous = list(predicted_outdoor.columns)
        frame = hourly_frame(indoor).join(predicted_outdoor, how="left").join(vent, how="left")

        for target in targets:
            for horizon in HORIZONS:
                sets = {
                    name: build_supervised(
                        frame, target, horizon_hours=horizon,
                        lag_hours=config.lag_hours, autoregressive=ar, exogenous=ex,
                        with_day_of_year=True,
                    )
                    for name, (ar, ex) in _variants(targets, exogenous, vent_cols).items()
                }
                # Score every variant on the rows all of them have, so a variant
                # cannot look better by losing the hours vent data is missing.
                common = set.intersection(*(set(s.time_at) for s in sets.values()))
                if len(common) < 500:
                    continue
                for name, s in sets.items():
                    oof, mask = out_of_fold_predictions(s.X, s.y, s.feature_names, s.days)
                    keep = mask & s.time_at.isin(common).to_numpy()
                    hours = s.time_target[keep].dt.hour.to_numpy()
                    mid = np.isin(hours, list(MIDDAY_UTC))
                    y, p, now = s.y[keep], oof[keep], s.y_now[keep]
                    rows.append({
                        "reference": reference.key, "target": target, "horizon": horizon,
                        "variant": name, "n": int(keep.sum()),
                        "rmse": rmse(y, p), "rmse_midday": rmse(y[mid], p[mid]),
                        "rmse_night": rmse(y[~mid], p[~mid]),
                        "persistence": rmse(y, now),
                        "by_hour": {int(h): rmse(y[hours == h], p[hours == h])
                                    for h in np.unique(hours)},
                    })
                print(reference.key, target, horizon, "done", flush=True)
    return pd.DataFrame(rows)


def exclusions(out: Path, reference: str = "s2103") -> pd.DataFrame:
    """What training link 2 on the excluded span costs, on real-greenhouse rows only.

    Link 2 today does not drop the configured exclusions (only link 3 does). Both
    fits here are scored on the same rows, none of which touches an excluded day
    at ``t`` or at ``t + horizon``, so the difference is the training data alone.
    """
    config = load_climate_model(deps._METADATA_PATH)
    indoor = _load(out, f"indoor__{reference}__")
    outdoor = _load(out, "outdoor__")
    model = IndoorClimateModel(config, reference)
    _, predicted_outdoor = model._train_link1(
        model._weather_frame(pd.read_pickle(out / "weather.pkl")),
        hourly_frame({f"{OUTDOOR_PREFIX}{n}": df for n, df in outdoor.items()}),
    )
    exogenous = list(predicted_outdoor.columns)
    frames = {
        "kept": hourly_frame(indoor).join(predicted_outdoor, how="left"),
        "dropped": hourly_frame(
            {n: config.drop_excluded(df) for n, df in indoor.items()}
        ).join(predicted_outdoor, how="left"),
    }

    def excluded(times: pd.Series) -> np.ndarray:
        return times.dt.date.map(config.is_excluded).astype(bool).to_numpy()

    rows: list[dict] = []
    for target in indoor:
        for horizon in HORIZONS:
            scored: dict[str, pd.DataFrame] = {}
            for name, frame in frames.items():
                s = build_supervised(
                    frame, target, horizon_hours=horizon, lag_hours=config.lag_hours,
                    autoregressive=list(indoor), exogenous=exogenous,
                )
                oof, mask = out_of_fold_predictions(s.X, s.y, s.feature_names, s.days)
                ok = mask & ~excluded(s.time_at) & ~excluded(s.time_target)
                scored[name] = pd.DataFrame(
                    {"y": s.y[ok], "p": oof[ok],
                     "hour": s.time_target[ok].dt.hour.to_numpy()},
                    index=s.time_at[ok].to_numpy(),
                )
            joined = scored["kept"].join(scored["dropped"], lsuffix="_kept",
                                         rsuffix="_dropped", how="inner")
            mid = joined["hour_kept"].isin(list(MIDDAY_UTC)).to_numpy()
            for name in frames:
                y, p = joined[f"y_{name}"].to_numpy(), joined[f"p_{name}"].to_numpy()
                rows.append({"target": target, "horizon": horizon, "trained": name,
                             "n": len(joined), "rmse": rmse(y, p),
                             "rmse_midday": rmse(y[mid], p[mid])})
    return pd.DataFrame(rows)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=["fetch", "score", "exclusions"])
    parser.add_argument("dir", type=Path)
    parser.add_argument("--keep-excluded", action="store_true")
    args = parser.parse_args()
    if args.step == "fetch":
        asyncio.run(fetch(args.dir))
        return
    if args.step == "exclusions":
        result = exclusions(args.dir)
        result.to_pickle(args.dir / "exclusions.pkl")
        print(result.round(2).to_string(index=False))
        return
    result = score(args.dir, keep_excluded=args.keep_excluded)
    name = "scores_keep_excluded.pkl" if args.keep_excluded else "scores.pkl"
    result.to_pickle(args.dir / name)
    print(result.drop(columns="by_hour").to_string())


if __name__ == "__main__":
    main()
