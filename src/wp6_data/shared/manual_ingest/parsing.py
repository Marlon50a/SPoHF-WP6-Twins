"""Shared parser scaffold.

Every manual source parses bytes the same way once the format is decoded:
collect one ``DecodedRow`` (or ``SkippedRow``) per source row, mean-bucket
``(device, time, sensor)`` so duplicate timestamps collapse deterministically,
then assemble a ``ValidationReport``. Only the *decoding* — Excel via
openpyxl, CSV with timezone conversion, … — is source-specific.

A source therefore supplies a single ``decode`` generator. ``bind`` turns it
into the ``parse`` / ``validate`` pair the ``ManualSource`` descriptor needs,
so per-source code is just "decode bytes → yield rows".
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date, datetime
from io import BytesIO
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from wp6_data.shared.manual_ingest.types import (
    ManualParseError,
    Reading,
    SkippedRow,
    ValidationReport,
)


@dataclass(frozen=True)
class DecodedRow:
    """One successfully-decoded source row, before aggregation.

    ``cells`` is the row's ``(sensor_tag, value)`` pairs; empty cells are
    simply omitted by the decoder (so an all-empty optional column emits no
    reading). The decoder is responsible for the source-specific timestamp
    (date defaulting, timezone conversion, …).
    """

    device_name: str
    time: datetime
    cells: tuple[tuple[str, float], ...]


def read_xlsx_rows(
    file_bytes: bytes, error: type[ManualParseError], sheet: str | None = None,
) -> list[tuple]:
    """All rows of one worksheet (*sheet* by name, else the active one).

    Read-only mode, so a workbook whose other parts are broken (e.g. a dangling
    drawing reference) still opens. ``reset_dimensions`` because some exports
    declare a stale ``<dimension ref="A1"/>``, which read-only mode trusts and
    would yield only the first cell. Without the declared width, rows end at
    their last stored cell, so every row is padded with ``None`` to the widest
    row (a trailing blank cell stays addressable). Structural failures raise
    *error*, the source's own ``parse_error``, so the upload page renders a
    rejection.
    """
    try:
        wb = load_workbook(BytesIO(file_bytes), read_only=True, data_only=True)
    except (BadZipFile, InvalidFileException, KeyError, OSError) as exc:
        raise error(f"not a readable .xlsx file ({exc})") from exc
    try:
        if sheet is None:
            ws = wb.active
        elif sheet in wb.sheetnames:
            ws = wb[sheet]
        else:
            raise error(f"sheet {sheet!r} not found (sheets: {', '.join(wb.sheetnames)})")
        ws.reset_dimensions()
        rows = list(ws.iter_rows(values_only=True))
    finally:
        wb.close()
    width = max((len(r) for r in rows), default=0)
    return [r + (None,) * (width - len(r)) for r in rows]


# A decoder yields exactly one item per *data* row (DecodedRow for a good
# row, SkippedRow for a row-level failure); it raises ManualParseError for a
# structural failure (wrong header/sheet) before yielding. Blank/filler lines
# are dropped by the decoder without yielding, so they don't count as rows.
Decoder = Callable[[bytes], Iterator[DecodedRow | SkippedRow]]


def aggregate(
    categorical_value: str, decode: Decoder, file_bytes: bytes,
) -> tuple[list[Reading], list[SkippedRow], int]:
    """Run ``decode`` and mean-bucket its rows into ``Reading``s.

    ``total`` counts every source row (decoded or skipped) — identical
    semantics to the pre-extraction per-parser ``total_rows``.
    """
    buckets: dict[tuple[str, datetime, str], list[float]] = defaultdict(list)
    skipped: list[SkippedRow] = []
    total = 0
    for item in decode(file_bytes):
        total += 1
        if isinstance(item, SkippedRow):
            skipped.append(item)
            continue
        for sensor_tag, value in item.cells:
            buckets[(item.device_name, item.time, sensor_tag)].append(value)

    # Exact-duplicate (device, time, sensor) rows are mean-bucketed: the
    # file's duplicates are exact-value duplicates so the mean preserves the
    # value (a sum would double it), and it satisfies the unique dedup index.
    readings = [
        Reading(
            source=categorical_value,
            device_name=device,
            sensor_tag=sensor,
            time=ts,
            value=sum(values) / len(values),
        )
        for (device, ts, sensor), values in buckets.items()
    ]
    return readings, skipped, total


def build_report(
    file_bytes: bytes,
    readings: list[Reading],
    skipped: list[SkippedRow],
    total: int,
) -> ValidationReport:
    """Assemble the ``ValidationReport`` (identical across all sources)."""
    devices = tuple(sorted({r.device_name for r in readings}))
    sensors = tuple(sorted({r.sensor_tag for r in readings}))
    if readings:
        dates = sorted({r.time.date() for r in readings})
        date_range: tuple[date, date] | None = (dates[0], dates[-1])
    else:
        date_range = None
    return ValidationReport(
        file_hash=hashlib.sha256(file_bytes).hexdigest(),
        file_size=len(file_bytes),
        total_rows=total,
        valid_rows=total - len(skipped),
        emitted_row_count=len(readings),
        skipped_rows=tuple(skipped),
        devices=devices,
        sensors=sensors,
        date_range=date_range,
    )


def bind(
    categorical_value: str, decode: Decoder,
) -> tuple[Callable[[bytes], list[Reading]], Callable[[bytes], ValidationReport]]:
    """Build the ``(parse, validate)`` pair for a source from its decoder."""

    def parse(file_bytes: bytes) -> list[Reading]:
        readings, _, _ = aggregate(categorical_value, decode, file_bytes)
        return readings

    def validate(file_bytes: bytes) -> ValidationReport:
        readings, skipped, total = aggregate(
            categorical_value, decode, file_bytes,
        )
        return build_report(file_bytes, readings, skipped, total)

    return parse, validate
