"""E2E: every pooled connection starts with the pool's session settings.

They are passed as libpq ``options`` at connect time, so a typo'd name or a
setting the server rejects would only show up against a real TimescaleDB.
"""

import pytest

from tests.e2e.conftest import TSDB_DSN
from wp6_data.db import close_pool, init_pool
from wp6_data.db.pool import SESSION_SETTINGS

pytestmark = pytest.mark.e2e


async def test_pooled_connections_carry_the_session_settings():
    pool = await init_pool(TSDB_DSN, min_size=1, max_size=1)
    try:
        async with pool.connection() as conn:
            for name, value in SESSION_SETTINGS.items():
                cur = await conn.execute("SELECT current_setting(%s)", (name,))
                assert (await cur.fetchone())[0] == value
    finally:
        await close_pool()
