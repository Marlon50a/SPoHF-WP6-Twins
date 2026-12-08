"""Does a closed screen explain the canopy getting less light than the ratio says?

Issue 074 / ``red/dli/MODEL_PAPER.md`` §5.10. Read-only research script: it reads
red's PAR sensors (MySQL) and LetsGrow's screen and lamp state (TSDB) and prints
tables; it writes nothing.

The test compares the hourly canopy/roof ratio, ``TOTAL_LIGHT_SENSOR /
NATURAL_LIGHT_SENSOR``, between hours with the blackout screen closed and hours
with it open. Three controls make that comparison mean something:

- **Lamp-off hours only.** A lit hour raises the canopy sensor and not the roof
  one, so its ratio says nothing about structure or screens.
- **Bright hours only** (roof above ``--min-roof``): at low light the ratio is a
  division by noise, and the deficit the issue reports is a bright-day effect.
- **Same hour of day.** The hourly ratio swings with sun azimuth (0.49-0.78,
  see ``red.lamp.compute_attenuation``), so closed and open are compared per
  local hour, and only hours that have both are kept. The headline is the
  median of those per-hour differences, so an hour that happens to be shaded
  more often cannot pass its azimuth effect off as a screen effect.

Usage::

    uv run python scripts/red_dli_shade_diagnostic.py --start 2026-07-13 --end 2026-09-01

The default window starts where the PAR sensors are representative again after
the 2026 changeover (``exclusions`` in ``red/metadata.yaml``) and ends when the
grower stopped closing the blackout screen by day.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, datetime

import pandas as pd
from dotenv import load_dotenv

from wp6_data.config import RedSettings
from wp6_data.db.pool import close_pool, init_pool
from wp6_data.red.db import MySQLConnection
from wp6_data.red.dli.constants import NATURAL_LIGHT_SENSOR, TOTAL_LIGHT_SENSOR
from wp6_data.red.tsdb import fetch_data_tsdb

LOCAL_TZ = "Europe/Berlin"
SCREEN = "lg_blackout_curtain"
OTHER_SCREEN = "lg_energy_curtain"
LAMP = "lg_assim_light_on"


def hourly(df: pd.DataFrame, column: str) -> pd.Series:
    """Long ``time``/``value`` readings → hourly mean, indexed by UTC hour."""
    if df.empty:
        return pd.Series(dtype="float64", name=column)
    s = df.set_index(pd.to_datetime(df["time"], utc=True))["value"].astype(float)
    return s.resample("1h").mean().rename(column)


async def load(start: datetime, end: datetime) -> pd.DataFrame:
    settings = RedSettings()
    db = MySQLConnection(
        host=settings.db_host, port=settings.db_port, user=settings.db_user,
        password=settings.db_password, database=settings.db_name,
    )
    await db.connect()
    await init_pool(settings.tsdb_url)
    try:
        par = await db.get_par_readings(
            [NATURAL_LIGHT_SENSOR, TOTAL_LIGHT_SENSOR], start=start, end=end, limit=2_000_000,
        )
        lg = await fetch_data_tsdb(
            [SCREEN, OTHER_SCREEN, LAMP], start=start, end=end, limit=2_000_000,
        )
    finally:
        await db.close()
        await close_pool()

    def par_of(device: str, name: str) -> pd.Series:
        return hourly(par[par["device"] == device][["time", "value"]], name)

    def lg_of(tag: str) -> pd.Series:
        return hourly(lg[lg["sensor"] == tag][["time", "value"]], tag)

    frame = pd.concat(
        [par_of(NATURAL_LIGHT_SENSOR, "roof"), par_of(TOTAL_LIGHT_SENSOR, "canopy"),
         lg_of(SCREEN), lg_of(OTHER_SCREEN), lg_of(LAMP)],
        axis=1,
    )
    frame["hour"] = frame.index.tz_convert(LOCAL_TZ).hour
    frame["day"] = frame.index.tz_convert(LOCAL_TZ).date
    return frame


def report(frame: pd.DataFrame, min_roof: float, closed_pct: float) -> None:
    usable = frame.dropna(subset=["roof", "canopy", SCREEN, LAMP])
    usable = usable[(usable[LAMP] == 0) & (usable["roof"] > min_roof)].copy()
    usable["ratio"] = usable["canopy"] / usable["roof"]
    usable["state"] = usable[SCREEN].map(lambda v: "closed" if v >= closed_pct else
                                         ("open" if v == 0 else "partial"))
    if not {"closed", "open"} <= set(usable["state"]):
        print(usable["state"].value_counts().to_string())
        print(f"Need both closed (>= {closed_pct}%) and open hours to compare;"
              " try a lower --closed-pct.")
        return
    print(f"lamp-off hours with roof > {min_roof:.0f} µmol/m²/s: {len(usable)}"
          f" ({usable['day'].nunique()} days)")
    print(usable["state"].value_counts().to_string(), "\n")
    if usable[OTHER_SCREEN].gt(0).any():
        print(f"note: {OTHER_SCREEN} also closed in "
              f"{int(usable[OTHER_SCREEN].gt(0).sum())} of these hours\n")

    by_hour = usable[usable["state"] != "partial"].pivot_table(
        index="hour", columns="state", values="ratio", aggfunc=["median", "count"],
    )
    by_hour.columns = [f"{a}_{b}" for a, b in by_hour.columns]
    paired = by_hour.dropna(subset=["median_closed", "median_open"]).copy()
    paired["diff"] = paired["median_closed"] - paired["median_open"]
    print("Ratio canopy/roof by local hour, closed vs open:")
    print(paired.round(3).to_string(), "\n")
    if paired.empty:
        print("No hour has both closed and open readings: no comparison possible.")
        return
    print(f"Median per-hour difference (closed − open): {paired['diff'].median():+.3f}"
          f" over {len(paired)} hours; open-ratio median {paired['median_open'].median():.3f}")

    # Same day, same hour-of-day neighbourhood: days with both states.
    both = usable[usable["state"] != "partial"].groupby("day")["state"].nunique()
    mixed_days = both[both == 2].index
    if len(mixed_days):
        sub = usable[usable["day"].isin(mixed_days) & (usable["state"] != "partial")]
        per_day = sub.pivot_table(index="day", columns="state", values="ratio", aggfunc="median")
        per_day["diff"] = per_day["closed"] - per_day["open"]
        print(f"\nDays with both states ({len(per_day)}), median ratio per state:")
        print(per_day.round(3).to_string())
        print(f"Median within-day difference: {per_day['diff'].median():+.3f}")


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--start", default="2026-07-13")
    parser.add_argument("--end", default="2026-09-01")
    parser.add_argument("--min-roof", type=float, default=300.0,
                        help="Only hours with roof PAR above this (µmol/m²/s)")
    # Hourly means of a 5-min position: a screen closed for part of an hour, or
    # partly closed, averages to a few percent. After the 2026 changeover the
    # screen only ever closed partly, so the default counts any closure.
    parser.add_argument("--closed-pct", type=float, default=1.0,
                        help="Hourly mean screen position at or above this %% counts as closed")
    args = parser.parse_args()
    start = datetime.fromisoformat(args.start).replace(tzinfo=UTC)
    end = datetime.fromisoformat(args.end).replace(tzinfo=UTC)
    frame = asyncio.run(load(start, end))
    report(frame, args.min_roof, args.closed_pct)


if __name__ == "__main__":
    main()
