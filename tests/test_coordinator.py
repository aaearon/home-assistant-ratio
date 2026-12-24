"""Tests for the Ratio coordinator data shape."""

from __future__ import annotations

import logging
from collections.abc import Generator
from contextlib import nullcontext
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aioratio.models import (
    ChargerOverview,
    CpmsConfig,
    InstallerOcppSettings,
    SolarSettings,
    UserSettings,
    Vehicle,
)
from aioratio.models.diagnostics import BackendStatus, ChargerDiagnostics
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ratio.const import DOMAIN, POST_WRITE_SETTLE_SECONDS
from custom_components.ratio.coordinator import (
    CHARGE_COMMAND_PENDING_SECONDS,
    RatioCoordinator,
    RatioData,
)


def _stub_new_methods(client: MagicMock) -> None:
    """Add the new async methods to an existing test client mock."""
    client.diagnostics = AsyncMock(return_value=ChargerDiagnostics())
    client.ocpp_settings = AsyncMock(return_value=InstallerOcppSettings())
    client.cpms_options = AsyncMock(return_value=[])


def _overview(serial: str) -> ChargerOverview:
    return ChargerOverview.from_dict({"serialNumber": serial})


def _make_entry(hass: HomeAssistant, entry_id: str = "test_entry") -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"email": "user@example.com", "password": "hunter2"},
        entry_id=entry_id,
    )
    entry.add_to_hass(hass)
    entry._async_set_state(hass, ConfigEntryState.SETUP_IN_PROGRESS, None)
    return entry


@pytest.mark.asyncio
async def test_update_populates_chargers_settings_and_vehicles(
    hass: HomeAssistant,
) -> None:
    client = MagicMock()
    _stub_new_methods(client)
    client.chargers_overview = AsyncMock(return_value=[_overview("ABC123")])
    client.user_settings = AsyncMock(return_value=UserSettings())
    client.solar_settings = AsyncMock(return_value=SolarSettings())
    client.vehicles = AsyncMock(
        return_value=[Vehicle(vehicle_id="v1", vehicle_name="Car")]
    )

    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_config_entry_first_refresh()

    assert isinstance(coord.data, RatioData)
    assert "ABC123" in coord.data.chargers
    assert "ABC123" in coord.data.user_settings
    assert "ABC123" in coord.data.solar_settings
    assert len(coord.data.vehicles) == 1
    assert coord.data.vehicles[0].vehicle_id == "v1"


@pytest.mark.asyncio
async def test_update_keeps_last_known_solar_on_per_charger_failure(
    hass: HomeAssistant,
) -> None:
    client = MagicMock()
    _stub_new_methods(client)
    client.chargers_overview = AsyncMock(return_value=[_overview("ABC123")])
    from aioratio.exceptions import RatioApiError

    client.user_settings = AsyncMock(return_value=UserSettings())
    client.solar_settings = AsyncMock(return_value=SolarSettings())
    client.vehicles = AsyncMock(return_value=[])
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_config_entry_first_refresh()
    cached = coord.data.solar_settings["ABC123"]

    # Second cycle: solar call fails — coordinator keeps the prior value.
    client.solar_settings = AsyncMock(side_effect=RatioApiError("boom"))
    await coord.async_refresh()
    assert coord.last_update_success is True
    assert coord.data.solar_settings["ABC123"] is cached


@pytest.mark.asyncio
async def test_update_keeps_last_known_settings_on_per_charger_failure(
    hass: HomeAssistant,
) -> None:
    client = MagicMock()
    _stub_new_methods(client)
    client.chargers_overview = AsyncMock(return_value=[_overview("ABC123")])
    from aioratio.exceptions import RatioApiError

    # First cycle succeeds.
    client.user_settings = AsyncMock(return_value=UserSettings())
    client.solar_settings = AsyncMock(return_value=SolarSettings())
    client.vehicles = AsyncMock(return_value=[])
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_config_entry_first_refresh()
    cached = coord.data.user_settings["ABC123"]

    # Second cycle: settings call fails — coordinator keeps the prior value.
    client.user_settings = AsyncMock(side_effect=RatioApiError("boom"))
    await coord.async_refresh()
    assert coord.last_update_success is True
    assert coord.data.user_settings["ABC123"] is cached


@pytest.mark.asyncio
async def test_preferred_vehicle_persists_across_reload(
    hass: HomeAssistant,
) -> None:
    """preferred_vehicle should round-trip through the HA Store."""
    client = MagicMock()
    _stub_new_methods(client)
    entry = _make_entry(hass, entry_id="persist_entry")

    # First "session": set preference and save.
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_load_preferences()
    assert coord.preferred_vehicle == {}
    coord.preferred_vehicle["ABC123"] = "v42"
    await coord.async_save_preferences()

    # Simulate reload — fresh coordinator instance, same entry_id, same hass.
    coord2 = RatioCoordinator(hass, client, entry)
    await coord2.async_load_preferences()
    assert coord2.preferred_vehicle == {"ABC123": "v42"}


@pytest.mark.asyncio
async def test_update_raises_config_entry_auth_failed_on_auth_error(
    hass: HomeAssistant,
) -> None:
    """Auth error during chargers_overview should raise ConfigEntryAuthFailed."""
    from aioratio.exceptions import RatioAuthError
    from homeassistant.exceptions import ConfigEntryAuthFailed

    client = MagicMock()
    _stub_new_methods(client)
    client.chargers_overview = AsyncMock(side_effect=RatioAuthError("expired token"))
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)

    with pytest.raises(ConfigEntryAuthFailed):
        await coord._async_update_data()


@pytest.mark.asyncio
async def test_update_raises_update_failed_on_connection_error(
    hass: HomeAssistant,
) -> None:
    """Connection error during chargers_overview should raise UpdateFailed."""
    from aioratio.exceptions import RatioConnectionError
    from homeassistant.helpers.update_coordinator import UpdateFailed

    client = MagicMock()
    _stub_new_methods(client)
    client.chargers_overview = AsyncMock(side_effect=RatioConnectionError("timeout"))
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)

    with pytest.raises(UpdateFailed):
        await coord._async_update_data()


@pytest.mark.asyncio
async def test_update_raises_update_failed_on_rate_limit(
    hass: HomeAssistant,
) -> None:
    """Rate limit during chargers_overview should raise UpdateFailed."""
    from aioratio.exceptions import RatioRateLimitError
    from homeassistant.helpers.update_coordinator import UpdateFailed

    client = MagicMock()
    _stub_new_methods(client)
    client.chargers_overview = AsyncMock(side_effect=RatioRateLimitError("429"))
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)

    with pytest.raises(UpdateFailed, match="rate limited"):
        await coord._async_update_data()


@pytest.mark.asyncio
async def test_update_raises_update_failed_on_api_error(
    hass: HomeAssistant,
) -> None:
    """API error during chargers_overview should raise UpdateFailed."""
    from aioratio.exceptions import RatioApiError
    from homeassistant.helpers.update_coordinator import UpdateFailed

    client = MagicMock()
    _stub_new_methods(client)
    client.chargers_overview = AsyncMock(side_effect=RatioApiError("500"))
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)

    with pytest.raises(UpdateFailed):
        await coord._async_update_data()


@pytest.mark.asyncio
async def test_request_command_rate_limit_error(
    hass: HomeAssistant,
) -> None:
    """request_command should raise HomeAssistantError on RatioRateLimitError."""
    from aioratio.exceptions import RatioRateLimitError
    from homeassistant.exceptions import HomeAssistantError

    client = MagicMock()
    _stub_new_methods(client)
    client.chargers_overview = AsyncMock(return_value=[])
    client.user_settings = AsyncMock(return_value=None)
    client.solar_settings = AsyncMock(return_value=None)
    client.vehicles = AsyncMock(return_value=[])

    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_config_entry_first_refresh()

    failing_fn = AsyncMock(side_effect=RatioRateLimitError("429"))

    with pytest.raises(HomeAssistantError):
        await coord.request_command(failing_fn, "SN001")


@pytest.mark.asyncio
async def test_request_command_connection_error(
    hass: HomeAssistant,
) -> None:
    """request_command should raise HomeAssistantError on RatioConnectionError."""
    from aioratio.exceptions import RatioConnectionError
    from homeassistant.exceptions import HomeAssistantError

    client = MagicMock()
    _stub_new_methods(client)
    client.chargers_overview = AsyncMock(return_value=[])
    client.user_settings = AsyncMock(return_value=None)
    client.solar_settings = AsyncMock(return_value=None)
    client.vehicles = AsyncMock(return_value=[])

    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_config_entry_first_refresh()

    failing_fn = AsyncMock(side_effect=RatioConnectionError("timeout"))

    with pytest.raises(HomeAssistantError):
        await coord.request_command(failing_fn, "SN001")


@pytest.mark.asyncio
async def test_request_command_api_error(
    hass: HomeAssistant,
) -> None:
    """request_command should raise HomeAssistantError on RatioApiError."""
    from aioratio.exceptions import RatioApiError
    from homeassistant.exceptions import HomeAssistantError

    client = MagicMock()
    _stub_new_methods(client)
    client.chargers_overview = AsyncMock(return_value=[])
    client.user_settings = AsyncMock(return_value=None)
    client.solar_settings = AsyncMock(return_value=None)
    client.vehicles = AsyncMock(return_value=[])

    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_config_entry_first_refresh()

    failing_fn = AsyncMock(side_effect=RatioApiError("server error"))

    with pytest.raises(HomeAssistantError):
        await coord.request_command(failing_fn, "SN001")


@pytest.mark.asyncio
async def test_update_keeps_last_known_vehicles_on_failure(
    hass: HomeAssistant,
) -> None:
    """Vehicles should be preserved from previous cycle on failure."""
    from aioratio.exceptions import RatioApiError

    client = MagicMock()
    _stub_new_methods(client)
    client.chargers_overview = AsyncMock(return_value=[_overview("ABC123")])
    client.user_settings = AsyncMock(return_value=None)
    client.solar_settings = AsyncMock(return_value=None)
    client.vehicles = AsyncMock(
        return_value=[Vehicle(vehicle_id="v1", vehicle_name="Car")]
    )

    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_config_entry_first_refresh()
    assert len(coord.data.vehicles) == 1

    # Second cycle: vehicles call fails
    client.vehicles = AsyncMock(side_effect=RatioApiError("boom"))
    await coord.async_refresh()
    assert coord.last_update_success is True
    assert len(coord.data.vehicles) == 1
    assert coord.data.vehicles[0].vehicle_id == "v1"


def _make_full_client(serial: str = "ABC123") -> MagicMock:
    """Build a mock client with all new methods stubbed."""
    client = MagicMock()
    client.chargers_overview = AsyncMock(return_value=[_overview(serial)])
    client.user_settings = AsyncMock(return_value=UserSettings())
    client.solar_settings = AsyncMock(return_value=SolarSettings())
    client.vehicles = AsyncMock(return_value=[])
    client.diagnostics = AsyncMock(
        return_value=ChargerDiagnostics(backend_status=BackendStatus(connected=True))
    )
    client.ocpp_settings = AsyncMock(return_value=InstallerOcppSettings(enabled=True))
    client.cpms_options = AsyncMock(
        return_value=[CpmsConfig(central_system="Op", url="ws://op.com")]
    )
    client.set_user_settings = AsyncMock()
    return client


@pytest.mark.asyncio
async def test_update_populates_diagnostics(hass: HomeAssistant) -> None:
    client = _make_full_client()
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_config_entry_first_refresh()

    assert "ABC123" in coord.data.diagnostics
    diag = coord.data.diagnostics["ABC123"]
    assert isinstance(diag, ChargerDiagnostics)
    assert diag.backend_status is not None
    assert diag.backend_status.connected is True


@pytest.mark.asyncio
async def test_update_populates_ocpp_settings(hass: HomeAssistant) -> None:
    client = _make_full_client()
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_config_entry_first_refresh()

    assert "ABC123" in coord.data.ocpp_settings
    settings = coord.data.ocpp_settings["ABC123"]
    assert isinstance(settings, InstallerOcppSettings)
    assert settings.enabled is True


@pytest.mark.asyncio
async def test_update_preserves_diagnostics_on_failure(hass: HomeAssistant) -> None:
    """Diagnostics should be preserved from previous cycle on failure."""
    from aioratio.exceptions import RatioApiError

    client = _make_full_client()
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_config_entry_first_refresh()
    cached = coord.data.diagnostics["ABC123"]

    client.diagnostics = AsyncMock(side_effect=RatioApiError("boom"))
    await coord.async_refresh()
    assert coord.last_update_success is True
    assert coord.data.diagnostics["ABC123"] is cached


@pytest.mark.asyncio
async def test_update_preserves_ocpp_settings_on_failure(hass: HomeAssistant) -> None:
    """OCPP settings should be preserved from previous cycle on failure."""
    from aioratio.exceptions import RatioApiError

    client = _make_full_client()
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_config_entry_first_refresh()
    cached = coord.data.ocpp_settings["ABC123"]

    client.ocpp_settings = AsyncMock(side_effect=RatioApiError("boom"))
    await coord.async_refresh()
    assert coord.last_update_success is True
    assert coord.data.ocpp_settings["ABC123"] is cached


@pytest.mark.asyncio
async def test_cpms_options_fetched_on_first_tick(hass: HomeAssistant) -> None:
    """CPMS options should be fetched on the first coordinator tick."""
    client = _make_full_client()
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_config_entry_first_refresh()

    assert "ABC123" in coord.data.cpms_options
    opts = coord.data.cpms_options["ABC123"]
    assert len(opts) == 1
    assert opts[0].central_system == "Op"
    client.cpms_options.assert_called_once()


@pytest.mark.asyncio
async def test_cpms_options_not_refetched_on_second_tick(hass: HomeAssistant) -> None:
    """CPMS options should NOT be re-fetched on the second tick (slow cadence)."""
    client = _make_full_client()
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_config_entry_first_refresh()  # tick 1 — fetches

    await coord.async_refresh()  # tick 2 — should NOT re-fetch (10-tick cadence)
    assert client.cpms_options.call_count == 1  # still only called once

    # Data is preserved from tick 1
    assert "ABC123" in coord.data.cpms_options
    assert len(coord.data.cpms_options["ABC123"]) == 1


@pytest.mark.asyncio
async def test_cpms_options_refetched_after_10_minutes(
    hass: HomeAssistant, freezer: Any
) -> None:
    """CPMS options should be re-fetched once more than 10 minutes have elapsed."""
    client = _make_full_client()
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_config_entry_first_refresh()  # fetches CPMS

    await coord.async_refresh()  # immediately after — should NOT re-fetch
    assert client.cpms_options.call_count == 1

    freezer.tick(timedelta(minutes=11))
    await coord.async_refresh()  # 11 min later — should re-fetch
    assert client.cpms_options.call_count == 2


@pytest.mark.asyncio
async def test_cpms_backoff_not_started_on_rate_limit(
    hass: HomeAssistant,
) -> None:
    """Regression: a RatioRateLimitError during gather must not consume the
    CPMS 10-minute backoff window.

    The bug: ``_cpms_last_fetch`` was set to ``now`` BEFORE ``asyncio.gather``
    completed. A rate-limit in any branch of the gather left the timestamp
    written, so the next ~10 successful polls skipped CPMS refresh — silently
    freezing select.cpms options.
    """
    from aioratio.exceptions import RatioRateLimitError

    client = _make_full_client()
    client.diagnostics = AsyncMock(side_effect=RatioRateLimitError("429"))
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)

    await coord._async_update_data()

    # The CPMS backoff timestamp must not have been written.
    assert coord._cpms_last_fetch is None


# ---------------------------------------------------------------------------
# Post-write settle refresh (issue #69)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_settle_refresh_deadline_resets_on_every_write(
    hass: HomeAssistant,
) -> None:
    """Each write must restart the settle countdown, not extend the first one.

    HA's non-immediate ``Debouncer`` anchors its timer to the *first* call of
    a burst — ``_async_schedule_or_call_now`` only sets
    ``_execute_at_end_of_timer`` when a timer already exists, it never
    reschedules. Writes at t=0 and t=9 would then refresh at t=10, one second
    after the second write and squarely inside the propagation window.
    """
    assert POST_WRITE_SETTLE_SECONDS > 6  # above the observed propagation lag

    client = _make_full_client()
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)

    cancels: list[MagicMock] = []
    delays: list[float] = []

    def _fake_call_later(_hass, delay, _action):
        delays.append(delay)
        unsub = MagicMock()
        cancels.append(unsub)
        return unsub

    with patch(
        "custom_components.ratio.coordinator.async_call_later",
        side_effect=_fake_call_later,
    ):
        await coord.request_command(client.set_user_settings, "SN1")
        await coord.request_command(client.set_user_settings, "SN1")

    assert delays == [POST_WRITE_SETTLE_SECONDS, POST_WRITE_SETTLE_SECONDS]
    # The first timer is cancelled by the second write; only the latest stands.
    cancels[0].assert_called_once()
    cancels[1].assert_not_called()


@pytest.mark.asyncio
async def test_settle_refresh_survives_a_scheduled_poll(
    hass: HomeAssistant,
) -> None:
    """A periodic poll landing mid-settle must not consume the settle read.

    ``DataUpdateCoordinator._async_refresh`` calls
    ``self._debounced_refresh.async_cancel()``, which clears
    ``_execute_at_end_of_timer``. Routing the post-write refresh through the
    request-refresh debouncer therefore loses it entirely whenever the 60 s
    poll falls inside the settle window — the pre-write value then stands
    until the *next* poll, which is the very bug #69 describes.
    """
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    client = _make_full_client()
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_refresh()

    await coord.request_command(client.set_user_settings, "SN1")

    # A scheduled poll arrives while the write is still settling.
    await coord.async_refresh()
    reads_after_poll = client.chargers_overview.await_count

    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=POST_WRITE_SETTLE_SECONDS + 5)
    )
    await hass.async_block_till_done()

    assert client.chargers_overview.await_count == reads_after_poll + 1

    await coord.async_shutdown()


@pytest.mark.asyncio
async def test_settle_refresh_is_cancelled_on_shutdown(
    hass: HomeAssistant,
) -> None:
    """An unloaded entry must not leave a settle timer armed."""
    client = _make_full_client()
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)

    await coord.request_command(client.set_user_settings, "SN1")
    assert coord._settle_unsub is not None

    await coord.async_shutdown()
    assert coord._settle_unsub is None


@pytest.mark.asyncio
async def test_unloading_the_entry_cancels_a_pending_settle_refresh(
    hass: HomeAssistant,
    mock_config_entry,
    mock_ratio_client: MagicMock,
) -> None:
    """A settle timer must not outlive its config entry.

    ``async_unload_entry`` closes the client. A timer left armed would fire
    afterwards and refresh through a closed session.
    """
    client = mock_ratio_client.return_value
    client.chargers_overview = AsyncMock(return_value=[_overview("SN001")])

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    coord = mock_config_entry.runtime_data.coordinator

    await coord.request_command(client.set_user_settings, "SN001")
    assert coord._settle_unsub is not None

    await hass.config_entries.async_unload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert coord._settle_unsub is None


# ---------------------------------------------------------------------------
# Transient 5xx / connection-error grace on chargers_overview (issue #88)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_overview_5xx_retries_once_then_succeeds(hass: HomeAssistant) -> None:
    """A single 5xx is retried once after a jittered sleep, then succeeds."""
    from aioratio.exceptions import RatioApiError

    client = _make_full_client()
    client.chargers_overview = AsyncMock(
        side_effect=[RatioApiError("boom", status=500), [_overview("ABC123")]]
    )
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)

    with patch(
        "custom_components.ratio.coordinator.asyncio.sleep", new=AsyncMock()
    ) as mock_sleep:
        await coord.async_refresh()

    assert coord.last_update_success is True
    assert coord.last_update_stale is False
    assert "ABC123" in coord.data.chargers
    mock_sleep.assert_awaited_once()
    delay = mock_sleep.call_args.args[0]
    assert 1 <= delay <= 3


@pytest.mark.asyncio
async def test_overview_connection_error_retries_once_then_succeeds(
    hass: HomeAssistant,
) -> None:
    """A single connection error is retried once after a jittered sleep."""
    from aioratio.exceptions import RatioConnectionError

    client = _make_full_client()
    client.chargers_overview = AsyncMock(
        side_effect=[RatioConnectionError("timeout"), [_overview("ABC123")]]
    )
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)

    with patch(
        "custom_components.ratio.coordinator.asyncio.sleep", new=AsyncMock()
    ) as mock_sleep:
        await coord.async_refresh()

    assert coord.last_update_success is True
    assert coord.last_update_stale is False
    assert "ABC123" in coord.data.chargers
    mock_sleep.assert_awaited_once()
    delay = mock_sleep.call_args.args[0]
    assert 1 <= delay <= 3


@pytest.mark.asyncio
async def test_overview_5xx_twice_with_cached_data_grants_grace(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """5xx on both the try and the retry, with cached data, is graced once."""
    from aioratio.exceptions import RatioApiError

    client = _make_full_client()
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_config_entry_first_refresh()
    cached = coord.data

    client.chargers_overview = AsyncMock(
        side_effect=[
            RatioApiError("boom", status=502),
            RatioApiError("boom again", status=502),
        ]
    )

    with (
        patch("custom_components.ratio.coordinator.asyncio.sleep", new=AsyncMock()),
        caplog.at_level(logging.WARNING),
    ):
        await coord.async_refresh()

    assert coord.last_update_success is True
    assert coord.last_update_stale is True
    assert coord.data is cached
    assert any(
        record.levelno == logging.WARNING and "boom again" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_overview_5xx_second_consecutive_graced_cycle_fails(
    hass: HomeAssistant,
) -> None:
    """A second consecutive graced cycle raises UpdateFailed as today."""
    from aioratio.exceptions import RatioApiError

    client = _make_full_client()
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_config_entry_first_refresh()

    client.chargers_overview = AsyncMock(
        side_effect=[RatioApiError("1", status=500), RatioApiError("2", status=500)]
    )
    with patch("custom_components.ratio.coordinator.asyncio.sleep", new=AsyncMock()):
        await coord.async_refresh()  # first graced cycle
    assert coord.last_update_success is True
    assert coord.last_update_stale is True

    client.chargers_overview = AsyncMock(
        side_effect=[RatioApiError("3", status=500), RatioApiError("4", status=500)]
    )
    with patch("custom_components.ratio.coordinator.asyncio.sleep", new=AsyncMock()):
        await coord.async_refresh()  # second consecutive failure — no more grace

    assert coord.last_update_success is False


@pytest.mark.asyncio
async def test_overview_5xx_twice_with_no_data_raises_update_failed(
    hass: HomeAssistant,
) -> None:
    """No grace at startup: a fresh coordinator with no cached data fails."""
    from aioratio.exceptions import RatioApiError
    from homeassistant.helpers.update_coordinator import UpdateFailed

    client = _make_full_client()
    client.chargers_overview = AsyncMock(
        side_effect=[RatioApiError("1", status=500), RatioApiError("2", status=500)]
    )
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)

    with (
        patch("custom_components.ratio.coordinator.asyncio.sleep", new=AsyncMock()),
        pytest.raises(UpdateFailed),
    ):
        await coord._async_update_data()


@pytest.mark.asyncio
async def test_overview_grace_then_success_then_grace_again(
    hass: HomeAssistant,
) -> None:
    """Grace resets on a genuine success and can be granted again next time."""
    from aioratio.exceptions import RatioApiError

    client = _make_full_client()
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_config_entry_first_refresh()

    client.chargers_overview = AsyncMock(
        side_effect=[RatioApiError("1", status=500), RatioApiError("2", status=500)]
    )
    with patch("custom_components.ratio.coordinator.asyncio.sleep", new=AsyncMock()):
        await coord.async_refresh()
    assert coord.last_update_stale is True
    assert coord.last_update_success is True

    client.chargers_overview = AsyncMock(return_value=[_overview("ABC123")])
    await coord.async_refresh()
    assert coord.last_update_stale is False
    assert coord.last_update_success is True

    client.chargers_overview = AsyncMock(
        side_effect=[RatioApiError("3", status=500), RatioApiError("4", status=500)]
    )
    with patch("custom_components.ratio.coordinator.asyncio.sleep", new=AsyncMock()):
        await coord.async_refresh()
    assert coord.last_update_stale is True
    assert coord.last_update_success is True


@pytest.mark.asyncio
async def test_overview_4xx_raises_update_failed_no_retry(hass: HomeAssistant) -> None:
    """A 4xx status is never retried and never graced."""
    from aioratio.exceptions import RatioApiError
    from homeassistant.helpers.update_coordinator import UpdateFailed

    client = _make_full_client()
    client.chargers_overview = AsyncMock(side_effect=RatioApiError("nope", status=404))
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)

    with (
        patch(
            "custom_components.ratio.coordinator.asyncio.sleep", new=AsyncMock()
        ) as mock_sleep,
        pytest.raises(UpdateFailed),
    ):
        await coord._async_update_data()

    assert client.chargers_overview.await_count == 1
    mock_sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_overview_api_error_status_none_raises_update_failed_no_retry(
    hass: HomeAssistant,
) -> None:
    """A status-less API error is never retried."""
    from aioratio.exceptions import RatioApiError
    from homeassistant.helpers.update_coordinator import UpdateFailed

    client = _make_full_client()
    client.chargers_overview = AsyncMock(side_effect=RatioApiError("unknown"))
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)

    with (
        patch(
            "custom_components.ratio.coordinator.asyncio.sleep", new=AsyncMock()
        ) as mock_sleep,
        pytest.raises(UpdateFailed),
    ):
        await coord._async_update_data()

    assert client.chargers_overview.await_count == 1
    mock_sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_overview_auth_error_raises_config_entry_auth_failed_no_retry(
    hass: HomeAssistant,
) -> None:
    """Auth errors are unchanged: no retry, no grace."""
    from aioratio.exceptions import RatioAuthError
    from homeassistant.exceptions import ConfigEntryAuthFailed

    client = _make_full_client()
    client.chargers_overview = AsyncMock(side_effect=RatioAuthError("expired"))
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)

    with (
        patch(
            "custom_components.ratio.coordinator.asyncio.sleep", new=AsyncMock()
        ) as mock_sleep,
        pytest.raises(ConfigEntryAuthFailed),
    ):
        await coord._async_update_data()

    assert client.chargers_overview.await_count == 1
    mock_sleep.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 503])
async def test_overview_rate_limit_raises_update_failed_no_retry(
    hass: HomeAssistant, status: int
) -> None:
    """Rate limits are never retried, even a 503-flavoured one (ordering guard)."""
    from aioratio.exceptions import RatioRateLimitError
    from homeassistant.helpers.update_coordinator import UpdateFailed

    client = _make_full_client()
    client.chargers_overview = AsyncMock(
        side_effect=RatioRateLimitError("slow", status=status)
    )
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)

    with (
        patch(
            "custom_components.ratio.coordinator.asyncio.sleep", new=AsyncMock()
        ) as mock_sleep,
        pytest.raises(UpdateFailed),
    ):
        await coord._async_update_data()

    assert client.chargers_overview.await_count == 1
    mock_sleep.assert_not_awaited()


# ---------------------------------------------------------------------------
# Charge commands and the preferred vehicle
# ---------------------------------------------------------------------------


@pytest.fixture
def clock() -> Generator[MagicMock]:
    """Drive the coordinator's monotonic clock by hand."""
    with patch(
        "custom_components.ratio.coordinator.time.monotonic", return_value=1000.0
    ) as mock:
        yield mock


@pytest.mark.parametrize("fails", [False, True])
async def test_charge_command_is_pending_from_before_the_put(
    hass: HomeAssistant, clock: MagicMock, fails: bool
) -> None:
    """The cached state is distrusted while and after the PUT, even a failed one."""
    from aioratio.exceptions import RatioConnectionError
    from homeassistant.exceptions import HomeAssistantError

    client = _make_full_client()
    coord = RatioCoordinator(hass, client, _make_entry(hass))
    during: list[bool] = []

    async def _slow_put(*_args: Any, **_kwargs: Any) -> None:
        during.append(coord.charge_command_pending("ABC123"))
        clock.return_value += 30
        if fails:
            raise RatioConnectionError("timeout")

    client.start_charge = AsyncMock(side_effect=_slow_put)
    assert coord.charge_command_pending("ABC123") is False

    with pytest.raises(HomeAssistantError) if fails else nullcontext():
        await coord.async_charge_command("ABC123", start=True)

    assert during == [True]
    # The window restarts when the PUT returns: a slow one may only just have landed.
    clock.return_value += CHARGE_COMMAND_PENDING_SECONDS - 1
    assert coord.charge_command_pending("ABC123") is True
    assert coord.charge_command_pending("OTHER") is False
    clock.return_value += 1
    assert coord.charge_command_pending("ABC123") is False
    await coord.async_shutdown()


async def test_charge_command_arguments(hass: HomeAssistant) -> None:
    """``vehicle_id`` is only passed when there is one, and never with a stop."""
    client = _make_full_client()
    client.start_charge = AsyncMock()
    client.stop_charge = AsyncMock()
    coord = RatioCoordinator(hass, client, _make_entry(hass))

    await coord.async_charge_command("ABC123", start=True)
    client.start_charge.assert_awaited_once_with("ABC123")
    await coord.async_charge_command("ABC123", start=True, vehicle_id="v1")
    client.start_charge.assert_awaited_with("ABC123", vehicle_id="v1")
    await coord.async_charge_command("ABC123", start=False)
    client.stop_charge.assert_awaited_once_with("ABC123")
    await coord.async_shutdown()


async def test_start_vehicle_id_drops_a_deleted_vehicle(hass: HomeAssistant) -> None:
    """A preferred vehicle deleted in the app is not sent, but stays stored."""
    from aioratio.exceptions import RatioApiError

    client = _make_full_client()
    client.vehicles = AsyncMock(side_effect=RatioApiError("boom"))
    coord = RatioCoordinator(hass, client, _make_entry(hass))
    await coord.async_set_preferred_vehicle("ABC123", "v1")
    assert coord.start_vehicle_id("ABC123") == "v1"

    # Never fetched: the list being empty proves nothing.
    await coord.async_refresh()
    assert coord.start_vehicle_id("ABC123") == "v1"

    client.vehicles = AsyncMock(return_value=[Vehicle("v1", "Car")])
    await coord.async_refresh()
    assert coord.start_vehicle_id("ABC123") == "v1"
    assert coord.start_vehicle_id("OTHER") is None

    client.vehicles = AsyncMock(return_value=[])
    await coord.async_refresh()
    assert coord.start_vehicle_id("ABC123") is None
    assert coord.preferred_vehicle == {"ABC123": "v1"}


async def test_clear_preferred_vehicle_persists(hass: HomeAssistant) -> None:
    client = _make_full_client()
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_set_preferred_vehicle("A", "v1")
    await coord.async_set_preferred_vehicle("B", "v2")

    await coord.async_clear_preferred_vehicle("A")
    await coord.async_clear_preferred_vehicle("never-set")

    reloaded = RatioCoordinator(hass, client, entry)
    await reloaded.async_load_preferences()
    assert reloaded.preferred_vehicle == {"B": "v2"}


# ---------------------------------------------------------------------------
# Rejected credentials
# ---------------------------------------------------------------------------

SECONDARY_FETCHES = (
    "user_settings",
    "solar_settings",
    "vehicles",
    "diagnostics",
    "ocpp_settings",
    "cpms_options",
)


@pytest.mark.parametrize("method", SECONDARY_FETCHES)
async def test_secondary_auth_error_keeps_the_previous_value(
    hass: HomeAssistant, freezer: Any, method: str
) -> None:
    """One endpoint refusing 401 must not take the entry down or start reauth."""
    from aioratio.exceptions import RatioAuthError

    client = _make_full_client()
    client.vehicles = AsyncMock(return_value=[Vehicle("v1", "Car")])
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_config_entry_first_refresh()
    cached = getattr(coord.data, method)

    freezer.tick(timedelta(minutes=11))  # past the CPMS cadence
    failing = AsyncMock(side_effect=RatioAuthError("rejected"))
    setattr(client, method, failing)
    await coord.async_refresh()

    failing.assert_awaited_once()
    assert coord.last_update_success is True
    assert getattr(coord.data, method) == cached
    assert cached
    assert hass.config_entries.flow.async_progress() == []


async def test_command_auth_error_is_reported_and_rechecked(
    hass: HomeAssistant,
) -> None:
    """The refresh lets the overview decide whether the credentials are bad."""
    from aioratio.exceptions import RatioAuthError
    from homeassistant.exceptions import HomeAssistantError

    client = _make_full_client()
    client.set_user_settings = AsyncMock(side_effect=RatioAuthError("rejected"))
    coord = RatioCoordinator(hass, client, _make_entry(hass))

    with pytest.raises(HomeAssistantError) as excinfo:
        await coord.request_command(client.set_user_settings, "ABC123")

    assert excinfo.value.translation_key == "command_failed"
    assert coord._settle_unsub is not None
    await coord.async_shutdown()


# ---------------------------------------------------------------------------
# Chargers missing from the overview
# ---------------------------------------------------------------------------


async def test_empty_overviews_never_prune_the_preference(
    hass: HomeAssistant,
) -> None:
    """``aioratio`` returns ``[]`` for an empty or odd 200 body."""
    client = _make_full_client()
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_set_preferred_vehicle("ABC123", "v1")
    await coord.async_refresh()

    client.chargers_overview = AsyncMock(return_value=[])
    for _ in range(12):
        await coord.async_refresh()

    reloaded = RatioCoordinator(hass, client, entry)
    await reloaded.async_load_preferences()
    assert reloaded.preferred_vehicle == {"ABC123": "v1"}


async def test_preference_is_pruned_after_ten_consecutive_missing_polls(
    hass: HomeAssistant,
) -> None:
    client = _make_full_client()
    entry = _make_entry(hass)
    coord = RatioCoordinator(hass, client, entry)
    await coord.async_set_preferred_vehicle("ABC123", "v1")
    await coord.async_set_preferred_vehicle("GONE", "v2")

    for _ in range(9):
        await coord.async_refresh()
    # Seen once: the count starts over.
    client.chargers_overview.return_value = [_overview("ABC123"), _overview("GONE")]
    await coord.async_refresh()
    client.chargers_overview.return_value = [_overview("ABC123")]
    for _ in range(9):
        await coord.async_refresh()
    assert coord.preferred_vehicle == {"ABC123": "v1", "GONE": "v2"}
    assert "GONE" in coord.data.user_settings

    await coord.async_refresh()
    assert coord.preferred_vehicle == {"ABC123": "v1"}
    assert "GONE" not in coord.data.user_settings
    reloaded = RatioCoordinator(hass, client, entry)
    await reloaded.async_load_preferences()
    assert reloaded.preferred_vehicle == {"ABC123": "v1"}


# ---------------------------------------------------------------------------
# Rate-limit backoff
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("method", SECONDARY_FETCHES)
async def test_secondary_rate_limit_keeps_the_fresh_overview(
    hass: HomeAssistant, freezer: Any, method: str
) -> None:
    from aioratio.exceptions import RatioRateLimitError

    client = _make_full_client()
    client.vehicles = AsyncMock(return_value=[Vehicle("v1", "Car")])
    coord = RatioCoordinator(hass, client, _make_entry(hass))
    await coord.async_config_entry_first_refresh()
    cached = getattr(coord.data, method)
    assert cached

    freezer.tick(timedelta(minutes=11))  # past the CPMS cadence
    fresh = _overview("ABC123")
    client.chargers_overview.return_value = [fresh]
    setattr(client, method, AsyncMock(side_effect=RatioRateLimitError("429")))
    await coord.async_refresh()

    assert coord.last_update_success is True
    assert coord.last_update_stale is False  # the overview is fresh
    assert coord.data.chargers["ABC123"] is fresh
    assert getattr(coord.data, method) == cached
    assert coord.update_interval == timedelta(seconds=60)


async def test_secondary_backoff_doubles_caps_and_resets(
    hass: HomeAssistant, clock: MagicMock
) -> None:
    """The overview keeps polling while secondary fetches wait out their backoff."""
    from aioratio.exceptions import RatioRateLimitError

    client = _make_full_client()
    coord = RatioCoordinator(hass, client, _make_entry(hass))
    await coord.async_config_entry_first_refresh()
    settings = coord.data.user_settings["ABC123"]

    client.user_settings = AsyncMock(side_effect=RatioRateLimitError("429"))
    await coord.async_refresh()
    for number, delay in enumerate((120, 240, 480, 900, 900), start=1):
        polls = client.chargers_overview.await_count
        clock.return_value += delay - 1
        await coord.async_refresh()
        assert client.chargers_overview.await_count == polls + 1
        assert client.user_settings.await_count == number
        # Carried forward as the same object, which number entities rely on.
        assert coord.data.user_settings["ABC123"] is settings
        clock.return_value += 1
        await coord.async_refresh()
        assert client.user_settings.await_count == number + 1

    clock.return_value += 900
    client.user_settings = AsyncMock(return_value=UserSettings())
    await coord.async_refresh()
    await coord.async_refresh()
    assert client.user_settings.await_count == 2

    client.user_settings = AsyncMock(side_effect=RatioRateLimitError("429"))
    await coord.async_refresh()
    clock.return_value += 120
    await coord.async_refresh()
    assert client.user_settings.await_count == 2


async def test_overview_backoff_doubles_caps_and_resets(hass: HomeAssistant) -> None:
    from aioratio.exceptions import RatioRateLimitError

    client = _make_full_client()
    coord = RatioCoordinator(hass, client, _make_entry(hass))
    await coord.async_config_entry_first_refresh()

    client.chargers_overview = AsyncMock(side_effect=RatioRateLimitError("429"))
    intervals: list[float] = []
    for _ in range(5):
        await coord.async_refresh()
        assert coord.last_update_success is False
        assert coord.update_interval is not None
        intervals.append(coord.update_interval.total_seconds())
    assert intervals == [120, 240, 480, 900, 900]

    client.chargers_overview = AsyncMock(return_value=[_overview("ABC123")])
    await coord.async_refresh()
    assert coord.last_update_success is True
    assert coord.update_interval == timedelta(seconds=60)

    client.chargers_overview = AsyncMock(side_effect=RatioRateLimitError("429"))
    await coord.async_refresh()
    assert coord.update_interval == timedelta(seconds=120)


async def test_overview_backoff_ends_with_a_different_failure(
    hass: HomeAssistant,
) -> None:
    from aioratio.exceptions import RatioApiError, RatioRateLimitError

    client = _make_full_client()
    client.chargers_overview = AsyncMock(
        side_effect=[RatioRateLimitError("429"), RatioApiError("nope", status=404)]
    )
    coord = RatioCoordinator(hass, client, _make_entry(hass))
    await coord.async_refresh()
    await coord.async_refresh()
    assert coord.last_update_success is False
    assert coord.update_interval == timedelta(seconds=60)


async def test_settle_refresh_reads_settings_during_secondary_backoff(
    hass: HomeAssistant,
) -> None:
    """A user's write is still confirmed while secondary fetches are backed off."""
    from aioratio.exceptions import RatioRateLimitError
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    client = _make_full_client()
    coord = RatioCoordinator(hass, client, _make_entry(hass))
    client.diagnostics = AsyncMock(side_effect=RatioRateLimitError("429"))
    await coord.async_refresh()
    client.diagnostics = AsyncMock(return_value=ChargerDiagnostics())
    await coord.async_refresh()
    assert client.user_settings.await_count == 1  # backed off

    await coord.request_command(client.set_user_settings, "ABC123")
    async_fire_time_changed(
        hass, dt_util.utcnow() + timedelta(seconds=POST_WRITE_SETTLE_SECONDS + 5)
    )
    await hass.async_block_till_done()

    assert client.user_settings.await_count == 2
    await coord.async_shutdown()
