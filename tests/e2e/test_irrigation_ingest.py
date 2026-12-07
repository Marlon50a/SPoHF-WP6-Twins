"""E2E: the blue irrigation-log ingest against a real TSDB.

Runs the path the CLI and the upload card share (decoder → upload storage →
transactional apply) on the farm's real yearly files, committed as fixtures.
The behaviour unique to this source is the per-year replace: one file per
season, so uploading one year must leave the other in place.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import pytest_asyncio
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from tests.e2e.conftest import TSDB_DSN
from wp6_data.blue.irrigation_log import IRRIGATION, SOURCE, parse
from wp6_data.shared.blob import LocalBlobStore
from wp6_data.shared.manual_ingest import ManualIngestService
from wp6_data.shared.upload_storage import UploadStorage

pytestmark = pytest.mark.e2e

_FIXTURES = Path(__file__).parent.parent / "fixtures"
FILES = {2025: _FIXTURES / "irrigation_2025.xlsx", 2026: _FIXTURES / "irrigation_2026.xlsx"}


async def _purge(pool: AsyncConnectionPool) -> None:
    async with pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("DELETE FROM readings WHERE source = %s", (SOURCE,))
            await cur.execute("DELETE FROM manual_uploads WHERE source = %s", (IRRIGATION.slug,))
        await conn.commit()


@pytest_asyncio.fixture()
async def service(tmp_path):
    pool = AsyncConnectionPool(TSDB_DSN, min_size=1, max_size=2, open=False)
    await pool.open()
    await _purge(pool)
    storage = UploadStorage(store=LocalBlobStore(tmp_path), pool=pool)
    yield ManualIngestService(pool=pool, storage=storage, source=IRRIGATION)
    await _purge(pool)
    await pool.close()


async def _apply(service: ManualIngestService, year: int) -> None:
    report = await service.validate(FILES[year].read_bytes())
    await service.apply(report.file_hash, FILES[year].name)


async def _count_by_year(pool: AsyncConnectionPool) -> dict[int, int]:
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT EXTRACT(YEAR FROM time)::int AS y, COUNT(*) AS n "
            "FROM readings WHERE source = %s GROUP BY 1",
            (SOURCE,),
        )
        return {r["y"]: r["n"] for r in await cur.fetchall()}


def _expected(year: int) -> int:
    return len(parse(FILES[year].read_bytes()))


@pytest.mark.asyncio
async def test_yearly_files_accumulate_and_reingest_replaces_only_its_year(service) -> None:
    pool = service.pool
    await _apply(service, 2025)
    assert await _count_by_year(pool) == {2025: _expected(2025)}

    await _apply(service, 2026)
    both = {2025: _expected(2025), 2026: _expected(2026)}
    assert await _count_by_year(pool) == both

    # Re-uploading 2026 replaces its rows (no duplicates) and leaves 2025 alone.
    await _apply(service, 2026)
    assert await _count_by_year(pool) == both
