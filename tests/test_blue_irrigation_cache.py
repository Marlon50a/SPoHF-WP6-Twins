"""The irrigation page's caches load once per miss, however many visitors wait.

The fused stream is a whole-history query; on a cold cache the page and the
simulator ask for it at the same time, and each copy of that query used to run
in full on the database at once.
"""

import asyncio

import pytest
from cachetools import TTLCache

from wp6_data.blue.routes import irrigation

VISITORS = 5


async def test_concurrent_visitors_share_one_whole_history_load(monkeypatch):
    monkeypatch.setattr(irrigation, "_fused_cache", TTLCache(maxsize=3, ttl=60))
    monkeypatch.setattr(irrigation, "_fill_locks", {})
    loaded = object()
    calls = 0
    release = asyncio.Event()

    async def slow_load_fused(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        await release.wait()
        return loaded

    monkeypatch.setattr(irrigation, "load_fused", slow_load_fused)

    visitors = [asyncio.create_task(irrigation.fused_moisture()) for _ in range(VISITORS)]
    await asyncio.sleep(0)  # every visitor is now waiting on the one load
    release.set()

    assert await asyncio.gather(*visitors) == [loaded] * VISITORS
    assert calls == 1


async def test_a_failed_load_is_not_cached(monkeypatch):
    monkeypatch.setattr(irrigation, "_fused_cache", TTLCache(maxsize=3, ttl=60))
    monkeypatch.setattr(irrigation, "_fill_locks", {})
    loaded = object()
    outcomes = iter([RuntimeError("database restarting"), loaded])

    async def flaky_load_fused(*_args, **_kwargs):
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(irrigation, "load_fused", flaky_load_fused)

    with pytest.raises(RuntimeError):
        await irrigation.fused_moisture()
    assert await irrigation.fused_moisture() is loaded
