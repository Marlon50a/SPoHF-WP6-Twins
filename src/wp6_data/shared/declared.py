"""Show only the devices a twin's metadata declares.

A twin's data store can hold devices nobody declared: test rigs, a forecast feed
mixed into a sensor endpoint, rows filed under a raw hardware id. The metadata
YAML is the list of what the twin *has*, so a twin that opts in wraps its
provider in :class:`DeclaredDevicesOnly` and every shared view (status coverage,
explore, chart, the sensor API) sees declared devices only.

The rows are hidden, not deleted: declaring a device brings it back. And they
are not hidden silently: :meth:`DeclaredDevicesOnly.undeclared_devices` lists
what was left out, which the status page shows, so a newly added upstream
device that nobody declared yet is visible rather than lost.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import pandas as pd

from wp6_data.shared.aggregation import BUCKETED_COLUMNS

if TYPE_CHECKING:
    from wp6_data.shared.metadata import MetadataRegistry
    from wp6_data.shared.twin import SensorDataProvider

# The raw (unbucketed) shape is the bucketed one without its per-bucket extras.
_RAW_COLUMNS = BUCKETED_COLUMNS[:4]


class DeclaredDevicesOnly:
    """A :class:`SensorDataProvider` that drops devices the metadata does not declare.

    Anything not part of the protocol (a twin's own methods) passes through to
    the wrapped provider unchanged.
    """

    def __init__(self, inner: SensorDataProvider, metadata: MetadataRegistry) -> None:
        self._inner = inner
        self._metadata = metadata

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def _declared(self, device: str) -> bool:
        return self._metadata.is_declared(device)

    async def fetch_available_sensors(self) -> list[dict[str, Any]]:
        sensors = await self._inner.fetch_available_sensors()
        return [s for s in sensors if self._declared(s["device"])]

    async def fetch_daily_coverage(self) -> list[dict[str, Any]]:
        records = await self._inner.fetch_daily_coverage()
        return [r for r in records if self._declared(r["device"])]

    async def fetch_device_data(self) -> dict[str, dict]:
        devices = await self._inner.fetch_device_data()
        return {d: info for d, info in devices.items() if self._declared(d)}

    async def fetch_manual_metadata(self) -> dict[str, Any]:
        return await self._inner.fetch_manual_metadata()

    async def fetch_sync_metrics(self) -> list[dict[str, Any]]:
        return await self._inner.fetch_sync_metrics()

    async def fetch_data(
        self,
        sensor_tags: list[str] | None = None,
        device_names: list[str] | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = 500_000,
        *,
        bucket: timedelta | None = None,
        agg: str | None = None,
    ) -> pd.DataFrame:
        """Readings of declared devices only.

        The device filter is pushed down to the inner provider rather than
        applied to the result, so undeclared rows cannot use up ``limit``.
        Without ``device_names`` that means naming every declared device that
        has data.
        """
        if device_names is None:
            sensors = await self.fetch_available_sensors()
            device_names = sorted({s["device"] for s in sensors})
        else:
            device_names = [d for d in device_names if self._declared(d)]
        # Providers read an empty list as "no device filter", so answer it here.
        if not device_names:
            bucketed = bucket is not None and agg is not None
            return pd.DataFrame(columns=BUCKETED_COLUMNS if bucketed else _RAW_COLUMNS)
        return await self._inner.fetch_data(
            sensor_tags=sensor_tags,
            device_names=device_names,
            start=start,
            end=end,
            limit=limit,
            bucket=bucket,
            agg=agg,
        )

    async def undeclared_devices(self) -> dict[str, list[str]]:
        """Devices with data that the metadata does not declare, with their sensors."""
        undeclared: dict[str, set[str]] = {}
        for s in await self._inner.fetch_available_sensors():
            if not self._declared(s["device"]):
                undeclared.setdefault(s["device"], set()).add(s["sensor"])
        return {d: sorted(tags) for d, tags in sorted(undeclared.items())}
