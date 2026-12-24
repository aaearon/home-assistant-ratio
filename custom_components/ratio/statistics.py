"""External statistics importer for Ratio charge sessions.

Completed charge sessions are aggregated per hour on the
``ratio:energy_<serial>`` external statistic, with monotonically increasing
``sum`` (running cumulative Wh) and ``state`` set to the total energy for
that hour.

Uses ``async_add_external_statistics``; the recorder requires the source to
match the statistic_id domain prefix (``ratio``). This integration requires
HA 2025.11+: ``mean_type`` was added to the metadata in 2025.4 and
``unit_class`` in 2025.11.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, NamedTuple

from aioratio.models.history import Session
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util

if TYPE_CHECKING:
    from homeassistant.components.recorder.models.statistics import (  # noqa: F401
        StatisticData,
        StatisticMetaData,
    )

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

RECORDER_SYNC_TIMEOUT = 60
"""Seconds to wait for queued recorder writes; it does not write during startup."""


def _slugify_serial(serial: str) -> str:
    """Normalize a charger serial into a valid HA statistic_id slug.

    HA requires ``[a-z0-9_]+`` with no leading/trailing/double underscores.
    """
    slug = re.sub(r"[^a-z0-9]", "_", serial.lower())
    slug = re.sub(r"_+", "_", slug)
    return slug.strip("_")


def statistic_id_for(serial: str) -> str:
    """Return the external statistic_id for a charger serial."""
    return f"{DOMAIN}:energy_{_slugify_serial(serial)}"


def floor_hour_ts(ts: int) -> int:
    """Floor a UTC epoch-seconds timestamp to the start of its hour."""
    return int(ts) - int(ts) % 3600


def _floor_hour(ts: int) -> datetime:
    """Floor a UTC epoch-seconds timestamp to the start of its hour."""
    return datetime.fromtimestamp(floor_hour_ts(ts), tz=UTC)


def build_metadata(serial: str) -> StatisticMetaData:
    """Build the StatisticMetaData dict for one charger.

    ``StatisticMeanType`` is imported lazily for the same reason the recorder
    import in ``async_import_sessions`` is: pulling the recorder package in at
    module import time is heavy and breaks tests that do not load the recorder
    integration.

    ``has_mean`` is deliberately omitted. It is ``NotRequired`` from HA
    2025.11 -- this integration's minimum -- and the column is slated for
    removal, after which ``StatisticsMeta(**meta)`` would raise TypeError on
    it.
    """
    from homeassistant.components.recorder.models.statistics import StatisticMeanType

    return {
        "mean_type": StatisticMeanType.NONE,
        "has_sum": True,
        "name": f"Ratio Charger Energy {serial}",
        "source": DOMAIN,
        "statistic_id": statistic_id_for(serial),
        # EnergyConverter.UNIT_CLASS; lets the recorder convert Wh to the
        # unit the user has configured for energy.
        "unit_class": "energy",
        "unit_of_measurement": "Wh",
    }


def _hourly_energy(sessions: Iterable[Session]) -> dict[int, float]:
    """Sum the energy of ``sessions`` per begin hour (epoch seconds)."""
    hourly: dict[int, float] = {}
    for s in sessions:
        if s.begin is None or not s.begin.time:
            _LOGGER.debug("skipping session %s without begin time", s.session_id)
            continue
        hour = floor_hour_ts(int(s.begin.time))
        hourly[hour] = hourly.get(hour, 0.0) + float(s.total_charging_energy or 0)
    return hourly


def build_statistics(
    sessions: Iterable[Session],
    starting_total: float,
) -> tuple[list[StatisticData], float]:
    """Build StatisticData entries for ``sessions``.

    Sessions must already be in chronological (ascending begin) order.
    Returns ``(statistics, new_running_total)``.
    """
    # Aggregate sessions per hour — the recorder expects at most one row per
    # start interval per statistic_id.
    hourly = _hourly_energy(sessions)

    stats: list[StatisticData] = []
    running = float(starting_total)
    for hour in sorted(hourly):
        energy = hourly[hour]
        running += energy
        stats.append({"start": _floor_hour(hour), "state": energy, "sum": running})
    return stats, running


async def async_import_sessions(
    hass: HomeAssistant,
    serial: str,
    sessions: list[Session],
    starting_total: float,
) -> float:
    """Import ``sessions`` for ``serial`` as external statistics.

    Returns the updated running cumulative-Wh total so callers can persist it.
    """
    stats, new_total = build_statistics(sessions, starting_total)
    if not stats:
        return new_total
    metadata = build_metadata(serial)
    # Lazy import — pulling in the recorder package at module level is heavy
    # and breaks tests that don't load the recorder integration.
    from homeassistant.components.recorder.statistics import (
        async_add_external_statistics,
    )

    # async_add_external_statistics is a @callback that schedules a recorder job.
    async_add_external_statistics(hass, metadata, stats)
    _LOGGER.debug(
        "queued %d external statistic(s) for %s; new total=%.2f Wh",
        len(stats),
        serial,
        new_total,
    )
    return new_total


class HourRow(NamedTuple):
    """One hourly row of a charger's external statistic series, in Wh."""

    start_ts: int
    """Epoch seconds of the hour start."""

    state: float
    """Energy of that hour."""

    total: float
    """Cumulative ``sum``."""


def merge_rows(
    rows: list[HourRow],
    new: Iterable[Session],
    known: Iterable[Session],
    last_hour_ts: int,
    starting_total: float,
) -> list[HourRow]:
    """Merge ``new`` into ``rows`` and return every row from its first hour on.

    ``rows`` is the whole series, ascending. ``known`` are sessions imported
    earlier; they restore hours whose rows the recorder lost. ``last_hour_ts``
    is the last hour the store knows it wrote, and ``starting_total`` the total
    that includes ``known`` but not ``new``.
    """
    added = _hourly_energy(new)
    first = min(added)
    energy = {row.start_ts: row.state for row in rows if row.start_ts >= first}
    lost = {
        hour: wh
        for hour, wh in _hourly_energy(known).items()
        if first <= hour <= last_hour_ts and hour not in energy
    }

    before = [row for row in rows if row.start_ts < first]
    if before:
        total = before[-1].total
    elif rows:
        # Keep whatever offset the series starts with.
        total = rows[0].total - rows[0].state
        total -= sum(wh for hour, wh in lost.items() if hour < rows[0].start_ts)
    else:
        total = starting_total - sum(lost.values())
    total = max(total, 0.0)

    energy |= lost
    for hour, wh in added.items():
        # A row past the last known hour was written just before a crash lost
        # the bookkeeping, so its sessions are in ``new`` again: replace it.
        energy[hour] = wh + (energy.get(hour, 0.0) if hour <= last_hour_ts else 0.0)

    merged: list[HourRow] = []
    for hour in sorted(energy):
        total += energy[hour]
        merged.append(HourRow(hour, energy[hour], total))
    return merged


async def async_recorder_synced(hass: HomeAssistant) -> bool:
    """Wait for queued recorder writes; False if that takes too long."""
    from homeassistant.helpers.recorder import get_instance

    try:
        async with asyncio.timeout(RECORDER_SYNC_TIMEOUT):
            await get_instance(hass).async_block_till_done()
    except TimeoutError:
        return False
    return True


async def async_get_rows(hass: HomeAssistant, serial: str) -> list[HourRow]:
    """Return the whole hourly series of a charger, ascending."""
    from homeassistant.components.recorder.statistics import statistics_during_period
    from homeassistant.helpers.recorder import get_instance

    statistic_id = statistic_id_for(serial)
    # The explicit unit is this function's ``convert_units=False``: without it
    # the rows could come back in the user's display unit.
    result = await get_instance(hass).async_add_executor_job(
        statistics_during_period,
        hass,
        dt_util.utc_from_timestamp(0),
        None,
        {statistic_id},
        "hour",
        {"energy": "Wh"},
        {"state", "sum"},
    )
    return [
        HourRow(int(row["start"]), float(row.get("state") or 0.0), float(total))
        for row in result.get(statistic_id, [])
        if (total := row.get("sum")) is not None
    ]


@callback
def async_submit_rows(hass: HomeAssistant, serial: str, rows: list[HourRow]) -> None:
    """Queue ``rows`` as they are; submitting the same rows again is harmless."""
    from homeassistant.components.recorder.statistics import (
        async_add_external_statistics,
    )

    async_add_external_statistics(
        hass,
        build_metadata(serial),
        [
            {"start": _floor_hour(row.start_ts), "state": row.state, "sum": row.total}
            for row in rows
        ],
    )


class LastStatistic(NamedTuple):
    """The last recorded row of a charger's external statistic series."""

    start_ts: int
    """Epoch seconds of the row's hour start."""

    total: float
    """The row's cumulative ``sum``."""


async def async_get_last_sum(hass: HomeAssistant, serial: str) -> float | None:
    """Return the last recorded cumulative ``sum`` for a charger's statistic.

    Returns ``None`` when the statistic has no rows at all -- distinct from a
    series whose latest ``sum`` happens to be ``0.0``. Callers must not
    collapse the two: ``None`` means "no series exists", ``0.0`` means "a
    series exists and its latest cumulative total is zero".
    """
    last = await async_get_last_statistic(hass, serial)
    return None if last is None else last.total


async def async_get_last_statistic(
    hass: HomeAssistant, serial: str
) -> LastStatistic | None:
    """Return the last recorded row of a charger's statistic, or ``None``.

    ``None`` means "no series exists" -- never confuse it with a real
    ``sum`` of ``0.0``.
    """
    # Lazy import -- pulling in the recorder package at module level is heavy
    # and breaks tests that don't load the recorder integration. Matches the
    # deferred-import convention used by ``async_import_sessions`` above.
    # ``get_instance`` is imported from ``homeassistant.helpers.recorder``
    # (its defining module) rather than ``homeassistant.components.recorder``
    # -- the latter only re-exports it without declaring it in ``__all__``,
    # which mypy's strict no-implicit-reexport check rejects.
    from homeassistant.components.recorder.statistics import get_last_statistics
    from homeassistant.helpers.recorder import get_instance

    statistic_id = statistic_id_for(serial)
    # convert_units MUST be False: the integration writes raw Wh, and True
    # would silently return a display-unit-converted value as the baseline.
    result = await get_instance(hass).async_add_executor_job(
        get_last_statistics, hass, 1, statistic_id, False, {"sum"}
    )
    rows = result.get(statistic_id) if result else None
    if not rows:
        return None
    row = rows[0]
    last_sum = row.get("sum")
    start = row.get("start")
    if last_sum is None or start is None:
        return None
    # ``start`` is epoch seconds (the DB ``start_ts`` column), not a datetime.
    return LastStatistic(start_ts=int(start), total=float(last_sum))


# Re-export dt_util for tests.
__all__ = [
    "HourRow",
    "LastStatistic",
    "async_get_last_statistic",
    "async_get_last_sum",
    "async_get_rows",
    "async_import_sessions",
    "async_recorder_synced",
    "async_submit_rows",
    "build_metadata",
    "build_statistics",
    "floor_hour_ts",
    "merge_rows",
    "statistic_id_for",
    "dt_util",
]
