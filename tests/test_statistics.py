"""Tests for the external statistics importer."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

from aioratio.models.history import Session, TimeData
from homeassistant.components.recorder.models.statistics import (
    StatisticData,
    StatisticMeanType,
)

from custom_components.ratio.statistics import (
    HourRow,
    async_get_last_statistic,
    async_get_last_sum,
    build_metadata,
    build_statistics,
    merge_rows,
    statistic_id_for,
)


def _sd(sd: StatisticData) -> dict[str, Any]:
    """Cast a ``StatisticData`` TypedDict to ``dict[str, Any]`` for indexing.

    Pyright marks every key in HA's ``StatisticData`` as ``NotRequired``,
    so direct indexing trips ``reportTypedDictNotRequiredAccess``. This
    helper centralizes the boundary cast.
    """
    return cast(dict[str, Any], sd)


def _session(sid: str, begin_ts: int, energy: int) -> Session:
    return Session(
        session_id=sid,
        charger_serial_number="SER",
        total_charging_energy=energy,
        begin=TimeData(time=begin_ts),
        end=TimeData(time=begin_ts + 600),
    )


def test_metadata_is_consistent() -> None:
    meta = build_metadata("ABC123")
    assert meta["statistic_id"] == "ratio:energy_abc123"
    assert meta["source"] == "ratio"
    assert meta["unit_of_measurement"] == "Wh"
    assert meta["has_sum"] is True
    # mean_type landed in HA 2025.4; unit_class in HA 2025.11.
    assert meta["mean_type"] is StatisticMeanType.NONE
    assert meta["unit_class"] == "energy"
    assert meta["name"] == "Ratio Charger Energy ABC123"
    assert statistic_id_for("ABC123") == "ratio:energy_abc123"


def test_metadata_omits_deprecated_has_mean() -> None:
    """``has_mean`` must not be present in the metadata payload.

    ``StatisticsMeta.from_meta`` does an unfiltered ``StatisticsMeta(**meta)``
    kwargs unpack, so once HA drops the ``has_mean`` column, sending that key
    would raise ``TypeError`` and silently prevent the statistic from being
    created.
    """
    assert "has_mean" not in build_metadata("ABC123")


def test_statistic_id_slugifies_serial() -> None:
    assert statistic_id_for("ABC-123") == "ratio:energy_abc_123"
    assert statistic_id_for("abc123") == "ratio:energy_abc123"
    assert statistic_id_for("EVB--X") == "ratio:energy_evb_x"


# ---------------------------------------------------------------------------
# BC lock-in: ``statistic_id_for`` and the underlying ``_slugify_serial``
# regex form the durable identity of every user's external energy statistic
# series. Any change to the slugification rule will orphan years of historical
# statistics for everyone with the integration installed.
#
# These are pinned regression tests. **Do not** "clean up" or relax the
# assertions — if you genuinely need a different slug shape, you must instead
# add a forward-only migration that re-keys existing recorder rows.
# ---------------------------------------------------------------------------


def test_slug_stability_lowercase_alnum_passthrough() -> None:
    assert statistic_id_for("abc123") == "ratio:energy_abc123"
    assert statistic_id_for("zz9999") == "ratio:energy_zz9999"


def test_slug_stability_uppercase_lowercased() -> None:
    assert statistic_id_for("ABC123") == "ratio:energy_abc123"


def test_slug_stability_non_alnum_replaced_with_underscore() -> None:
    assert statistic_id_for("AB-C_123") == "ratio:energy_ab_c_123"
    assert statistic_id_for("AB.C/123") == "ratio:energy_ab_c_123"
    assert statistic_id_for("AB C 123") == "ratio:energy_ab_c_123"


def test_slug_stability_collapses_runs_of_underscores() -> None:
    assert statistic_id_for("AB---CD") == "ratio:energy_ab_cd"
    assert statistic_id_for("AB__CD") == "ratio:energy_ab_cd"
    assert statistic_id_for("AB...CD") == "ratio:energy_ab_cd"


def test_slug_stability_strips_leading_and_trailing_underscores() -> None:
    assert statistic_id_for("--AB--CD--") == "ratio:energy_ab_cd"
    assert statistic_id_for("_abc_") == "ratio:energy_abc"


def test_slug_stability_real_world_serial_formats() -> None:
    """Pinned outputs for plausible Ratio serial-number shapes."""
    # No structural insight into Ratio's serial format is publicly known, so
    # these cover the categories most likely to appear in the wild.
    assert statistic_id_for("RTO-2024-0001") == "ratio:energy_rto_2024_0001"
    assert statistic_id_for("CPC1234567890") == "ratio:energy_cpc1234567890"
    assert statistic_id_for("R-X1") == "ratio:energy_r_x1"


def test_build_statistics_monotonic_sum_and_hour_floor() -> None:
    # Pick timestamps inside two different hours.
    # 2024-01-01 12:34:56 UTC = 1704112496
    t1 = 1704112496
    # 2024-01-01 13:05:00 UTC = 1704114300
    t2 = 1704114300
    sessions = [_session("a", t1, 1500), _session("b", t2, 2500)]

    stats, total = build_statistics(sessions, starting_total=1000.0)

    assert total == 1000.0 + 1500.0 + 2500.0
    assert len(stats) == 2

    # Hours should be floored.
    assert _sd(stats[0])["start"] == datetime(2024, 1, 1, 12, 0, tzinfo=UTC)
    assert _sd(stats[1])["start"] == datetime(2024, 1, 1, 13, 0, tzinfo=UTC)

    assert _sd(stats[0])["state"] == 1500.0
    assert _sd(stats[1])["state"] == 2500.0
    assert _sd(stats[0])["sum"] == 2500.0
    assert _sd(stats[1])["sum"] == 5000.0
    # Sums must be monotonic.
    assert _sd(stats[1])["sum"] >= _sd(stats[0])["sum"]


def test_build_statistics_skips_sessions_without_begin() -> None:
    bad = Session(
        session_id="x",
        charger_serial_number="SER",
        total_charging_energy=500,
        begin=None,
        end=None,
    )
    good = _session("g", 1704112496, 1000)
    stats, total = build_statistics([bad, good], starting_total=0.0)
    assert len(stats) == 1
    assert total == 1000.0
    assert _sd(stats[0])["state"] == 1000.0


def test_build_statistics_empty_returns_empty() -> None:
    stats, total = build_statistics([], starting_total=42.0)
    assert stats == []
    assert total == 42.0


# ---------------------------------------------------------------------------
# async_get_last_sum
# ---------------------------------------------------------------------------


def _mock_hass_for_recorder(executor_result: Any) -> MagicMock:
    """Build a mock ``hass`` wired so ``get_instance(hass).async_add_executor_job``
    actually invokes the passed callable with its args, so tests can assert on
    the exact arguments the callable was invoked with.
    """
    instance = MagicMock()

    async def _run_job(func: Any, *args: Any) -> Any:
        return func(*args)

    instance.async_add_executor_job = AsyncMock(side_effect=_run_job)
    return instance


async def test_async_get_last_sum_returns_none_for_unknown_statistic() -> None:
    hass = MagicMock()
    recorder_instance = _mock_hass_for_recorder(None)
    with (
        patch(
            "homeassistant.helpers.recorder.get_instance",
            return_value=recorder_instance,
        ),
        patch(
            "homeassistant.components.recorder.statistics.get_last_statistics",
            return_value={},
        ),
    ):
        result = await async_get_last_sum(hass, "UNKNOWN01")
    assert result is None


async def test_async_get_last_sum_returns_raw_sum_for_seeded_statistic() -> None:
    hass = MagicMock()
    recorder_instance = _mock_hass_for_recorder(None)
    statistic_id = statistic_id_for("SEEDED01")
    with (
        patch(
            "homeassistant.helpers.recorder.get_instance",
            return_value=recorder_instance,
        ),
        patch(
            "homeassistant.components.recorder.statistics.get_last_statistics",
            return_value={statistic_id: [{"start": 1_700_000_000.0, "sum": 4321.5}]},
        ),
    ):
        result = await async_get_last_sum(hass, "SEEDED01")
    assert result == 4321.5


async def test_async_get_last_sum_uses_convert_units_false() -> None:
    """``convert_units`` MUST be ``False`` -- ``True`` would silently return a
    display-unit-converted value instead of the raw Wh baseline."""
    hass = MagicMock()
    recorder_instance = _mock_hass_for_recorder(None)
    statistic_id = statistic_id_for("CONV01")
    with (
        patch(
            "homeassistant.helpers.recorder.get_instance",
            return_value=recorder_instance,
        ),
        patch(
            "homeassistant.components.recorder.statistics.get_last_statistics",
            return_value={statistic_id: [{"start": 1_700_000_000.0, "sum": 1.0}]},
        ) as mock_get_last_statistics,
    ):
        await async_get_last_sum(hass, "CONV01")

    mock_get_last_statistics.assert_called_once_with(
        hass, 1, statistic_id, False, {"sum"}
    )


async def test_async_get_last_statistic_returns_hour_start_as_epoch_seconds() -> None:
    """The recorder returns ``start`` as epoch seconds (the DB ``start_ts``
    column), not a datetime -- the caller relies on that to place the cursor.
    """
    hass = MagicMock()
    recorder_instance = _mock_hass_for_recorder(None)
    statistic_id = statistic_id_for("STARTTS01")
    with (
        patch(
            "homeassistant.helpers.recorder.get_instance",
            return_value=recorder_instance,
        ),
        patch(
            "homeassistant.components.recorder.statistics.get_last_statistics",
            return_value={statistic_id: [{"start": 1_700_000_000.0, "sum": 42.0}]},
        ),
    ):
        result = await async_get_last_statistic(hass, "STARTTS01")

    assert result is not None
    assert result.start_ts == 1_700_000_000
    assert result.total == 42.0


async def test_async_get_last_statistic_returns_none_for_unknown_statistic() -> None:
    hass = MagicMock()
    recorder_instance = _mock_hass_for_recorder(None)
    with (
        patch(
            "homeassistant.helpers.recorder.get_instance",
            return_value=recorder_instance,
        ),
        patch(
            "homeassistant.components.recorder.statistics.get_last_statistics",
            return_value={},
        ),
    ):
        assert await async_get_last_statistic(hass, "UNKNOWN02") is None


def test_merge_rows_keeps_the_offset_a_series_starts_with() -> None:
    """A series may start above zero, e.g. after the user cleared older rows."""
    h1, h2, h3 = 3600 * 480_000, 3600 * 480_001, 3600 * 480_002
    rows = [HourRow(h2, 1000.0, 11_000.0), HourRow(h3, 500.0, 11_500.0)]
    assert merge_rows(rows, [_session("late", h1, 300)], [], h3, 11_500.0) == [
        HourRow(h1, 300.0, 10_300.0),
        HourRow(h2, 1000.0, 11_300.0),
        HourRow(h3, 500.0, 11_800.0),
    ]


def test_merge_rows_leaves_earlier_rows_out() -> None:
    h1, h2, h3 = 3600 * 480_000, 3600 * 480_001, 3600 * 480_002
    rows = [HourRow(h1, 1000.0, 1000.0), HourRow(h3, 500.0, 1500.0)]
    assert merge_rows(rows, [_session("late", h2, 300)], [], h3, 1500.0) == [
        HourRow(h2, 300.0, 1300.0),
        HourRow(h3, 500.0, 1800.0),
    ]
