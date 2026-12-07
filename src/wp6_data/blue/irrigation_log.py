"""Blue ``irrigation`` source: the farm's yearly irrigation log.

The farm delivers one Excel file per season (``<year>_Irrigation_Spohf.xlsx``).
Its ``Per beurt`` sheet has one row per watering run:

``Programma, Datum, Beurt_nr, Tijdstip_beurt, Duur_beurt_min, Naspoel_min,
Duur_incl_naspoel_min, Volume_per_beurt_mL``

Each run becomes one reading per measure, at its real local start time
(converted to UTC). The volume is the farm's figure per plant and includes the
rinse (``Naspoel``); the rinse minutes are kept separately so the two can be
told apart later. Not ingested:

- ``Beurt_nr`` and ``Duur_incl_naspoel_min``: they follow from the time order
  and from duration + rinse;
- the ``Per dag`` sheet: it is the per-day sum of ``Per beurt``.

One file per year, so an upload replaces only the calendar year(s) it covers.
Each irrigation program is one device.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, time

from wp6_data.blue.local_time import FARM_TZ
from wp6_data.shared.manual_ingest import (
    DecodedRow,
    ManualParseError,
    ManualSource,
    SkippedRow,
    bind,
    calendar_year_scope,
)
from wp6_data.shared.manual_ingest.parsing import read_xlsx_rows

# Categorical value written to blue's `readings.source` column.
SOURCE = "irrigation"

#: The workbook sheet with one row per watering run.
SHEET = "Per beurt"

#: Irrigation program label (``Programma``) → device key. The device's label
#: lives in blue metadata.yaml. A run of an unlisted program is skipped.
PROGRAM_MAP: dict[str, str] = {
    "6. SPoHF": "irrigation-spohf",
}

#: Sensor tags. Distinct from the fertigation log's ``volume_ml_per_plant`` /
#: ``duration_min``: the readings dedup key has no ``source``, and the two
#: datasets must not mix.
VOLUME_SENSOR = "irrigation_volume_ml"
DURATION_SENSOR = "irrigation_duration_min"
RINSE_SENSOR = "irrigation_rinse_min"

_PROGRAM, _DATE, _TIME = "programma", "datum", "tijdstip_beurt"

#: Numeric column (lower-case header) → sensor tag.
_MEASURES: dict[str, str] = {
    "volume_per_beurt_ml": VOLUME_SENSOR,
    "duur_beurt_min": DURATION_SENSOR,
    "naspoel_min": RINSE_SENSOR,
}

_REQUIRED_COLUMNS = (_PROGRAM, _DATE, _TIME, *_MEASURES)


class IrrigationLogParseError(ManualParseError):
    """The workbook is structurally unusable (no ``Per beurt`` sheet, missing column)."""


def _column_index(header: tuple) -> dict[str, int]:
    """Map lower-case column name → index; raise if a required column is missing."""
    found = {
        str(cell).strip().lower(): idx
        for idx, cell in enumerate(header)
        if cell is not None
    }
    missing = [c for c in _REQUIRED_COLUMNS if c not in found]
    if missing:
        raise IrrigationLogParseError(f"missing required column(s): {', '.join(missing)}")
    return found


def _coerce_date(cell: object) -> date | None:
    if isinstance(cell, datetime):
        return cell.date()
    if isinstance(cell, date):
        return cell
    if isinstance(cell, str):
        try:
            return date.fromisoformat(cell.strip()[:10])
        except ValueError:
            return None
    return None


def _coerce_time(cell: object) -> time | None:
    """``'07:50'`` (as the farm exports it), ``'07:50:00'``, or an Excel time cell."""
    if isinstance(cell, datetime):
        return cell.time()
    if isinstance(cell, time):
        return cell
    if isinstance(cell, str):
        try:
            return time.fromisoformat(cell.strip())
        except ValueError:
            return None
    return None


def _decode(file_bytes: bytes) -> Iterator[DecodedRow | SkippedRow]:
    rows = read_xlsx_rows(file_bytes, IrrigationLogParseError, sheet=SHEET)
    if not rows:
        raise IrrigationLogParseError(f"sheet {SHEET!r} is empty")
    cols = _column_index(rows[0])

    # start=2: the header is line 1, so indices match what an admin sees in Excel.
    for line_idx, row in enumerate(rows[1:], start=2):
        if all(c is None or (isinstance(c, str) and not c.strip()) for c in row):
            continue  # blank line — not a data row

        program = str(row[cols[_PROGRAM]] or "").strip()
        device = PROGRAM_MAP.get(program)
        if device is None:
            yield SkippedRow(line_idx, f"unknown irrigation program {program!r}")
            continue

        day = _coerce_date(row[cols[_DATE]])
        if day is None:
            yield SkippedRow(line_idx, "Datum is missing or not a date")
            continue
        start = _coerce_time(row[cols[_TIME]])
        if start is None:
            yield SkippedRow(
                line_idx, f"Tijdstip_beurt {row[cols[_TIME]]!r} is not a time (HH:MM)",
            )
            continue

        cells: list[tuple[str, float]] = []
        error: str | None = None
        for column, sensor in _MEASURES.items():
            raw = row[cols[column]]
            try:
                value = float(raw)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                error = f"{column}: {raw!r} is not a number"
                break
            if value < 0:
                error = f"{column}: {value} is negative"
                break
            cells.append((sensor, value))
        if error is not None:
            yield SkippedRow(line_idx, error)
            continue

        local = datetime.combine(day, start, tzinfo=FARM_TZ)
        yield DecodedRow(device_name=device, time=local.astimezone(UTC), cells=tuple(cells))


parse, validate = bind(SOURCE, _decode)

IRRIGATION = ManualSource(
    slug="irrigation",
    categorical_value=SOURCE,
    display_name="Irrigation log",
    file_suffix=".xlsx",
    accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    row_noun="watering runs",
    upload_hint=(
        "Upload a yearly irrigation .xlsx file; its 'Per beurt' sheet is read "
        "(one row per watering run). Replaces only that year."
    ),
    parse=parse,
    validate=validate,
    parse_error=IrrigationLogParseError,
    replace_scope=calendar_year_scope,
)
