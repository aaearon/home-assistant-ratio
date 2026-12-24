"""Tests for Ratio service helpers."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import voluptuous as vol
from aioratio.exceptions import RatioAuthError
from aioratio.models import Vehicle
from aioratio.models.history import Session, SessionHistoryPage, TimeData
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.util.yaml import load_yaml_dict
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ratio import services as services_module
from custom_components.ratio.const import (
    DOMAIN,
    SERVICE_ADD_VEHICLE,
    SERVICE_IMPORT_SESSION_HISTORY,
    SERVICE_REMOVE_VEHICLE,
)
from custom_components.ratio.coordinator import FORGET_CHARGER_POLLS
from custom_components.ratio.services import (
    SET_SCHEDULE_SCHEMA,
    _resolve_serials,
)


def _make_entry(hass: HomeAssistant, entry_id: str = "entry1") -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"email": "user@example.com", "password": "hunter2"},
        entry_id=entry_id,
    )
    entry.add_to_hass(hass)
    return entry


@pytest.mark.asyncio
async def test_resolve_serials_picks_active_entry(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """_resolve_serials should skip stale entries and pick the active one."""
    active_entry = _make_entry(hass, entry_id="entry_active")
    stale_entry = _make_entry(hass, entry_id="entry_stale")

    # Only active_entry is in LOADED state
    active_entry._async_set_state(hass, ConfigEntryState.LOADED, None)

    device = device_registry.async_get_or_create(
        config_entry_id=stale_entry.entry_id,
        identifiers={(DOMAIN, "SN001")},
    )
    device_registry.async_update_device(
        device.id, add_config_entry_id=active_entry.entry_id
    )

    call = MagicMock()
    call.data = {"device_id": device.id}

    pairs = _resolve_serials(hass, call)

    assert len(pairs) == 1
    entry_id, serial = pairs[0]
    assert entry_id == active_entry.entry_id
    assert serial == "SN001"


def test_schedule_schema_rejects_non_dict_slots() -> None:
    """Passing non-dict items in slots should raise vol.Invalid."""
    with pytest.raises(vol.Invalid):
        SET_SCHEDULE_SCHEMA({"device_id": "x", "slots": ["not-a-dict"]})


@pytest.mark.asyncio
async def test_set_schedule_calls_client_directly(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """set_schedule sends a sparse week-plan update, mirroring the app.

    ``ChargeSchedulePutSettings$$serializer.java`` makes all five elements
    optional and nullable; ``WeekPlanViewModel.java:99`` sends exactly
    ``enabled``, ``scheduleType`` and ``weekSchedule``. Under aioratio 0.12.0
    the GET model ``ChargeSchedule`` is rejected with ``TypeError``.

    Also pins the default: omitting ``enabled`` must keep sending ``true``, so
    automations written before the flag existed are unaffected.
    """
    from aioratio.models import ChargeScheduleUpdate

    entry = setup_integration
    client = mock_ratio_client.return_value

    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "SN-SCH")},
    )

    await hass.services.async_call(
        DOMAIN,
        "set_schedule",
        {
            "device_id": device.id,
            "slots": [{"start": "22:00", "end": "06:00", "days": ["monday"]}],
        },
        blocking=True,
    )

    client.set_charge_schedule.assert_awaited_once()
    args = client.set_charge_schedule.await_args.args
    assert args[0] == "SN-SCH"
    update = args[1]
    assert isinstance(update, ChargeScheduleUpdate)
    slot = {
        "beginTimeHour": 22,
        "beginTimeMinute": 0,
        "endTimeHour": 6,
        "endTimeMinute": 0,
    }
    # Exact body: no randomizedTimeOffsetEnabled, no delayedStart. All seven
    # day keys are required by ``WeekScheduleSetting$$serializer.java``.
    assert update.to_dict() == {
        "enabled": True,
        "scheduleType": "WeekSchedule",
        "weekSchedule": {
            "monday": [slot],
            "tuesday": [],
            "wednesday": [],
            "thursday": [],
            "friday": [],
            "saturday": [],
            "sunday": [],
        },
    }


@pytest.mark.parametrize(
    ("enabled", "expected"),
    [(True, True), (False, False)],
)
@pytest.mark.asyncio
async def test_set_schedule_honours_explicit_enabled(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
    enabled: bool,
    expected: bool,
) -> None:
    """``enabled`` is caller-controlled, so a schedule can be deactivated.

    ``ChargeSchedulePutSettings$$serializer.java`` declares ``enabled``
    optional and nullable, so ``false`` is a legitimate value. Without this the
    service is a one-way door: nothing else in the integration writes the
    schedule's ``enabled`` field, so a schedule armed by ``set_schedule`` could
    only be turned off again from the vendor app.
    """
    from aioratio.models import ChargeScheduleUpdate

    entry = setup_integration
    client = mock_ratio_client.return_value

    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"SN-SCH-{enabled}")},
    )

    await hass.services.async_call(
        DOMAIN,
        "set_schedule",
        {
            "device_id": device.id,
            "slots": [{"start": "03:00", "end": "07:00", "days": ["monday"]}],
            "enabled": enabled,
        },
        blocking=True,
    )

    client.set_charge_schedule.assert_awaited_once()
    update = client.set_charge_schedule.await_args.args[1]
    assert isinstance(update, ChargeScheduleUpdate)
    assert update.to_dict() == {
        "enabled": expected,
        "scheduleType": "WeekSchedule",
        "weekSchedule": {
            "monday": [
                {
                    "beginTimeHour": 3,
                    "beginTimeMinute": 0,
                    "endTimeHour": 7,
                    "endTimeMinute": 0,
                }
            ],
            "tuesday": [],
            "wednesday": [],
            "thursday": [],
            "friday": [],
            "saturday": [],
            "sunday": [],
        },
    }


@pytest.mark.asyncio
async def test_set_schedule_rejects_non_boolean_enabled(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """``enabled`` must fail validation rather than reach the wire as junk.

    The serializer types the element ``Boolean?``; a string would be rejected
    by the cloud with an opaque error.
    """
    import voluptuous as vol

    entry = setup_integration
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "SN-SCH-BADEN")},
    )

    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "set_schedule",
            {
                "device_id": device.id,
                "slots": [{"start": "03:00", "end": "07:00", "days": ["monday"]}],
                "enabled": "sometimes",
            },
            blocking=True,
        )

    mock_ratio_client.return_value.set_charge_schedule.assert_not_called()


@pytest.mark.asyncio
async def test_set_schedule_rejects_malformed_time(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """Malformed HH:MM strings must be rejected at the service-call boundary."""
    import voluptuous as vol

    entry = setup_integration
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "SN-BADTIME")},
    )

    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "set_schedule",
            {
                "device_id": device.id,
                "slots": [{"start": "25:00", "end": "06:00", "days": ["monday"]}],
            },
            blocking=True,
        )

    mock_ratio_client.return_value.set_charge_schedule.assert_not_called()


@pytest.mark.asyncio
async def test_set_schedule_rejects_unknown_day(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """Unknown day names must be rejected before the cloud call."""
    import voluptuous as vol

    entry = setup_integration
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "SN-BADDAY")},
    )

    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "set_schedule",
            {
                "device_id": device.id,
                "slots": [{"start": "07:00", "end": "08:00", "days": ["funday"]}],
            },
            blocking=True,
        )


@pytest.mark.asyncio
async def test_set_schedule_rejects_missing_end(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """A slot without an end time must be rejected up front."""
    import voluptuous as vol

    entry = setup_integration
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "SN-MISSEND")},
    )

    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "set_schedule",
            {
                "device_id": device.id,
                "slots": [{"start": "07:00", "days": ["monday"]}],
            },
            blocking=True,
        )


@pytest.mark.asyncio
async def test_set_schedule_accepts_three_letter_day_abbreviations(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """Three-letter day abbreviations (Mon/Tue/...) are valid input."""
    entry = setup_integration
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "SN-ABBR")},
    )

    await hass.services.async_call(
        DOMAIN,
        "set_schedule",
        {
            "device_id": device.id,
            "slots": [
                {"start": "07:00", "end": "08:00", "days": ["Mon", "Wed", "Fri"]}
            ],
        },
        blocking=True,
    )

    mock_ratio_client.return_value.set_charge_schedule.assert_awaited_once()


@pytest.mark.asyncio
async def test_set_schedule_accepts_single_digit_hour_and_zero_pads(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """``"7:00"`` was accepted by the previous loose schema and round-tripped
    through aioratio fine; the schema must keep accepting it (and zero-pad
    before the cloud call) instead of breaking existing automations.
    """
    from aioratio.models import ChargeScheduleUpdate

    entry = setup_integration
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "SN-SINGLE")},
    )

    await hass.services.async_call(
        DOMAIN,
        "set_schedule",
        {
            "device_id": device.id,
            "slots": [{"start": "7:00", "end": "9:30", "days": ["monday"]}],
        },
        blocking=True,
    )

    client = mock_ratio_client.return_value
    client.set_charge_schedule.assert_awaited_once()
    update: ChargeScheduleUpdate = client.set_charge_schedule.await_args.args[1]
    assert update.slots is not None
    slot = update.slots[0]
    assert slot.start == "07:00"
    assert slot.end == "09:30"
    assert update.to_dict()["weekSchedule"]["monday"] == [
        {
            "beginTimeHour": 7,
            "beginTimeMinute": 0,
            "endTimeHour": 9,
            "endTimeMinute": 30,
        }
    ]


@pytest.mark.asyncio
async def test_add_vehicle_returns_vehicle_id_in_response(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """ratio.add_vehicle should call client.add_vehicle and return the new id."""
    client = mock_ratio_client.return_value
    new_vehicle = Vehicle(vehicle_id="v-new", vehicle_name="Tesla")
    client.add_vehicle = AsyncMock(return_value=new_vehicle)

    response = await hass.services.async_call(
        DOMAIN,
        SERVICE_ADD_VEHICLE,
        {"vehicle_name": "Tesla", "license_plate": "AB-12-CD"},
        blocking=True,
        return_response=True,
    )

    assert response == {"vehicle_id": "v-new"}
    assert client.add_vehicle.await_args is not None
    sent: Vehicle = client.add_vehicle.await_args.args[0]
    assert sent.vehicle_name == "Tesla"
    assert sent.license_plate == "AB-12-CD"


@pytest.mark.asyncio
async def test_remove_vehicle_clears_stale_preferred_entries(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """ratio.remove_vehicle should drop preferred_vehicle entries pointing at the removed id."""
    from aioratio.models import ChargerOverview

    entry = setup_integration
    coordinator = entry.runtime_data.coordinator
    # Make all three serials known to the coordinator so the refresh-time
    # stale-pruning doesn't drop them as unknown chargers; the only entries
    # that should be removed are the ones whose vehicle_id matches.
    mock_ratio_client.return_value.chargers_overview.return_value = [
        ChargerOverview.from_dict({"serialNumber": "SN001"}),
        ChargerOverview.from_dict({"serialNumber": "SN002"}),
        ChargerOverview.from_dict({"serialNumber": "SN003"}),
    ]
    coordinator.preferred_vehicle = {
        "SN001": "v-doomed",
        "SN002": "v-keep",
        "SN003": "v-doomed",
    }

    await hass.services.async_call(
        DOMAIN,
        SERVICE_REMOVE_VEHICLE,
        {"vehicle_id": "v-doomed"},
        blocking=True,
    )

    mock_ratio_client.return_value.remove_vehicle.assert_awaited_once_with("v-doomed")
    assert coordinator.preferred_vehicle == {"SN002": "v-keep"}


@pytest.mark.asyncio
async def test_remove_vehicle_handler_uses_locked_helper(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """The remove_vehicle service must mutate prefs through the locked helper.

    Regression test for the Copilot review finding that
    ``async_save_preferences`` was reachable without the lock and could
    interleave with concurrent ``async_set_preferred_vehicle`` calls.
    """
    entry = setup_integration
    coordinator = entry.runtime_data.coordinator

    with patch.object(
        coordinator,
        "async_remove_preferred_vehicle_id",
        new=AsyncMock(),
    ) as locked_helper:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_REMOVE_VEHICLE,
            {"vehicle_id": "v-anything"},
            blocking=True,
        )

    locked_helper.assert_awaited_once_with("v-anything")


@pytest.mark.asyncio
async def test_remove_vehicle_refresh_prunes_disconnected_charger_prefs(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """A charger missing from enough overviews loses its preferred_vehicle entry."""
    from aioratio.models import ChargerOverview

    entry = setup_integration
    coordinator = entry.runtime_data.coordinator
    # SN001 still reported by the cloud; SN_GONE has been removed from the account.
    mock_ratio_client.return_value.chargers_overview.return_value = [
        ChargerOverview.from_dict({"serialNumber": "SN001"}),
    ]
    coordinator.preferred_vehicle = {
        "SN001": "v-keep",
        "SN_GONE": "v-orphan",
    }

    for _ in range(FORGET_CHARGER_POLLS - 1):
        await coordinator.async_refresh()
    assert coordinator.preferred_vehicle == {"SN001": "v-keep", "SN_GONE": "v-orphan"}

    await coordinator.async_refresh()

    assert coordinator.preferred_vehicle == {"SN001": "v-keep"}


@pytest.mark.asyncio
async def test_import_session_history_imports_for_window(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """ratio.import_session_history should fetch the window and import statistics."""
    entry = setup_integration
    history = entry.runtime_data.history_coordinator

    begin_dt = datetime(2023, 11, 1, tzinfo=UTC)
    end_dt = datetime(2023, 12, 1, tzinfo=UTC)

    mock_import_window = AsyncMock(return_value={"SN-IMP": 2})
    with patch.object(history, "async_import_window", new=mock_import_window):
        response = await hass.services.async_call(
            DOMAIN,
            SERVICE_IMPORT_SESSION_HISTORY,
            {"begin_time": begin_dt.isoformat(), "end_time": end_dt.isoformat()},
            blocking=True,
            return_response=True,
        )

    assert response == {"imported": {"SN-IMP": 2}}
    mock_import_window.assert_awaited_once()
    assert mock_import_window.await_args is not None
    call_kwargs = mock_import_window.await_args.kwargs
    assert int(call_kwargs["begin_time"].timestamp()) == int(begin_dt.timestamp())
    assert int(call_kwargs["end_time"].timestamp()) == int(end_dt.timestamp())


@pytest.mark.asyncio
async def test_history_coordinator_async_import_window(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """RatioHistoryCoordinator.async_import_window fetches and imports for each serial."""
    from aioratio.models import ChargerOverview

    entry = setup_integration
    client = mock_ratio_client.return_value
    history = entry.runtime_data.history_coordinator
    coordinator = entry.runtime_data.coordinator

    serial = "ABC"
    s1 = Session(
        session_id="x-1",
        charger_serial_number=serial,
        total_charging_energy=1000,
        begin=TimeData(time=1_700_000_000),
        end=TimeData(time=1_700_000_600),
    )
    client.session_history = AsyncMock(
        return_value=SessionHistoryPage(sessions=[s1], next_token=None)
    )

    from custom_components.ratio.coordinator import RatioData

    coordinator.async_set_updated_data(
        RatioData(
            chargers={serial: ChargerOverview.from_dict({"serialNumber": serial})}
        )
    )

    async def _fake(hass, ser, sessions, starting_total):
        return float(starting_total) + sum(s.total_charging_energy for s in sessions)

    begin = datetime(2023, 11, 1, tzinfo=UTC)
    end = datetime(2023, 12, 1, tzinfo=UTC)

    with (
        patch(
            "custom_components.ratio.coordinator.async_import_sessions",
            new=AsyncMock(side_effect=_fake),
        ) as mock_import,
        # No real recorder set up in this test's hass -- there is no
        # existing statistic series for this serial, so the manual-import
        # guard must see "no series" and proceed with a 0.0 baseline.
        patch(
            "custom_components.ratio.coordinator.async_get_last_sum",
            new=AsyncMock(return_value=None),
        ),
    ):
        result = await history.async_import_window(begin_time=begin, end_time=end)

    assert result == {serial: 1}
    call = client.session_history.await_args
    assert call is not None
    assert call.kwargs["serial_number"] == serial
    assert call.kwargs["begin_time"] == int(begin.timestamp())
    assert call.kwargs["end_time"] == int(end.timestamp())
    mock_import.assert_awaited()
    # Strengthened assertion (issue #84): the actual starting_total argument
    # passed to async_import_sessions must be 0.0 -- not merely "was awaited".
    assert mock_import.await_args is not None
    assert mock_import.await_args.args[3] == 0.0


@pytest.mark.asyncio
async def test_history_coordinator_async_import_window_rejects_overlap(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """async_import_window must raise before any work when begin_time predates baseline."""
    from aioratio.models import ChargerOverview

    entry = setup_integration
    client = mock_ratio_client.return_value
    history = entry.runtime_data.history_coordinator
    coordinator = entry.runtime_data.coordinator

    serial = "SN-OVERLAP"
    # Seed the live baseline so begin_time below predates it.
    history._last_imported_end_time = {serial: 1_700_000_000}

    from custom_components.ratio.coordinator import RatioData

    coordinator.async_set_updated_data(
        RatioData(
            chargers={serial: ChargerOverview.from_dict({"serialNumber": serial})}
        )
    )

    client.session_history = AsyncMock()

    begin = datetime(2023, 11, 1, tzinfo=UTC)  # epoch ~1_698_796_800, < baseline
    end = datetime(2023, 12, 1, tzinfo=UTC)

    with (
        patch.object(history, "_fetch_all_pages", new=AsyncMock()) as mock_fetch,
        patch(
            "custom_components.ratio.coordinator.async_import_sessions",
            new=AsyncMock(),
        ) as mock_import,
        pytest.raises(ServiceValidationError),
    ):
        await history.async_import_window(begin_time=begin, end_time=end)

    mock_fetch.assert_not_called()
    mock_import.assert_not_called()
    client.session_history.assert_not_called()


@pytest.mark.asyncio
async def test_start_charge_calls_client(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """ratio.start_charge should call client.start_charge for the device."""
    entry = setup_integration
    client = mock_ratio_client.return_value

    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "SN-START")},
    )

    await hass.services.async_call(
        DOMAIN,
        "start_charge",
        {"device_id": device.id},
        blocking=True,
    )

    client.start_charge.assert_awaited_once()
    args = client.start_charge.await_args.args
    assert args[0] == "SN-START"


@pytest.mark.asyncio
async def test_start_charge_with_vehicle_id(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """ratio.start_charge should pass vehicle_id when provided."""
    entry = setup_integration
    client = mock_ratio_client.return_value

    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "SN-VEH")},
    )

    await hass.services.async_call(
        DOMAIN,
        "start_charge",
        {"device_id": device.id, "vehicle_id": "v1"},
        blocking=True,
    )

    client.start_charge.assert_awaited_once()
    _, kwargs = client.start_charge.await_args
    assert kwargs.get("vehicle_id") == "v1"


@pytest.mark.asyncio
async def test_start_charge_uses_preferred_vehicle(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """ratio.start_charge should use preferred_vehicle when no explicit vehicle_id."""
    entry = setup_integration
    client = mock_ratio_client.return_value
    coordinator = entry.runtime_data.coordinator
    # The vehicle must exist on the account, or it counts as deleted.
    client.vehicles.return_value = [Vehicle(vehicle_id="pref-v1")]
    await coordinator.async_refresh()
    coordinator.preferred_vehicle["SN-PREF"] = "pref-v1"

    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "SN-PREF")},
    )

    await hass.services.async_call(
        DOMAIN,
        "start_charge",
        {"device_id": device.id},
        blocking=True,
    )

    client.start_charge.assert_awaited_once()
    _, kwargs = client.start_charge.await_args
    assert kwargs.get("vehicle_id") == "pref-v1"


async def test_start_charge_omits_deleted_preferred_vehicle(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    client = mock_ratio_client.return_value
    coordinator = setup_integration.runtime_data.coordinator
    client.vehicles.return_value = [Vehicle(vehicle_id="other")]
    await coordinator.async_refresh()
    coordinator.preferred_vehicle["SN-GONE"] = "gone"
    device_id = _add_charger(device_registry, setup_integration, "SN-GONE")

    await hass.services.async_call(
        DOMAIN, "start_charge", {"device_id": device_id}, blocking=True
    )

    assert client.start_charge.await_args.kwargs == {}


@pytest.mark.asyncio
async def test_stop_charge_calls_client(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """ratio.stop_charge should call client.stop_charge for the device."""
    entry = setup_integration
    client = mock_ratio_client.return_value

    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "SN-STOP")},
    )

    await hass.services.async_call(
        DOMAIN,
        "stop_charge",
        {"device_id": device.id},
        blocking=True,
    )

    client.stop_charge.assert_awaited_once()
    args = client.stop_charge.await_args.args
    assert args[0] == "SN-STOP"


@pytest.mark.asyncio
async def test_resolve_serials_unknown_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
) -> None:
    """_resolve_serials should raise for an unknown device_id."""
    call = MagicMock()
    call.data = {"device_id": "nonexistent-device-id"}

    with pytest.raises(ServiceValidationError):
        _resolve_serials(hass, call)


@pytest.mark.asyncio
async def test_resolve_serials_non_ratio_device(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    setup_integration: MockConfigEntry,
) -> None:
    """_resolve_serials should raise for a device without ratio identifiers."""
    entry = setup_integration
    device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={("other_integration", "SERIAL")},
    )

    call = MagicMock()
    call.data = {"device_id": device.id}

    with pytest.raises(ServiceValidationError):
        _resolve_serials(hass, call)


@pytest.mark.asyncio
async def test_add_vehicle_rate_limit_error(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """add_vehicle should raise HomeAssistantError on rate limit."""
    from aioratio.exceptions import RatioRateLimitError

    client = mock_ratio_client.return_value
    client.add_vehicle = AsyncMock(side_effect=RatioRateLimitError("too fast"))

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_ADD_VEHICLE,
            {"vehicle_name": "Test"},
            blocking=True,
            return_response=True,
        )


@pytest.mark.asyncio
async def test_add_vehicle_connection_error(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """add_vehicle should raise HomeAssistantError on connection error."""
    from aioratio.exceptions import RatioConnectionError

    client = mock_ratio_client.return_value
    client.add_vehicle = AsyncMock(side_effect=RatioConnectionError("timeout"))

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_ADD_VEHICLE,
            {"vehicle_name": "Test"},
            blocking=True,
            return_response=True,
        )


@pytest.mark.asyncio
async def test_add_vehicle_api_error(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """add_vehicle should raise HomeAssistantError on API error."""
    from aioratio.exceptions import RatioApiError

    client = mock_ratio_client.return_value
    client.add_vehicle = AsyncMock(side_effect=RatioApiError("server error"))

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_ADD_VEHICLE,
            {"vehicle_name": "Test"},
            blocking=True,
            return_response=True,
        )


@pytest.mark.asyncio
async def test_remove_vehicle_rate_limit_error(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """remove_vehicle should raise HomeAssistantError on rate limit."""
    from aioratio.exceptions import RatioRateLimitError

    client = mock_ratio_client.return_value
    client.remove_vehicle = AsyncMock(side_effect=RatioRateLimitError("too fast"))

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_REMOVE_VEHICLE,
            {"vehicle_id": "v1"},
            blocking=True,
        )


@pytest.mark.asyncio
async def test_remove_vehicle_connection_error(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """remove_vehicle should raise HomeAssistantError on connection error."""
    from aioratio.exceptions import RatioConnectionError

    client = mock_ratio_client.return_value
    client.remove_vehicle = AsyncMock(side_effect=RatioConnectionError("timeout"))

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_REMOVE_VEHICLE,
            {"vehicle_id": "v1"},
            blocking=True,
        )


@pytest.mark.asyncio
async def test_remove_vehicle_api_error(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """remove_vehicle should raise HomeAssistantError on API error."""
    from aioratio.exceptions import RatioApiError

    client = mock_ratio_client.return_value
    client.remove_vehicle = AsyncMock(side_effect=RatioApiError("server error"))

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_REMOVE_VEHICLE,
            {"vehicle_id": "v1"},
            blocking=True,
        )


@pytest.mark.asyncio
async def test_import_session_history_rate_limit_error(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """import_session_history should raise HomeAssistantError on rate limit."""
    from aioratio.exceptions import RatioRateLimitError

    entry = setup_integration
    history = entry.runtime_data.history_coordinator

    with (
        patch.object(
            history,
            "async_import_window",
            new=AsyncMock(side_effect=RatioRateLimitError("too fast")),
        ),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_IMPORT_SESSION_HISTORY,
            {"begin_time": "2023-11-01T00:00:00+00:00"},
            blocking=True,
            return_response=True,
        )


@pytest.mark.asyncio
async def test_import_session_history_connection_error(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
) -> None:
    """import_session_history should raise HomeAssistantError on connection error."""
    from aioratio.exceptions import RatioConnectionError

    entry = setup_integration
    history = entry.runtime_data.history_coordinator

    with (
        patch.object(
            history,
            "async_import_window",
            new=AsyncMock(side_effect=RatioConnectionError("timeout")),
        ),
        pytest.raises(HomeAssistantError),
    ):
        await hass.services.async_call(
            DOMAIN,
            SERVICE_IMPORT_SESSION_HISTORY,
            {"begin_time": "2023-11-01T00:00:00+00:00"},
            blocking=True,
            return_response=True,
        )


# ---------------------------------------------------------------------------
# Schema acceptance: device_id forms
# ---------------------------------------------------------------------------


def test_start_charge_schema_accepts_string_and_list() -> None:
    """START_CHARGE_SCHEMA should accept both single-string and list device_id."""
    from custom_components.ratio.services import START_CHARGE_SCHEMA

    # Single string is accepted.
    START_CHARGE_SCHEMA({"device_id": "dev1"})
    # Single-item list is accepted.
    START_CHARGE_SCHEMA({"device_id": ["dev1"]})
    # Multi-item list is accepted at the schema level (handler decides).
    START_CHARGE_SCHEMA({"device_id": ["dev1", "dev2"]})


def test_reconfigure_wifi_schema_accepts_string_and_list() -> None:
    """RECONFIGURE_WIFI_SCHEMA should accept the same shapes as the others."""
    from custom_components.ratio.services import RECONFIGURE_WIFI_SCHEMA

    RECONFIGURE_WIFI_SCHEMA({"device_id": "dev1", "ssid": "net"})
    RECONFIGURE_WIFI_SCHEMA({"device_id": ["dev1"], "ssid": "net"})
    RECONFIGURE_WIFI_SCHEMA({"device_id": ["dev1", "dev2"], "ssid": "net"})


def test_ble_probe_schema_accepts_string_and_list() -> None:
    from custom_components.ratio.services import BLE_PROBE_SCHEMA

    BLE_PROBE_SCHEMA({"device_id": "dev1"})
    BLE_PROBE_SCHEMA({"device_id": ["dev1"]})
    BLE_PROBE_SCHEMA({"device_id": ["dev1", "dev2"]})


# ---------------------------------------------------------------------------
# Single-device handler enforcement
# ---------------------------------------------------------------------------


def test_require_single_device_passes_single_pair() -> None:
    from custom_components.ratio.services import _require_single_device

    pair = _require_single_device([("entry", "SN001")], "ratio.reconfigure_wifi")
    assert pair == ("entry", "SN001")


def test_require_single_device_rejects_multiple_pairs() -> None:
    from custom_components.ratio.services import _require_single_device

    with pytest.raises(ServiceValidationError):
        _require_single_device(
            [("entry", "SN001"), ("entry", "SN002")], "ratio.reconfigure_wifi"
        )


def test_require_single_device_rejects_empty_list() -> None:
    """An empty device_id list must raise rather than IndexError on pairs[0]."""
    from custom_components.ratio.services import _require_single_device

    with pytest.raises(ServiceValidationError):
        _require_single_device([], "ratio.reconfigure_wifi")


# ---------------------------------------------------------------------------
# Charge commands go through the coordinator contract.
# ---------------------------------------------------------------------------


def _add_charger(
    device_registry: dr.DeviceRegistry, entry: MockConfigEntry, serial: str
) -> str:
    return device_registry.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, serial)}
    ).id


@pytest.mark.parametrize(
    ("service", "explicit", "preferred", "start", "sent"),
    [
        ("start_charge", "v-call", "v-pref", True, "v-call"),
        ("start_charge", None, "v-pref", True, "v-pref"),
        ("start_charge", None, None, True, None),
        ("stop_charge", None, "v-pref", False, None),
    ],
)
async def test_charge_services_use_coordinator_charge_command(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    setup_integration: MockConfigEntry,
    service: str,
    explicit: str | None,
    preferred: str | None,
    start: bool,
    sent: str | None,
) -> None:
    coordinator = setup_integration.runtime_data.coordinator
    device_id = _add_charger(device_registry, setup_integration, "SN-CMD")
    data = {"device_id": device_id}
    if explicit:
        data["vehicle_id"] = explicit

    with (
        patch.object(coordinator, "async_charge_command", new=AsyncMock()) as cmd,
        patch.object(coordinator, "start_vehicle_id", return_value=preferred),
    ):
        await hass.services.async_call(DOMAIN, service, data, blocking=True)

    cmd.assert_awaited_once()
    assert cmd.await_args.args == ("SN-CMD",)
    assert cmd.await_args.kwargs["start"] is start
    assert cmd.await_args.kwargs.get("vehicle_id") == sent


# ---------------------------------------------------------------------------
# device_id targeting
# ---------------------------------------------------------------------------

_DEVICE_SERVICES = [
    ("start_charge", "start_charge", {}),
    ("stop_charge", "stop_charge", {}),
    (
        "set_schedule",
        "set_charge_schedule",
        {"slots": [{"start": "01:00", "end": "02:00", "days": ["mon"]}]},
    ),
]


@pytest.mark.parametrize(("service", "method", "extra"), _DEVICE_SERVICES)
@pytest.mark.parametrize("via", ["target", "data"])
async def test_device_id_via_target_or_data(
    hass: HomeAssistant,
    device_registry: dr.DeviceRegistry,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
    service: str,
    method: str,
    extra: dict,
    via: str,
) -> None:
    """Automations written with either form keep working."""
    device_id = _add_charger(device_registry, setup_integration, "SN-T")
    kwargs: dict = {"blocking": True}
    data = dict(extra)
    if via == "target":
        kwargs["target"] = {"device_id": device_id}
    else:
        data["device_id"] = device_id

    await hass.services.async_call(DOMAIN, service, data, **kwargs)

    getattr(mock_ratio_client.return_value, method).assert_awaited_once()


@pytest.mark.parametrize(("service", "method", "extra"), _DEVICE_SERVICES)
async def test_empty_device_list_is_rejected(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
    service: str,
    method: str,
    extra: dict,
) -> None:
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN, service, {**extra, "device_id": []}, blocking=True
        )
    assert err.value.translation_key == "no_device_selected"
    getattr(mock_ratio_client.return_value, method).assert_not_awaited()


@pytest.mark.parametrize("service", ["start_charge", "stop_charge", "set_schedule"])
def test_services_yaml_offers_only_ratio_devices(service: str) -> None:
    """``target:`` would offer entities and areas that the schema rejects."""
    spec = load_yaml_dict(
        str(Path(services_module.__file__).with_name("services.yaml"))
    )
    definition = spec[service]
    assert "target" not in definition
    field = definition["fields"]["device_id"]
    assert field["required"] is True
    assert field["selector"] == {"device": {"integration": DOMAIN, "multiple": True}}


# ---------------------------------------------------------------------------
# Auth errors and naive datetimes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("service", "data", "patched", "response"),
    [
        ("add_vehicle", {"vehicle_name": "x"}, "add_vehicle", True),
        ("remove_vehicle", {"vehicle_id": "v"}, "remove_vehicle", False),
        (
            "import_session_history",
            {"begin_time": "2026-01-01 00:00:00"},
            None,
            False,
        ),
    ],
)
async def test_auth_error_is_reported_as_command_failed(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    mock_ratio_client: MagicMock,
    service: str,
    data: dict,
    patched: str | None,
    response: bool,
) -> None:
    error = RatioAuthError("rejected")
    history = setup_integration.runtime_data.history_coordinator
    if patched:
        getattr(mock_ratio_client.return_value, patched).side_effect = error

    with (
        patch.object(history, "async_import_window", AsyncMock(side_effect=error)),
        pytest.raises(HomeAssistantError) as err,
    ):
        await hass.services.async_call(
            DOMAIN, service, data, blocking=True, return_response=response
        )
    assert err.value.translation_key == "command_failed"


async def test_import_session_history_reads_naive_times_in_ha_timezone(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
) -> None:
    # Kolkata is UTC+05:30, which no test runner's process timezone matches by
    # accident; aware values keep their own offset.
    await hass.config.async_set_time_zone("Asia/Kolkata")
    history = setup_integration.runtime_data.history_coordinator

    with patch.object(
        history, "async_import_window", AsyncMock(return_value={})
    ) as window:
        await hass.services.async_call(
            DOMAIN,
            SERVICE_IMPORT_SESSION_HISTORY,
            {
                "begin_time": "2026-01-01 12:00:00",
                "end_time": "2026-01-02T12:00:00+00:00",
            },
            blocking=True,
        )

    sent = window.await_args.kwargs
    assert (
        sent["begin_time"].timestamp()
        == datetime(2026, 1, 1, 6, 30, tzinfo=UTC).timestamp()
    )
    assert sent["end_time"] == datetime(2026, 1, 2, 12, 0, tzinfo=UTC)
