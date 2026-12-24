"""Diagnostics support for Ratio EV Charging."""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import RatioConfigEntry

TO_REDACT = {
    "email",
    "password",
    "access_token",
    "id_token",
    "refresh_token",
    "device_key",
    "device_password",
    "device_group_key",
    "serial_number",
    "serialNumber",
    "license_plate",
    "licensePlate",
    # Vehicles — user-chosen names and account-unique IDs
    "vehicle_id",
    "vehicleId",
    "vehicle_name",
    "vehicleName",
    # OCPP / network — can leak operator identity and network topology
    "cpms_name",
    "cpmsName",
    "central_system",
    "centralSystem",
    "cpms_url",
    "url",
    "charge_point_identifier",
    "chargePointIdentifier",
    "ssid",
    "address",
    "active_address",
    "gateway",
    "netmask",
}


def _to_jsonable(obj: Any) -> Any:
    """Convert dataclasses (and nested containers) to plain dicts."""
    if is_dataclass(obj) and not isinstance(obj, type):
        return {k: _to_jsonable(v) for k, v in asdict(obj).items()}
    if isinstance(obj, dict):
        return {k: _to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_jsonable(v) for v in obj]
    return obj


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: RatioConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data.coordinator
    # async_redact_data redacts by field name, not by dict key. Coordinator
    # data and ble_coordinators are keyed by charger serial, so emit as a
    # list to avoid leaking serials as top-level keys; serial_number inside
    # each entry is in TO_REDACT and gets redacted normally.
    data = coordinator.data
    chargers = [_to_jsonable(ov) for ov in data.chargers.values()] if data else []
    user_settings = (
        [_to_jsonable(s) for s in data.user_settings.values()] if data else []
    )
    solar_settings = (
        [_to_jsonable(s) for s in data.solar_settings.values()] if data else []
    )
    vehicles = [_to_jsonable(v) for v in data.vehicles] if data else []
    diagnostics_list = (
        [_to_jsonable(d) for d in data.diagnostics.values()] if data else []
    )
    ocpp_settings_list = (
        [_to_jsonable(s) for s in data.ocpp_settings.values()] if data else []
    )
    cpms_options_list = (
        [[_to_jsonable(c) for c in opts] for opts in data.cpms_options.values()]
        if data
        else []
    )

    ble_coordinators: dict[str, Any] = getattr(
        entry.runtime_data, "ble_coordinators", {}
    )
    ble_section = async_redact_data(
        [
            {
                "serial_number": serial,
                "address": ble_coord.address,
                "active_address": ble_coord._active_address,
                "last_poll_successful": ble_coord.last_poll_successful,
                "available": ble_coord.available,
            }
            for serial, ble_coord in ble_coordinators.items()
        ],
        TO_REDACT,
    )

    return {
        "entry_data": async_redact_data(dict(entry.data), TO_REDACT),
        "coordinator_data": async_redact_data(
            {
                "chargers": chargers,
                "user_settings": user_settings,
                "solar_settings": solar_settings,
                "vehicles": vehicles,
                "diagnostics": diagnostics_list,
                "ocpp_settings": ocpp_settings_list,
                "cpms_options": cpms_options_list,
            },
            TO_REDACT,
        ),
        "ble": ble_section,
    }
