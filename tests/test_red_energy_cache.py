"""/energy's daily frames are loaded in the background, not per visit.

The page reads every LetsGrow day there is; on prod that is a cold scan of
most of `readings` and took over a minute, past the ingress timeout. So the
frames are refreshed on a clock and the page serves the latest copy.
"""

import pandas as pd
import pytest

from wp6_data.red.routes import energy


def _daily(value: float) -> pd.DataFrame:
    return pd.DataFrame({"v": [value]}, index=pd.to_datetime(["2026-01-01"]))


@pytest.fixture(autouse=True)
def _empty_cache():
    energy._latest.clear()
    yield
    energy._latest.clear()


def _stub_sources(monkeypatch, *loaders):
    monkeypatch.setattr(
        energy, "_SOURCES", tuple((f"source {i}", fn) for i, fn in enumerate(loaders)),
    )


async def test_page_data_is_loaded_once_then_served_from_memory(monkeypatch):
    calls = 0

    async def load():
        nonlocal calls
        calls += 1
        return _daily(1.0)

    _stub_sources(monkeypatch, load)

    first = await energy._current()
    second = await energy._current()

    assert calls == 1
    assert first["source 0"].daily is second["source 0"].daily


async def test_a_failed_refresh_keeps_the_last_good_frame(monkeypatch):
    good = _daily(1.0)
    outcomes = [good, RuntimeError("tsdb down")]

    async def load():
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    _stub_sources(monkeypatch, load)

    assert await energy._refresh() is True
    assert await energy._refresh() is False
    assert energy._latest["source 0"].daily is good


async def test_a_source_that_never_loaded_reports_why(monkeypatch):
    async def load():
        raise RuntimeError("tsdb down")

    _stub_sources(monkeypatch, load)

    latest = await energy._current()

    assert latest["source 0"].daily is None
    assert "could not load" in latest["source 0"].note
