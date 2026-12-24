"""Tests for the Ratio charging switch."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aioratio.exceptions import RatioApiError, RatioConnectionError
from aioratio.models import ChargerOverview, Vehicle
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from custom_components.ratio.coordinator import RatioData

SERIAL = "SN001"


def _make_overview(
    serial: str = SERIAL,
    *,
    session_active: bool = False,
    start_allowed: bool = True,
    stop_allowed: bool = False,
    charging_state: str | None = "idle",
    charging_disabled: bool = False,
) -> ChargerOverview:
    return ChargerOverview.from_dict(
        {
            "serialNumber": serial,
            "chargerStatus": {
                "indicators": {
                    "isChargeSessionActive": session_active,
                    "isVehicleConnected": True,
                    "isChargingPaused": False,
                    "errors": [],
                    "isChargingDisabled": charging_disabled,
                    "isChargingAuthorized": True,
                    "isPowerReducedByDso": False,
                    "chargingState": charging_state,
                },
                "isChargeStartAllowed": start_allowed,
                "isChargeStopAllowed": stop_allowed,
            },
        }
    )


def _entity_id(serial: str = SERIAL) -> str:
    return f"switch.ratio_{serial.lower()}_charging"


@pytest.mark.asyncio
async def test_switch_is_on_when_charging(
    hass: HomeAssistant,
    setup_integration,
    mock_ratio_client: MagicMock,
) -> None:
    """Switch reports 'on' when ``chargingState`` is in the active set
    (here: ``Charging``). The session-active flag alone is not sufficient
    — see ``test_switch_is_off_when_session_active_but_not_charging`` for
    the post-stop VehicleDetected case that motivated #37/#39."""
    entry = setup_integration
    coordinator = entry.runtime_data.coordinator

    ov = _make_overview(
        session_active=True, stop_allowed=True, charging_state="Charging"
    )
    coordinator.async_set_updated_data(RatioData(chargers={SERIAL: ov}))
    await hass.async_block_till_done()

    state = hass.states.get(_entity_id())
    assert state is not None
    assert state.state == "on"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "charging_state",
    ["VehicleDetected", "Standby", "Disabled", "Offline", "NoPower", "Error"],
)
async def test_switch_is_off_when_session_active_but_not_charging(
    hass: HomeAssistant,
    setup_integration,
    mock_ratio_client: MagicMock,
    charging_state: str,
) -> None:
    """Switch reports 'off' whenever current is not flowing, even if a
    session record is still open on the cloud side.

    Regression test for #37: after the user stopped charging mid-session
    the charger transitioned Charging -> VehicleDetected while the cloud
    kept reporting ``isChargeSessionActive=true``. The switch used to
    bounce back to 'on' on the next poll, then refused to be turned off
    because ``isChargeStopAllowed=false`` in VehicleDetected.
    """
    entry = setup_integration
    coordinator = entry.runtime_data.coordinator

    ov = _make_overview(
        session_active=True,
        start_allowed=True,
        stop_allowed=False,
        charging_state=charging_state,
    )
    coordinator.async_set_updated_data(RatioData(chargers={SERIAL: ov}))
    await hass.async_block_till_done()

    state = hass.states.get(_entity_id())
    assert state is not None
    assert state.state == "off"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "charging_state", ["Charging", "ChargingWithVentilation", "PausedByEVSE"]
)
async def test_switch_is_on_for_all_charging_states(
    hass: HomeAssistant,
    setup_integration,
    mock_ratio_client: MagicMock,
    charging_state: str,
) -> None:
    """Switch reports 'on' for any charging-flavoured state, matching the
    Android app's power-display logic."""
    entry = setup_integration
    coordinator = entry.runtime_data.coordinator

    ov = _make_overview(
        session_active=True, stop_allowed=True, charging_state=charging_state
    )
    coordinator.async_set_updated_data(RatioData(chargers={SERIAL: ov}))
    await hass.async_block_till_done()

    state = hass.states.get(_entity_id())
    assert state is not None
    assert state.state == "on"


@pytest.mark.asyncio
async def test_switch_is_off_when_not_charging(
    hass: HomeAssistant,
    setup_integration,
    mock_ratio_client: MagicMock,
) -> None:
    """Switch reports 'off' when no charge session is active."""
    entry = setup_integration
    coordinator = entry.runtime_data.coordinator

    ov = _make_overview(session_active=False, start_allowed=True)
    coordinator.async_set_updated_data(RatioData(chargers={SERIAL: ov}))
    await hass.async_block_till_done()

    state = hass.states.get(_entity_id())
    assert state is not None
    assert state.state == "off"


@pytest.mark.asyncio
async def test_switch_turn_on_calls_start_charge(
    hass: HomeAssistant,
    setup_integration,
    mock_ratio_client: MagicMock,
) -> None:
    """Turning switch on should call client.start_charge."""
    entry = setup_integration
    coordinator = entry.runtime_data.coordinator
    client = mock_ratio_client.return_value

    ov = _make_overview(session_active=False, start_allowed=True)
    coordinator.async_set_updated_data(RatioData(chargers={SERIAL: ov}))
    await hass.async_block_till_done()

    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": _entity_id()},
        blocking=True,
    )
    client.start_charge.assert_awaited_once()


@pytest.mark.asyncio
async def test_switch_turn_on_with_preferred_vehicle(
    hass: HomeAssistant,
    setup_integration,
    mock_ratio_client: MagicMock,
) -> None:
    """Turn on should pass vehicle_id when preferred_vehicle is set."""
    entry = setup_integration
    coordinator = entry.runtime_data.coordinator
    client = mock_ratio_client.return_value

    coordinator.preferred_vehicle[SERIAL] = "vehicle_123"
    ov = _make_overview(session_active=False, start_allowed=True)
    vehicles = [Vehicle(vehicle_id="vehicle_123", vehicle_name="My EV")]
    client.vehicles.return_value = vehicles
    coordinator.async_set_updated_data(
        RatioData(chargers={SERIAL: ov}, vehicles=vehicles)
    )
    await hass.async_block_till_done()

    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": _entity_id()},
        blocking=True,
    )
    client.start_charge.assert_awaited_once()
    _, kwargs = client.start_charge.call_args
    assert kwargs.get("vehicle_id") == "vehicle_123"


@pytest.mark.asyncio
async def test_switch_turn_on_not_allowed_raises(
    hass: HomeAssistant,
    setup_integration,
    mock_ratio_client: MagicMock,
) -> None:
    """Turn on should raise HomeAssistantError when start not allowed."""
    entry = setup_integration
    coordinator = entry.runtime_data.coordinator

    ov = _make_overview(
        session_active=False,
        start_allowed=False,
        charging_state="waiting",
    )
    mock_ratio_client.return_value.chargers_overview.return_value = [ov]
    coordinator.async_set_updated_data(RatioData(chargers={SERIAL: ov}))
    await hass.async_block_till_done()

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "switch",
            "turn_on",
            {"entity_id": _entity_id()},
            blocking=True,
        )


@pytest.mark.asyncio
async def test_switch_turn_on_noop_when_already_on(
    hass: HomeAssistant,
    setup_integration,
    mock_ratio_client: MagicMock,
) -> None:
    """Turn on should be a no-op when already charging."""
    entry = setup_integration
    coordinator = entry.runtime_data.coordinator
    client = mock_ratio_client.return_value

    ov = _make_overview(
        session_active=True, stop_allowed=True, charging_state="Charging"
    )
    mock_ratio_client.return_value.chargers_overview.return_value = [ov]
    coordinator.async_set_updated_data(RatioData(chargers={SERIAL: ov}))
    await hass.async_block_till_done()

    await hass.services.async_call(
        "switch",
        "turn_on",
        {"entity_id": _entity_id()},
        blocking=True,
    )
    client.start_charge.assert_not_awaited()


@pytest.mark.asyncio
async def test_switch_turn_off_calls_stop_charge(
    hass: HomeAssistant,
    setup_integration,
    mock_ratio_client: MagicMock,
) -> None:
    """Turning switch off should call client.stop_charge."""
    entry = setup_integration
    coordinator = entry.runtime_data.coordinator
    client = mock_ratio_client.return_value

    ov = _make_overview(
        session_active=True, stop_allowed=True, charging_state="Charging"
    )
    coordinator.async_set_updated_data(RatioData(chargers={SERIAL: ov}))
    await hass.async_block_till_done()

    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": _entity_id()},
        blocking=True,
    )
    client.stop_charge.assert_awaited_once()


@pytest.mark.asyncio
async def test_switch_turn_off_not_allowed_raises(
    hass: HomeAssistant,
    setup_integration,
    mock_ratio_client: MagicMock,
) -> None:
    """Turn off should raise HomeAssistantError when stop not allowed."""
    entry = setup_integration
    coordinator = entry.runtime_data.coordinator

    ov = _make_overview(
        session_active=True,
        stop_allowed=False,
        charging_state="Charging",
    )
    mock_ratio_client.return_value.chargers_overview.return_value = [ov]
    coordinator.async_set_updated_data(RatioData(chargers={SERIAL: ov}))
    await hass.async_block_till_done()

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "switch",
            "turn_off",
            {"entity_id": _entity_id()},
            blocking=True,
        )


@pytest.mark.asyncio
async def test_switch_turn_off_noop_when_already_off(
    hass: HomeAssistant,
    setup_integration,
    mock_ratio_client: MagicMock,
) -> None:
    """Turn off should be a no-op when not charging."""
    entry = setup_integration
    coordinator = entry.runtime_data.coordinator
    client = mock_ratio_client.return_value

    ov = _make_overview(session_active=False, start_allowed=True)
    mock_ratio_client.return_value.chargers_overview.return_value = [ov]
    coordinator.async_set_updated_data(RatioData(chargers={SERIAL: ov}))
    await hass.async_block_till_done()

    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": _entity_id()},
        blocking=True,
    )
    client.stop_charge.assert_not_awaited()


@pytest.mark.asyncio
async def test_switch_unavailable_when_no_data(
    hass: HomeAssistant,
    setup_integration,
    mock_ratio_client: MagicMock,
) -> None:
    """Switch should be unavailable when coordinator has no data."""
    entry = setup_integration
    coordinator = entry.runtime_data.coordinator

    # Push a charger first so the entity is created
    ov = _make_overview(session_active=False)
    coordinator.async_set_updated_data(RatioData(chargers={SERIAL: ov}))
    await hass.async_block_till_done()

    # Then set data to None
    coordinator.async_set_updated_data(None)
    await hass.async_block_till_done()

    state = hass.states.get(_entity_id())
    assert state is not None
    assert state.state == "unavailable"


@pytest.mark.asyncio
async def test_switch_unknown_when_charging_state_missing(
    hass: HomeAssistant,
    setup_integration,
    mock_ratio_client: MagicMock,
) -> None:
    """``chargingState=null`` (transient empty cloud payload) reports
    ``unknown`` rather than ``off``. Codex review feedback on #39: returning
    a confident ``off`` from missing data would lie to the user."""
    entry = setup_integration
    coordinator = entry.runtime_data.coordinator

    ov = _make_overview(session_active=False, charging_state=None)
    coordinator.async_set_updated_data(RatioData(chargers={SERIAL: ov}))
    await hass.async_block_till_done()

    state = hass.states.get(_entity_id())
    assert state is not None
    assert state.state == "unknown"


@pytest.mark.asyncio
async def test_switch_off_when_charging_disabled_overrides_active_state(
    hass: HomeAssistant,
    setup_integration,
    mock_ratio_client: MagicMock,
) -> None:
    """``isChargingDisabled=true`` forces ``off`` even if the cloud reports
    ``chargingState=Charging``. Mirrors the Android domain model's
    Disabled-before-raw-state derivation in ``ChargerStatusModel.java:385``
    — the cloud occasionally emits a stale active state during an
    administratively-disabled window."""
    entry = setup_integration
    coordinator = entry.runtime_data.coordinator

    ov = _make_overview(
        session_active=True,
        charging_state="Charging",
        charging_disabled=True,
        stop_allowed=False,
    )
    coordinator.async_set_updated_data(RatioData(chargers={SERIAL: ov}))
    await hass.async_block_till_done()

    state = hass.states.get(_entity_id())
    assert state is not None
    assert state.state == "off"


@pytest.mark.asyncio
async def test_switch_unavailable_when_charger_missing(
    hass: HomeAssistant,
    setup_integration,
    mock_ratio_client: MagicMock,
) -> None:
    """Switch should be unavailable when charger disappears from data."""
    entry = setup_integration
    coordinator = entry.runtime_data.coordinator

    ov = _make_overview(session_active=False)
    coordinator.async_set_updated_data(RatioData(chargers={SERIAL: ov}))
    await hass.async_block_till_done()

    # Remove the charger from data
    coordinator.async_set_updated_data(RatioData(chargers={}))
    await hass.async_block_till_done()

    state = hass.states.get(_entity_id())
    assert state is not None
    assert state.state == "unavailable"


# ---------------------------------------------------------------------------
# A stale cache must never drop or refuse a command
# ---------------------------------------------------------------------------


@pytest.fixture
def no_retry_sleep() -> Generator[None]:
    """Skip the coordinator's jittered pause before its one retry."""
    with patch("custom_components.ratio.coordinator.asyncio.sleep", new=AsyncMock()):
        yield


async def _load(
    hass: HomeAssistant, entry, client: MagicMock, ov: ChargerOverview
) -> None:
    """Make ``ov`` both the cloud's answer and the cached state."""
    client.chargers_overview.return_value = [ov]
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    client.chargers_overview.reset_mock()


async def _call(hass: HomeAssistant, service: str) -> None:
    await hass.services.async_call(
        "switch", service, {"entity_id": _entity_id()}, blocking=True
    )


def _charging() -> ChargerOverview:
    return _make_overview(
        charging_state="Charging", start_allowed=False, stop_allowed=True
    )


def _idle() -> ChargerOverview:
    return _make_overview(
        charging_state="VehicleDetected", start_allowed=True, stop_allowed=False
    )


def _started_idle(**kwargs) -> ChargerOverview:
    """Started, but the car draws nothing, e.g. because it is full.

    As read from a live charger on 2026-12-24. After a stop only the two
    allowed flags changed: chargingState and isChargeSessionActive did not.
    """
    return _make_overview(
        **{
            "charging_state": "VehicleDetected",
            "session_active": True,
            "start_allowed": False,
            "stop_allowed": True,
            **kwargs,
        }
    )


def _unplugged() -> ChargerOverview:
    return _make_overview(
        charging_state="Standby", start_allowed=False, stop_allowed=False
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("before", "services", "expected"),
    [
        (_idle(), ("turn_on", "turn_off"), ["start", "stop"]),
        (_charging(), ("turn_off", "turn_on"), ["stop", "start"]),
        (_idle(), ("turn_on", "turn_off", "turn_on"), ["start", "stop", "start"]),
    ],
)
async def test_opposite_command_is_sent_while_the_cloud_lags(
    hass: HomeAssistant,
    setup_integration,
    mock_ratio_client: MagicMock,
    before: ChargerOverview,
    services: tuple[str, ...],
    expected: list[str],
) -> None:
    """The cloud still reports the pre-command state, so nothing may use it."""
    client = mock_ratio_client.return_value
    sent: list[str] = []
    client.start_charge.side_effect = lambda *_a, **_k: sent.append("start")
    client.stop_charge.side_effect = lambda *_a, **_k: sent.append("stop")
    await _load(hass, setup_integration, client, before)

    for service in services:
        await _call(hass, service)

    assert sent == expected
    client.chargers_overview.assert_not_awaited()


@pytest.mark.asyncio
async def test_opposite_command_is_sent_after_a_failed_command(
    hass: HomeAssistant, setup_integration, mock_ratio_client: MagicMock
) -> None:
    """A start that timed out may still have landed; the stop must go out."""
    client = mock_ratio_client.return_value
    await _load(hass, setup_integration, client, _idle())
    client.start_charge.side_effect = RatioConnectionError("timeout")

    with pytest.raises(HomeAssistantError):
        await _call(hass, "turn_on")
    await _call(hass, "turn_off")

    client.stop_charge.assert_awaited_once()


@pytest.mark.asyncio
async def test_simultaneous_on_and_off_are_both_sent_in_order(
    hass: HomeAssistant, setup_integration, mock_ratio_client: MagicMock
) -> None:
    client = mock_ratio_client.return_value
    sent: list[str] = []

    async def _start(*_args, **_kwargs) -> None:
        await asyncio.sleep(0)
        sent.append("start")

    client.start_charge.side_effect = _start
    client.stop_charge.side_effect = lambda *_a, **_k: sent.append("stop")
    await _load(hass, setup_integration, client, _idle())

    await asyncio.gather(_call(hass, "turn_on"), _call(hass, "turn_off"))

    assert sent == ["start", "stop"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cached", "fresh", "service", "method"),
    [
        pytest.param(_unplugged(), _idle(), "turn_on", "start_charge", id="plugged-in"),
        pytest.param(_charging(), _idle(), "turn_on", "start_charge", id="stopped"),
        pytest.param(_idle(), _charging(), "turn_off", "stop_charge", id="started"),
    ],
)
async def test_a_stale_cache_is_reread_before_skipping_or_refusing(
    hass: HomeAssistant,
    setup_integration,
    mock_ratio_client: MagicMock,
    cached: ChargerOverview,
    fresh: ChargerOverview,
    service: str,
    method: str,
) -> None:
    """The charger changed since the last poll (app, cable, RFID)."""
    client = mock_ratio_client.return_value
    await _load(hass, setup_integration, client, cached)
    client.chargers_overview.return_value = [fresh]

    await _call(hass, service)

    getattr(client, method).assert_awaited_once()
    assert client.chargers_overview.await_count == 1


@pytest.mark.asyncio
async def test_turn_off_stops_a_started_session_that_draws_nothing(
    hass: HomeAssistant, setup_integration, mock_ratio_client: MagicMock
) -> None:
    """The switch shows off, but the car could still begin charging later."""
    client = mock_ratio_client.return_value
    await _load(hass, setup_integration, client, _started_idle())
    state = hass.states.get(_entity_id())
    assert state is not None
    assert state.state == "off"

    await _call(hass, "turn_off")

    client.stop_charge.assert_awaited_once()


@pytest.mark.asyncio
async def test_turn_on_restarts_a_stopped_session_that_is_still_open(
    hass: HomeAssistant, setup_integration, mock_ratio_client: MagicMock
) -> None:
    """The session stays active after a stop, so it is no proof of a start."""
    client = mock_ratio_client.return_value
    stopped = _started_idle(start_allowed=True, stop_allowed=False)
    await _load(hass, setup_integration, client, stopped)

    await _call(hass, "turn_on")

    client.start_charge.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ov", "service"),
    [
        (_charging(), "turn_on"),
        (_idle(), "turn_off"),
        pytest.param(_started_idle(), "turn_on", id="started-but-idle"),
        pytest.param(
            _started_idle(start_allowed=True, stop_allowed=False),
            "turn_off",
            id="stopped-session-still-open",
        ),
    ],
)
async def test_a_confirmed_noop_reads_once_and_sends_nothing(
    hass: HomeAssistant,
    setup_integration,
    mock_ratio_client: MagicMock,
    ov: ChargerOverview,
    service: str,
) -> None:
    client = mock_ratio_client.return_value
    await _load(hass, setup_integration, client, ov)

    await _call(hass, service)

    assert client.chargers_overview.await_count == 1
    client.start_charge.assert_not_awaited()
    client.stop_charge.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ov", "service", "key"),
    [
        (_unplugged(), "turn_on", "charge_start_not_allowed"),
        pytest.param(
            _started_idle(charging_disabled=True),
            "turn_on",
            "charge_start_not_allowed",
            id="disabled",
        ),
        pytest.param(
            _started_idle(charging_state="Error"),
            "turn_on",
            "charge_start_not_allowed",
            id="error",
        ),
        (
            _make_overview(charging_state="Charging", stop_allowed=False),
            "turn_off",
            "charge_stop_not_allowed",
        ),
    ],
)
async def test_a_confirmed_refusal_raises_the_existing_error(
    hass: HomeAssistant,
    setup_integration,
    mock_ratio_client: MagicMock,
    ov: ChargerOverview,
    service: str,
    key: str,
) -> None:
    client = mock_ratio_client.return_value
    await _load(hass, setup_integration, client, ov)

    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, service)

    assert err.value.translation_key == key
    assert client.chargers_overview.await_count == 1
    client.start_charge.assert_not_awaited()
    client.stop_charge.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ov", "service", "method"),
    [
        (_unplugged(), "turn_on", "start_charge"),
        (_idle(), "turn_off", "stop_charge"),
    ],
)
@pytest.mark.parametrize("graced", [True, False])
async def test_an_unverifiable_cache_sends_the_command(
    hass: HomeAssistant,
    setup_integration,
    mock_ratio_client: MagicMock,
    no_retry_sleep: None,
    ov: ChargerOverview,
    service: str,
    method: str,
    graced: bool,
) -> None:
    """Neither a graced (stale) nor a failed read may justify a skip."""
    client = mock_ratio_client.return_value
    await _load(hass, setup_integration, client, ov)
    client.chargers_overview.side_effect = RatioApiError(
        "boom", status=500 if graced else 400
    )

    await _call(hass, service)

    coordinator = setup_integration.runtime_data.coordinator
    assert coordinator.last_update_stale is graced
    assert coordinator.last_update_success is graced
    getattr(client, method).assert_awaited_once()


@pytest.mark.asyncio
async def test_a_command_sent_elsewhere_during_the_reread_distrusts_it(
    hass: HomeAssistant, setup_integration, mock_ratio_client: MagicMock
) -> None:
    """``ratio.start_charge`` may land while the switch is re-reading."""
    client = mock_ratio_client.return_value
    coordinator = setup_integration.runtime_data.coordinator
    await _load(hass, setup_integration, client, _idle())

    async def _overview_during_start() -> list[ChargerOverview]:
        await coordinator.async_charge_command(SERIAL, start=True)
        return [_idle()]

    client.chargers_overview.side_effect = _overview_during_start

    await _call(hass, "turn_off")

    client.stop_charge.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_deleted_preferred_vehicle_is_not_sent(
    hass: HomeAssistant, setup_integration, mock_ratio_client: MagicMock
) -> None:
    client = mock_ratio_client.return_value
    coordinator = setup_integration.runtime_data.coordinator
    await _load(hass, setup_integration, client, _idle())
    await coordinator.async_set_preferred_vehicle(SERIAL, "deleted")

    await _call(hass, "turn_on")

    client.start_charge.assert_awaited_once_with(SERIAL)
