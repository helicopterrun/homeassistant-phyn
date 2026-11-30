"""Import Phyn Plus hourly water usage into Home Assistant long-term statistics.

Phyn's cloud keeps per-hour gallons for each day (consumption details). Those
hours are imported as an external statistic ``phyn:<device>_water_usage`` with a
running ``sum``, which the Energy dashboard can use as a water source. Because
the numbers come from Phyn rather than from HA sampling the meter, hours when
HA was down are still filled in (as long as they're within yesterday/today).
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, tzinfo
from typing import TYPE_CHECKING, Any

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
)
from homeassistant.const import UnitOfVolume
from homeassistant.util import dt as dt_util, slugify

from ..const import DOMAIN, LOGGER

if TYPE_CHECKING:
    from .pp import PhynPlusDevice

# Phyn uploads usage with some delay; only import hours that ended at least
# this long ago so a partially-uploaded hour is never frozen into the sum.
SETTLE_TIME = timedelta(hours=2)


def statistic_id_for(device_id: str) -> str:
    return f"{DOMAIN}:{slugify(device_id)}_water_usage"


def device_timezone(device: PhynPlusDevice) -> tzinfo:
    """Timezone Phyn uses for the device's day/hour buckets."""
    name = device.summary_state.get("timezone") or device._device_state.get("timezone")
    if name:
        tz = dt_util.get_time_zone(name)
        if tz is not None:
            return tz
    return dt_util.get_default_time_zone()


def hourly_points(
    days: list[tuple[date, dict[str, Any]]], tz: tzinfo, now: datetime
) -> list[tuple[datetime, float]]:
    """Expand per-day hourly details into settled (utc_hour_start, gallons) points.

    Hours missing from ``details`` had no usage and count as 0.
    """
    points: dict[datetime, float] = {}
    for day, details in days:
        for hour in range(24):
            start = datetime.combine(day, time(hour), tzinfo=tz).astimezone(dt_util.UTC)
            if start + timedelta(hours=1) + SETTLE_TIME > now:
                continue
            if start in points:  # DST spring-forward maps two hours to one instant
                continue
            raw = details.get(str(hour), 0.0)
            points[start] = float(raw) if isinstance(raw, (int, float)) else 0.0
    return sorted(points.items())


def build_statistics(
    points: list[tuple[datetime, float]],
    last_start: datetime | None,
    last_sum: float,
) -> list[StatisticData]:
    """Turn hourly points into cumulative statistics after ``last_start``."""
    stats: list[StatisticData] = []
    running = last_sum
    for start, gallons in points:
        if last_start is not None and start <= last_start:
            continue
        running += gallons
        stats.append(StatisticData(start=start, state=gallons, sum=running))
    return stats


async def async_import_hourly_usage(device: PhynPlusDevice, now: datetime) -> None:
    """Import any newly settled hours for ``device``."""
    hass = device.coordinator.hass
    if "recorder" not in hass.config.components:
        return

    tz = device_timezone(device)
    today = now.astimezone(tz).date()
    yesterday = today - timedelta(days=1)
    days: list[tuple[date, dict[str, Any]]] = []
    for day, usage in ((yesterday, device.usage_yesterday), (today, device.usage_today)):
        if usage and isinstance(usage.get("details"), dict):
            days.append((day, usage["details"]))
    if not days:
        return

    statistic_id = statistic_id_for(device.id)
    last = await get_instance(hass).async_add_executor_job(
        get_last_statistics, hass, 1, statistic_id, True, {"sum"}
    )
    last_start: datetime | None = None
    last_sum = 0.0
    if last.get(statistic_id):
        row = last[statistic_id][0]
        start = row["start"]
        last_start = (
            dt_util.utc_from_timestamp(start) if isinstance(start, (int, float)) else start
        )
        last_sum = row.get("sum") or 0.0

    stats = build_statistics(hourly_points(days, tz, now), last_start, last_sum)
    if not stats:
        return

    metadata = StatisticMetaData(
        has_mean=False,
        has_sum=True,
        mean_type=StatisticMeanType.NONE,
        name=f"{device.device_name} Water usage (hourly from Phyn)",
        source=DOMAIN,
        statistic_id=statistic_id,
        unit_of_measurement=UnitOfVolume.GALLONS,
        unit_class="volume",
    )
    async_add_external_statistics(hass, metadata, stats)
    LOGGER.debug("Imported %d hourly usage rows into %s", len(stats), statistic_id)
