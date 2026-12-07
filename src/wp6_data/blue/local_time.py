"""The farm's wall-clock zone.

Manual files (insect counts, irrigation runs) carry naive local times at the
farm in the Netherlands. Parsers localise them DST-aware with this zone and
convert to UTC, so they share a time axis with the automated sensor data.
"""

from zoneinfo import ZoneInfo

FARM_TZ = ZoneInfo("Europe/Amsterdam")
