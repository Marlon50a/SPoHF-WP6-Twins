"""Blue irrigation-log parser: the farm's yearly ``Per beurt`` workbook → readings."""

from collections import defaultdict
from datetime import UTC, date, datetime, time
from io import BytesIO
from pathlib import Path

import pytest
from openpyxl import Workbook

from wp6_data.blue.irrigation_log import (
    DURATION_SENSOR,
    IRRIGATION,
    PROGRAM_MAP,
    RINSE_SENSOR,
    SHEET,
    SOURCE,
    VOLUME_SENSOR,
    IrrigationLogParseError,
    parse,
    validate,
)
from wp6_data.blue.local_time import FARM_TZ
from wp6_data.shared.manual_ingest import calendar_year_scope
from wp6_data.shared.manual_ingest.parsing import read_xlsx_rows

FIXTURES = Path(__file__).parent / "fixtures"
REAL_FILES = {2025: FIXTURES / "irrigation_2025.xlsx", 2026: FIXTURES / "irrigation_2026.xlsx"}

HEADER = (
    "Programma", "Datum", "Beurt_nr", "Tijdstip_beurt", "Duur_beurt_min",
    "Naspoel_min", "Duur_incl_naspoel_min", "Volume_per_beurt_mL",
)
PROGRAM, DEVICE = next(iter(PROGRAM_MAP.items()))


def _xlsx(rows: list[tuple], header: tuple = HEADER, sheet: str = SHEET) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    ws.append(header)
    for row in rows:
        ws.append(row)
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _run(day: date, at: str, minutes: float = 5, rinse: float = 2, ml: float = 933.24) -> tuple:
    return (PROGRAM, datetime.combine(day, time()), 1, at, minutes, rinse, minutes + rinse, ml)


def _per_dag(path: Path) -> dict[date, float]:
    """The workbook's own daily totals (``Per dag``: Programma, Datum, mL/day, cumulative)."""
    rows = read_xlsx_rows(path.read_bytes(), IrrigationLogParseError, sheet="Per dag")
    return {r[1].date(): r[2] for r in rows[1:] if r[1] is not None}


# --- the real farm files -------------------------------------------------------

@pytest.mark.parametrize("year", sorted(REAL_FILES))
def test_real_file_parses_every_run(year: int) -> None:
    """Every run is kept; the 2025 file's stale sheet dimension doesn't hide its rows."""
    report = validate(REAL_FILES[year].read_bytes())
    runs = len(read_xlsx_rows(REAL_FILES[year].read_bytes(), IrrigationLogParseError, SHEET)) - 1
    assert report.skipped_rows == ()
    assert report.total_rows == report.valid_rows == runs
    assert report.emitted_row_count == runs * 3
    assert report.devices == (DEVICE,)
    assert set(report.sensors) == {VOLUME_SENSOR, DURATION_SENSOR, RINSE_SENSOR}
    assert {d.year for d in report.date_range} == {year}


@pytest.mark.parametrize("year", sorted(REAL_FILES))
def test_daily_volume_matches_the_per_dag_sheet(year: int) -> None:
    """Summing runs per local day reproduces the farm's own daily totals."""
    daily: dict[date, float] = defaultdict(float)
    for r in parse(REAL_FILES[year].read_bytes()):
        if r.sensor_tag == VOLUME_SENSOR:
            daily[r.time.astimezone(FARM_TZ).date()] += r.value
    expected = _per_dag(REAL_FILES[year])
    assert daily.keys() == expected.keys()
    for day, ml in expected.items():
        assert daily[day] == pytest.approx(ml)


# --- decoding ------------------------------------------------------------------

def test_local_start_time_becomes_utc_across_dst() -> None:
    readings = parse(_xlsx([_run(date(2026, 7, 1), "07:50"), _run(date(2026, 1, 15), "07:50")]))
    times = sorted({r.time for r in readings})
    assert times == [
        datetime(2026, 1, 15, 6, 50, tzinfo=UTC),  # CET, +01:00
        datetime(2026, 7, 1, 5, 50, tzinfo=UTC),  # CEST, +02:00
    ]


def test_run_emits_volume_duration_and_rinse() -> None:
    readings = parse(_xlsx([_run(date(2026, 5, 1), "12:50", minutes=6, rinse=2, ml=1066.56)]))
    values = {r.sensor_tag: r.value for r in readings}
    assert values == {VOLUME_SENSOR: 1066.56, DURATION_SENSOR: 6, RINSE_SENSOR: 2}
    assert {r.source for r in readings} == {SOURCE}
    assert {r.device_name for r in readings} == {DEVICE}


def test_excel_time_cell_is_accepted() -> None:
    row = list(_run(date(2026, 5, 1), "x"))
    row[3] = time(6, 12)
    readings = parse(_xlsx([tuple(row)]))
    assert {r.time for r in readings} == {datetime(2026, 5, 1, 4, 12, tzinfo=UTC)}


def test_headers_match_case_insensitively() -> None:
    header = tuple(h.upper() for h in HEADER)
    assert len(parse(_xlsx([_run(date(2026, 5, 1), "07:50")], header=header))) == 3


# --- row-level failures are skipped, structural ones raise ----------------------

@pytest.mark.parametrize(("column", "bad", "reason"), [
    (0, "7. Other", "unknown irrigation program"),
    (1, "not a date", "Datum"),
    (3, "25:99", "Tijdstip_beurt"),
    (7, "lots", "is not a number"),
    (5, None, "is not a number"),
    (4, -5, "negative"),
])
def test_bad_row_is_skipped_with_a_reason(column: int, bad: object, reason: str) -> None:
    row = list(_run(date(2026, 5, 1), "07:50"))
    row[column] = bad
    report = validate(_xlsx([tuple(row), _run(date(2026, 5, 2), "07:50")]))
    assert report.valid_rows == 1
    [skipped] = report.skipped_rows
    assert skipped.row_index == 2
    assert reason in skipped.reason


def test_blank_rows_are_not_counted() -> None:
    report = validate(_xlsx([_run(date(2026, 5, 1), "07:50"), (None,) * len(HEADER)]))
    assert report.total_rows == 1


def test_missing_sheet_raises() -> None:
    with pytest.raises(IrrigationLogParseError, match=SHEET):
        parse(_xlsx([], sheet="Sheet1"))


def test_missing_column_raises() -> None:
    header = tuple(h for h in HEADER if h != "Naspoel_min")
    with pytest.raises(IrrigationLogParseError, match="naspoel_min"):
        parse(_xlsx([], header=header))


def test_not_a_workbook_raises() -> None:
    with pytest.raises(IrrigationLogParseError):
        parse(b"date,volume\n")


def test_upload_replaces_only_its_year() -> None:
    assert IRRIGATION.replace_scope is calendar_year_scope
