"""Tests for Ratio integration setup lifecycle."""

from __future__ import annotations

import asyncio
import gc
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aioratio.exceptions import RatioAuthError, RatioRateLimitError
from aioratio.models import ChargerOverview
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.ratio.const import DOMAIN


def _make_config_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"email": "user@example.com", "password": "hunter2"},
    )
    entry.add_to_hass(hass)
    return entry


def _make_client_mock(
    *,
    aenter_side_effect: Exception | None = None,
) -> MagicMock:
    """Build a mock RatioClient instance."""
    instance = MagicMock()
    if aenter_side_effect:
        instance.__aenter__ = AsyncMock(side_effect=aenter_side_effect)
    else:
        instance.__aenter__ = AsyncMock(return_value=instance)
    instance.__aexit__ = AsyncMock(return_value=None)
    instance.chargers_overview = AsyncMock(return_value=[])
    return instance


@pytest.mark.asyncio
async def test_setup_entry_calls_async_setup_services(hass: HomeAssistant) -> None:
    """async_setup_entry must call async_setup_services so services survive reload."""
    client = _make_client_mock()

    hist_instance = MagicMock()
    hist_instance.async_load = AsyncMock()
    hist_instance.async_refresh = AsyncMock()

    with (
        patch("custom_components.ratio.RatioClient", return_value=client),
        patch("custom_components.ratio.async_setup_services") as mock_setup_svc,
        patch("custom_components.ratio.RatioCoordinator") as mock_coord_cls,
        patch(
            "custom_components.ratio.RatioHistoryCoordinator",
            return_value=hist_instance,
        ),
        patch(
            "custom_components.ratio.async_get_clientsession",
            return_value=MagicMock(),
        ),
        patch.object(
            hass.config_entries,
            "async_forward_entry_setups",
            new_callable=AsyncMock,
        ),
    ):
        coord_instance = MagicMock()
        coord_instance.async_config_entry_first_refresh = AsyncMock()
        coord_instance.async_load_preferences = AsyncMock()
        mock_coord_cls.return_value = coord_instance

        entry = _make_config_entry(hass)
        from custom_components.ratio import async_setup_entry

        result = await async_setup_entry(hass, entry)

    assert result is True
    mock_setup_svc.assert_awaited_once_with(hass)


@pytest.mark.asyncio
async def test_auth_error_raises_config_entry_auth_failed(
    hass: HomeAssistant,
) -> None:
    """RatioAuthError during client login must raise ConfigEntryAuthFailed."""
    client = _make_client_mock(aenter_side_effect=RatioAuthError("bad password"))

    with (
        patch("custom_components.ratio.RatioClient", return_value=client),
        patch(
            "custom_components.ratio.async_get_clientsession",
            return_value=MagicMock(),
        ),
    ):
        entry = _make_config_entry(hass)
        from custom_components.ratio import async_setup_entry

        with pytest.raises(ConfigEntryAuthFailed):
            await async_setup_entry(hass, entry)


@pytest.mark.asyncio
async def test_client_cleanup_on_coordinator_failure(
    hass: HomeAssistant,
) -> None:
    """If coordinator first refresh fails, client.__aexit__ must be called."""
    client = _make_client_mock()

    with (
        patch("custom_components.ratio.RatioClient", return_value=client),
        patch("custom_components.ratio.async_setup_services", new_callable=AsyncMock),
        patch("custom_components.ratio.RatioCoordinator") as mock_coord_cls,
        patch(
            "custom_components.ratio.async_get_clientsession",
            return_value=MagicMock(),
        ),
    ):
        coord_instance = MagicMock()
        coord_instance.async_config_entry_first_refresh = AsyncMock(
            side_effect=RuntimeError("update failed")
        )
        coord_instance.async_load_preferences = AsyncMock()
        mock_coord_cls.return_value = coord_instance

        entry = _make_config_entry(hass)
        from custom_components.ratio import async_setup_entry

        with pytest.raises(RuntimeError, match="update failed"):
            await async_setup_entry(hass, entry)

    # Client must have been cleaned up despite the failure.
    client.__aexit__.assert_awaited_once_with(None, None, None)


@pytest.mark.asyncio
async def test_stale_device_removal_allowed(hass: HomeAssistant) -> None:
    """async_remove_config_entry_device should allow removal of unknown serials."""
    from homeassistant.helpers import device_registry as dr

    from custom_components.ratio import async_remove_config_entry_device
    from custom_components.ratio.coordinator import RatioCoordinator, RatioData

    entry = _make_config_entry(hass)

    # Build a mock runtime_data with a coordinator that knows about one charger
    coordinator = MagicMock(spec=RatioCoordinator)
    coordinator.data = RatioData(chargers={"KNOWN_SERIAL": MagicMock()})

    runtime_data = MagicMock()
    runtime_data.coordinator = coordinator
    entry.runtime_data = runtime_data

    # Device with a serial NOT in current chargers -> stale, allow removal
    stale_device = MagicMock(spec=dr.DeviceEntry)
    stale_device.identifiers = {("ratio", "OLD_SERIAL")}
    assert await async_remove_config_entry_device(hass, entry, stale_device) is True

    # Device with a serial IN current chargers -> active, deny removal
    active_device = MagicMock(spec=dr.DeviceEntry)
    active_device.identifiers = {("ratio", "KNOWN_SERIAL")}
    assert await async_remove_config_entry_device(hass, entry, active_device) is False

    # When coordinator.data is None, deny removal (can't confirm stale)
    coordinator.data = None
    assert await async_remove_config_entry_device(hass, entry, stale_device) is False


@pytest.mark.asyncio
async def test_migrate_entry_accepts_current_version(hass: HomeAssistant) -> None:
    """``async_migrate_entry`` should accept current-schema entries cleanly."""
    from custom_components.ratio import async_migrate_entry

    entry = MockConfigEntry(domain=DOMAIN, data={}, version=1)
    entry.add_to_hass(hass)

    assert await async_migrate_entry(hass, entry) is True
    assert entry.version == 1


@pytest.mark.asyncio
async def test_migrate_entry_advances_older_version(hass: HomeAssistant) -> None:
    """An entry claiming a lower version must be bumped, not just ack'd.

    Regression test for the Copilot review finding that returning ``True``
    without calling ``async_update_entry`` would loop migration on every
    restart.
    """
    from custom_components.ratio import async_migrate_entry

    entry = MockConfigEntry(domain=DOMAIN, data={}, version=0)
    entry.add_to_hass(hass)

    assert await async_migrate_entry(hass, entry) is True
    assert entry.version == 1


@pytest.mark.asyncio
async def test_migrate_entry_refuses_downgrade(hass: HomeAssistant) -> None:
    """An entry from a future version must surface as a setup failure."""
    from custom_components.ratio import async_migrate_entry

    entry = MockConfigEntry(domain=DOMAIN, data={}, version=2)
    entry.add_to_hass(hass)

    assert await async_migrate_entry(hass, entry) is False
    assert entry.version == 2  # not silently downgraded


@pytest.mark.asyncio
async def test_async_remove_entry_deletes_token_file(
    hass: HomeAssistant,
) -> None:
    """The token file should be removed when the integration is uninstalled."""
    import pathlib

    from custom_components.ratio import async_remove_entry

    entry = _make_config_entry(hass)
    token_path = pathlib.Path(
        hass.config.path(f".storage/ratio_{entry.entry_id}.tokens")
    )
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text('{"access_token": "x"}')
    assert token_path.exists()

    await async_remove_entry(hass, entry)

    assert not token_path.exists()


@pytest.mark.asyncio
async def test_async_remove_entry_when_token_missing(hass: HomeAssistant) -> None:
    """Removal must be a no-op when the token file was never written."""
    import pathlib

    from custom_components.ratio import async_remove_entry

    entry = _make_config_entry(hass)
    token_path = pathlib.Path(
        hass.config.path(f".storage/ratio_{entry.entry_id}.tokens")
    )
    assert not token_path.exists()

    # Must not raise.
    await async_remove_entry(hass, entry)


# ---------------------------------------------------------------------------
# Real-setup tests: multiple accounts and the background history refresh.
# ---------------------------------------------------------------------------


async def test_services_survive_until_last_entry_unloads(
    hass: HomeAssistant, mock_ratio_client: MagicMock
) -> None:
    """Unloading one account must not remove the services of the other."""
    first = MockConfigEntry(
        domain=DOMAIN, unique_id="a@b.c", data={"email": "a@b.c", "password": "x"}
    )
    second = MockConfigEntry(
        domain=DOMAIN, unique_id="d@e.f", data={"email": "d@e.f", "password": "x"}
    )
    first.add_to_hass(hass)
    second.add_to_hass(hass)
    # Setting up the component loads every entry of the domain.
    assert await hass.config_entries.async_setup(first.entry_id)
    await hass.async_block_till_done()
    assert second.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(first.entry_id)
    assert hass.services.has_service(DOMAIN, "start_charge")

    assert await hass.config_entries.async_unload(second.entry_id)
    assert not hass.services.has_service(DOMAIN, "start_charge")


async def test_failed_first_history_refresh_is_handled_and_retried(
    hass: HomeAssistant,
    mock_ratio_client: MagicMock,
) -> None:
    """A failing first history poll must be logged, not left unretrieved."""
    client = mock_ratio_client.return_value
    client.chargers_overview.return_value = [
        ChargerOverview.from_dict({"serialNumber": "SN001"})
    ]

    async def _rate_limited(*args: object, **kwargs: object) -> None:
        await asyncio.sleep(0)  # suspend, as real I/O would
        raise RatioRateLimitError("429", status=429)

    client.session_history.side_effect = _rate_limited
    # asyncio reports an unretrieved task exception through the loop handler.
    unhandled: list[str] = []
    hass.loop.set_exception_handler(lambda _loop, ctx: unhandled.append(ctx["message"]))
    entry = _make_config_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    gc.collect()

    assert unhandled == []
    calls = client.session_history.await_count
    assert calls >= 1

    interval = entry.runtime_data.history_coordinator.update_interval
    assert interval is not None
    async_fire_time_changed(hass, dt_util.utcnow() + interval + timedelta(seconds=1))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert client.session_history.await_count > calls

    await hass.config_entries.async_unload(entry.entry_id)


async def test_first_history_refresh_auth_error_starts_reauth(
    hass: HomeAssistant,
    mock_ratio_client: MagicMock,
) -> None:
    client = mock_ratio_client.return_value
    client.chargers_overview.return_value = [
        ChargerOverview.from_dict({"serialNumber": "SN001"})
    ]
    client.session_history.side_effect = RatioAuthError("rejected")
    entry = _make_config_entry(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == ["reauth"]
    await hass.config_entries.async_unload(entry.entry_id)
