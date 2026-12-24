# Ratio EV Charging — Home Assistant Integration

Home Assistant integration for [Ratio](https://www.ratio-electric.com/) EV chargers, backed by the [`aioratio`](https://pypi.org/project/aioratio/) async client library.

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![hacs](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://hacs.xyz)
[![CI](https://github.com/aaearon/home-assistant-ratio/actions/workflows/ci.yaml/badge.svg)](https://github.com/aaearon/home-assistant-ratio/actions/workflows/ci.yaml)

Adds your Ratio EV charger(s) to Home Assistant via the same cloud API the official mobile app uses. One integration instance per Ratio account; one HA device per charger, discovered automatically. Entities for live status, energy, and control. Smoke-tested against a real Ratio Solar charger; any cloud-connected Ratio charger should work. Unofficial; not affiliated with Ratio. See [Known limitations](#known-limitations) for caveats.

## Install

### Requirements

Home Assistant **2025.11.0** or newer. The external-statistics metadata this
integration writes requires the recorder's `mean_type` (HA 2025.4+) and
`unit_class` (HA 2025.11+) fields; earlier recorder schemas reject that
payload and the charger's energy statistic silently fails to import.

### HACS (recommended)

1. HACS → three-dot menu → **Custom repositories**.
2. Add `https://github.com/aaearon/home-assistant-ratio` as type **Integration**.
3. Install "Ratio EV Charging".
4. Restart Home Assistant.
5. **Settings → Devices & Services → Add Integration → "Ratio EV Charging"**, enter your Ratio app email + password.

### Manual

Copy `custom_components/ratio/` into your Home Assistant `config/custom_components/` directory and restart. Then add via the UI as above. Home Assistant installs `aioratio[ble]` from PyPI automatically.

To remove: **Settings → Devices & Services → ⋮ → Delete**. Token files and preference storage are cleaned up automatically.

## What you get

One device per charger, with the following entities:

| Platform | Entity | Source |
|---|---|---|
| sensor | `actual_charging_power` (W) | `charge_session_status.actual_charging_power` |
| sensor | `cloud_connection_state` | `cloud_connection_state` |
| sensor | `charging_state` | `charger_status.indicators.charging_state` |
| sensor (diagnostic, disabled by default) | `firmware_update_status` | `charger_firmware_status.firmware_update_status` |
| sensor | `last_session_energy`, `last_session_duration`, `last_session_started_at`, `last_session_ended_at`, `last_session_vehicle` | derived from most recent session in history |
| binary_sensor | `vehicle_connected`, `charging`, `charge_session_active`, `charging_paused`, `error`, `charging_disabled` (with `reason` attribute), `charging_authorized`, `power_reduced_by_dso` | derived from `charger_status.indicators`. `charging` reports whether current is flowing (`chargingState in {Charging, ChargingWithVentilation, PausedByEVSE}`); `charge_session_active` ("Session active") reports the raw cloud `isChargeSessionActive` flag, which stays on through the post-stop VehicleDetected phase. On installs that pre-date this release the new sensor lands at `binary_sensor.ratio_<serial>_charging_2` because the slug is already taken; fresh installs get clean `_charging` / `_session_active` entity IDs. |
| binary_sensor (diagnostic) | `firmware_update_available`, `firmware_update_allowed` | `charger_firmware_status` |
| switch | `charging` | `start_charge` / `stop_charge`. Before skipping or refusing a command (from `is_charge_start_allowed` / `is_charge_stop_allowed`) the charger state is read again; for 60 s after a start or stop, and when that read fails, the command is simply sent. The switch shows whether the car is charging, so it reads `off` while a started session draws nothing (for example a full car); turning it off then still stops that session, and turning it on does nothing |
| select | `charge_mode` | `user_settings.charging_mode` (PUT via `set_user_settings`) |
| select (config) | `start_mode` | `user_settings.start_mode` (PUT via `set_user_settings`, key `startMode`) — options come from the charger's reported `allowedValues`; see [Known limitations](#known-limitations) |
| select (config) | `cable_settings` | `user_settings.cable_settings` (PUT via `set_user_settings`, key `cableSettings`) — options come from the charger's reported `allowedValues`; see [Known limitations](#known-limitations) |
| select | `active_vehicle` | HA-side preference passed to the next `start_charge`, persisted across restarts. `None` clears it; a vehicle deleted from the account is no longer sent |
| number | `sun_on_delay_minutes`, `sun_off_delay_minutes`, `pure_solar_starting_current`, `smart_solar_starting_current` | `solar_settings` (GET/PUT) |
| number | `maximum_charging_current`, `minimum_charging_current` | `user_settings` (GET/PUT) |
| button | `grant_upgrade_permission` | approves queued firmware update jobs |
| sensor (diagnostic) | `cpc_serial_number`, `hardware_type`, `firmware_version` | `diagnostics` endpoint — product info |
| sensor (diagnostic, disabled by default) | `hardware_version`, `connectivity_serial_number`, `connectivity_firmware_version`, `connectivity_hardware_version` | `diagnostics` endpoint — product info |
| sensor (diagnostic) | `wifi_ssid`, `wifi_rssi` (dBm), `connection_medium` | `diagnostics` endpoint — network status |
| sensor (diagnostic, disabled by default) | `wifi_ip`, `ethernet_ip` | `diagnostics` endpoint — network status |
| sensor (diagnostic, disabled by default) | `cpms_name`, `cpms_url` | `diagnostics` endpoint — OCPP status |
| sensor (diagnostic) | `charge_point_identifier` | `installerOcpp` settings |
| binary_sensor (diagnostic) | `wifi_connected`, `ethernet_connected`, `backend_connected`, `ocpp_connected` | `diagnostics` endpoint — connectivity |
| binary_sensor (diagnostic, disabled by default) | `time_synchronized` | `diagnostics` endpoint — only reported by some firmwares |
| sensor (diagnostic, BLE only) | `voltage_phase_1/2/3` (V) | BLE `GetChargerSensorValues` — only available when Bluetooth is enabled |
| sensor (diagnostic, BLE only) | `current_phase_1/2/3` (A) | BLE `GetChargerSensorValues` — only available when Bluetooth is enabled |
| sensor (diagnostic, BLE only) | `ble_protocol_version` | Inspiro IPC Version characteristic — only available when Bluetooth is enabled |
| switch (config) | `ocpp_enabled` | `installerOcpp` settings — `enabled` field |
| select (config) | `cpms` | `installerOcpp` settings — CPMS selection from operator list |
| text (config) | `charge_point_identifier` | `installerOcpp` settings — writable OCPP CPID |
| — | `ratio:energy_<serial>` (external statistic) | long-term energy statistics, imported automatically from session history; `import_session_history` backfills an empty series |

Polling interval defaults to **60 s** (one `chargers_overview()` call per cycle, regardless of how many chargers). A connection error or HTTP 5xx on that call is retried once after a short jittered delay; if it still fails and a previous poll succeeded, one graced cycle serves stale data instead of going unavailable — see [Unavailable is not the same as offline](#unavailable-is-not-the-same-as-offline).

### Services

| Service | Target | Parameters | Response |
|---|---|---|---|
| `ratio.start_charge` | `device_id` | `vehicle_id?` | — |
| `ratio.stop_charge` | `device_id` | — | — |
| `ratio.set_schedule` | `device_id` | `slots` (list of `{start, end, days}`), `enabled?` (default `true`) | — |
| `ratio.add_vehicle` | — | `vehicle_name`, `license_plate?` | `{vehicle_id}` |
| `ratio.remove_vehicle` | — | `vehicle_id` | — |
| `ratio.import_session_history` | — | `begin_time`, `end_time` | `{imported: {serial: count}}` |
| `ratio.reconfigure_wifi` *(BLE only)* | `device_id` | `ssid`, `password?` | — |
| `ratio.ble_probe` *(BLE only, diagnostic)* | `device_id` | — | `{serial, entry_id, local_name, candidates, chosen?, status, error?}` |

`start_charge`, `stop_charge` and `set_schedule` take one or more Ratio chargers (`device_id`, in `data:` or `target:`); an empty selection is an error. Charger commands and settings writes are confirmed by a refresh about 20 s later; `add_vehicle` and `remove_vehicle` request one at once. `import_session_history` reads times without an offset in Home Assistant's time zone.

## Bluetooth (optional)

The charger exposes a BLE GATT service (Inspiro IPC) the mobile app uses alongside the cloud. Enabling BLE per charger adds **per-phase voltage/current sensors** (not available from the cloud at all) and the **`ratio.reconfigure_wifi`** service. Cloud setup is required first; BLE is additive.

### Prerequisites

A Bluetooth adapter on the HA host (or an [ESPHome Bluetooth proxy](https://esphome.io/components/bluetooth_proxy/) in range — best-effort, see caveats below). The charger must be **bonded** (OS-level pairing) with the HA host before HA can connect.

### Bonding the charger (one-time)

On the HA host, pair via OS Bluetooth tools. Example with `bluetoothctl`:

```bash
bluetoothctl
scan on          # wait for RATIO_P<serial> to appear
pair AA:BB:CC:DD:EE:FF
trust AA:BB:CC:DD:EE:FF
scan off
```

The charger advertises as `RATIO_P<serial>` (e.g. `RATIO_P00000000013428`). Use the stable identity address shown after pairing, not the rotating scan MAC.

### Enabling and operating BLE

After pairing, HA shows a **"Discovered: Ratio Charger \<serial\>"** notification under **Settings → Devices & Services**. Click **Configure** to enable; per-phase sensors appear within ~45 s. Disable later via **Configure** on the integration. Per-charger **BLE poll period** (seconds, 1–60, default 3) is exposed in the same Configure dialog — leave at 3 s unless you have a reason to deviate.

Only one BLE central can connect at a time — opening the Ratio mobile app preempts HA, and BLE entities show **unavailable** until the app releases the link and HA reconnects (retries after failed or short connections back off to at most 60 s). If the bond is lost (factory reset, re-pair from phone), HA creates a **Repair issue** with re-bond instructions.

### Bluetooth proxies (ESPHome) — caveats

Pairing via ESPHome proxy is **best-effort**. Constraints:

- **ESPHome firmware.** Active pairing requires **2024.6+** with `bluetooth_proxy: active: true`. Older firmware (`passive: true` only) surfaces as `NotImplementedError` in the HA log.
- **Bond persistence.** Bonds live in the proxy's NVS, not HA. Re-flashing or wiping the proxy drops the bond and re-triggers the Repair issue.
- **Diagnosing failures.** Pairing logs the scanner backend, source, and `proxy=True/False`; failures escalate to `WARNING`. If sensors stay unavailable, enable debug logging and share lines on [issue #27](https://github.com/aaearon/home-assistant-ratio/issues/27):

  ```yaml
  logger:
    default: warning
    logs:
      custom_components.ratio: debug
      aioratio.ble: debug
      homeassistant.components.bluetooth: debug
      bleak: debug
      bleak_esphome: debug
  ```

If the proxy doesn't support active pairing, the cloud path keeps working — disable BLE via **Configure** to clear the Repair issue.

## Automation Example

Start charging when the electricity price drops, if a vehicle is plugged in:

```yaml
automation:
  - alias: "Start EV charging on low price"
    trigger:
      - platform: numeric_state
        entity_id: sensor.electricity_price
        below: 0.10
    condition:
      - condition: state
        entity_id: binary_sensor.ratio_<serial>_vehicle_connected
        state: "on"
    action:
      - service: switch.turn_on
        target:
          entity_id: switch.ratio_<serial>_charging
```

Replace `<serial>` with your charger's serial number (lowercase); find actual entity IDs under **Settings → Devices & Services → Ratio EV Charging → Entities**.

## External control

Third-party controllers — evcc, a Node-RED flow, a hand-written automation — drive the charger through the same entities the UI exposes; there is no separate control API. What follows is what has been confirmed on the reference charger, and, just as importantly, what has not.

### Charge mode is the primary control

`select.<charger>_charge_mode` picks the charger's own control strategy. Its options come from the charger's reported `allowedValues`; the hardcoded `Smart` / `SmartSolar` / `PureSolar` list is only a fallback for when the cloud omits them.

The vendor's own descriptions of the modes are the only authoritative statement of what they do. Quoted verbatim from the decompiled app, `nl.ratio.ev.charger/resources/res/values/strings.xml:95-102`:

| Mode | Vendor description |
|---|---|
| `Basic` | "Uses grid power to charge your vehicle. Load Balancing not active." |
| `Smart` | "Uses grid power to charge your vehicle. Load Balancing will prevent overloading of you home connection." |
| `SmartSolar` | "Your vehicle will be charged immediately with the set SmartSolar minimum current. Charging current will be increased with potential surplus out of the PV system." |
| `PureSolar` | "Your vehicle will be charged using only solar energy. Charging will start as soon as the surplus of PV energy is greater than the set PureSolar minimum current." |

(The typo in the `Smart` string is the vendor's.)

What that establishes: in `SmartSolar` and `PureSolar` the charger runs its own PV-surplus loop and decides the delivered current itself, keyed off a *minimum* current — the values written by `number.<charger>_smart_solar_starting_current` and `number.<charger>_pure_solar_starting_current`. In `Basic` and `Smart` it draws from the grid, with load balancing active only in `Smart`.

`Basic` appears in the app's strings but is not in the integration's fallback list and has not been observed on the reference charger. Read `options` off the entity rather than assuming any mode is selectable.

### Read the current range from the entity

The current-limit numbers accept whole amps only, within the range the charger reports through `lowerLimit`/`upperLimit`. Read `min` and `max` from the entity's attributes; do not hard-code them. The `6.0`–`32.0` class constants in `custom_components/ratio/number.py` are display scaffolding so the frontend slider has two floats to render — they are explicitly **not** charger limits and the write path never validates against them. The reference charger reports **6–16 A**, not 6–32.

`step` is different: it is **not** charger-reported. The integration hardcodes `1.0`, overridden by no subclass and never read from the charger's descriptor. Whole amps are enforced independently of it, by `_validate` rejecting any non-integer value. Rely on whole amps by all means, but do not read `step` as evidence of what the charger said.

A write outside the reported range, or while the bounds are unknown, is refused rather than clamped — see [Cloud write contract](#cloud-write-contract).

### What `maximumChargingCurrent` does is still an open question

The relationship between `number.<charger>_maximum_charging_current` and the current the charger actually delivers in the solar modes is **not yet characterised**. The vendor strings never mention `maximumChargingCurrent` at all; the two currents they do name are minima, and neither is the setting this number writes. The same caveat applies to `Smart` — it has not been confirmed that delivered current tracks the maximum there either.

This README will not tell you the limit is a ceiling on the charger's surplus loop, and it will not tell you it is a setpoint commanding a current. The evidence supports neither. A controller that needs deterministic current control should test its own charger's behaviour before relying on either reading.

What would settle it is a live charging session, vehicle connected, on a charger with a working PV/meter feed, recording per mode (`Smart`, `SmartSolar`, `PureSolar`):

- the value written to `maximumChargingCurrent`,
- the delivered current the charger reports,
- the PV surplus at the same moment.

Measurements from users who have run that are welcome — please open an issue.

`start_mode` carries a separate, confirmed cloud defect that will make it look broken — see [Known limitations](#known-limitations) before you automate it. `cable_settings` writes normally but what its options *do* is uncharacterised.

### Unavailable is not the same as offline

The cloud locks settings **selectively**, field by field, and the integration mirrors that per entity. Confirmed live: in a single GET cycle on one charger, `cpms` and `chargePointIdentifier` were locked (`isChangeAllowed: false`) while `chargingMode`, `startMode` and `cableSettings` were all writable.

- `select.charge_mode` goes unavailable on `chargingMode.isChangeAllowed: false`. `select.cpms`, `text.charge_point_identifier` and `switch.ocpp_enabled` do the same on their own flags.
- A number goes unavailable whenever its charger-reported bounds are unknown, or the charger reports `isChangeAllowed: false` for it: an entity whose writes cannot be applied must not present itself as writable.

A controller must therefore not treat one unavailable entity as "the charger is down". Check the entity you actually need, and use the binary sensors for connectivity.

A transient `chargers_overview()` failure is a separate case from a locked field: it's retried once, and if a prior poll has data, one cycle is graced (stale data returned, entities stay available, a `WARNING` is logged) before entities would go unavailable on a second consecutive failure (#88). The session-history poll gets the same retry-once-then-grace-once treatment, so statistics and last-session sensors survive a lone transient failure too.

### Write and confirm timing

A write takes roughly 5–17 s to become visible to a subsequent read, so the integration defers its confirming refresh by `POST_WRITE_SETTLE_SECONDS` (20 s) rather than reading back a stale value; regular polling is every 60 s. Each write sent re-arms that timer, so a controller writing a *new* value more often than every 20 s gets no post-write refresh until it pauses. See [Stale or missing data](#stale-or-missing-data).

Related: a number write that requests the value the entity already reports (#66), or repeats a write the cloud has accepted but not yet shown (up to 60 s), is suppressed and never sent to the cloud. That matters to any controller that rewrites its target every cycle — it costs no cloud traffic, and it triggers no confirmation refresh either. The [Cloud write contract](#cloud-write-contract) covers the write path in full.

## How it works

```
+--------------------------+
| Home Assistant           |
|                          |
|  config_flow.py  ----+   |
|  coordinator.py      |   |
|  sensor / switch /   |   |
|  select / number /   |   |
|  button / services   |   |
+--------------------|-----+
                     v
              +---------------+
              |   aioratio    |   <-- pinned in manifest.json
              |  (PyPI lib)   |
              +-------|-------+
                      v
              +---------------+         +-----------+
              | AWS Cognito   |  +----> |  Ratio    |
              | (USER_SRP +   |  |      |  cloud    |
              |  DEVICE_SRP)  |  |      |  REST API |
              +-------|-------+  |      +-----------+
                      v          |
              tokens persisted to
              .storage/ratio_<entry_id>.tokens
              (atomic write, mode 0600)
```

- One `DataUpdateCoordinator` per config entry (account). All entities for all chargers under that account share it. Each poll calls `chargers_overview()` plus `vehicles()` and per-charger `user_settings`, `solar_settings`, `diagnostics`, and `ocpp_settings` in parallel; CPMS options are refreshed at most every 10 minutes. A failed secondary fetch keeps its previous value, and while those are backing off after a rate limit only the overview is polled. Entities select their slice from the aggregated `RatioData` snapshot. On a graced cycle (#88) that snapshot is the previous poll's data, unchanged, with `last_update_stale = True` set on the coordinator; such a cycle carries no fresh read, so it does not confirm a pending number write (#69). A charger is forgotten (stored settings and preferred vehicle) only after 10 consecutive non-empty overviews without it.
- A second `RatioHistoryCoordinator`, also per config entry, polls `session_history()` every 5 minutes (less often while rate limited) to feed `ratio:energy_<serial>` statistics and the last-session sensors. A session that arrives for an hour at or before the last one written is merged in and the later cumulative sums are recalculated. It shares the same retry-once-then-grace-once behaviour (#88), but grace is a whole-update decision: if any one charger's fetch fails transiently (after its own retry), the entire cycle returns the previous cached sessions dict unchanged for every charger, rather than saving a partial update for the chargers that did succeed.
- Token storage uses `aioratio.JsonFileTokenStore` rooted at `hass.config.path(".storage/ratio_<entry_id>.tokens")`. The access and refresh tokens survive a restart, so Home Assistant refreshes them instead of logging in again. Cognito device metadata is stored too when Cognito issues it; device tracking was disabled when checked on 2026-12-24.
- On `RatioAuthError` during initial login, the overview poll or the history poll, HA triggers reauth and prompts for a new password. A rejection from a settings, vehicle, diagnostics or OCPP fetch keeps the previous value instead, and a rejected command raises an error and schedules a refresh that re-checks the credentials. If setup fails after the client has connected, the client session is cleaned up before re-raising.

## Known limitations

- **Cloud sensor coverage is bounded by the API.** Per-phase voltage and current are not exposed by `chargers_overview` and are only available when [Bluetooth is enabled](#bluetooth-optional). `actual_charging_power` (W) is available from the cloud. Live session or total energy is not exposed by the cloud API; energy arrives only as a total per completed session, in the session history.
- **`charge_mode` allowed values fall back to a hardcoded list** (`Smart`, `SmartSolar`, `PureSolar`) when the cloud omits `allowedValues`. If Ratio adds modes the fallback will need updating.
- **A `start_mode` write is invisible until another setting is written — a Ratio cloud defect.** The write is accepted and persists correctly, but no subsequent `GET` reflects it until some other `userSettings` key is written, at which point the new value appears. Confirmed by measurement: 60 s of forced refreshes still returned the old value, and a single write to `cable_settings` revealed it immediately. **The vendor's own app has the same defect** — changing start mode there, force-closing and reopening shows the old value too, and that write was likewise still pending, revealed by the same flush. So `select.<charger>_start_mode` will report success and then display the old value indefinitely. Nothing in this integration can fix that: there is no read that returns the truth, so no amount of refresh tuning helps. Your change *has* taken effect. The integration deliberately does not fake the value, so that a write the cloud genuinely rejects stays visible as a failure. See [#80](https://github.com/aaearon/home-assistant-ratio/issues/80).
- **`start_mode` and `cable_settings` options are exposed, not characterised.** Both selects offer exactly the values the charger reports in `allowedValues` and nothing more — there is no fallback list, so if the cloud omits `allowedValues` the select has no options. What the options actually *do* has not been verified: for `cable_settings`, the difference between `LockWhenCarConnected`, `LockAutomatically` and `LockAlways` is uncharacterised, and `LockAlways` in particular has not been observed in effect — it is offered because the charger says it is allowed, not because we know it keeps the cable locked. Likewise `start_mode`'s `Manual`: writing it was confirmed to persist, but the behavioural difference from `Auto` (and how it interacts with the `charging` switch and `start_charge`) has not been established. Treat both as write-and-observe.
- **Password storage**: stored in HA config entry data and persisted in `.storage/core.config_entries` like other config entry data. It does not use `secrets.yaml`, and protection relies on Home Assistant host security rather than separate encryption in this integration.
- **Account-level services require a single config entry.** `add_vehicle`, `remove_vehicle`, and `import_session_history` raise an error if multiple Ratio config entries exist, since they operate on the account level and there is no device picker to disambiguate.
- **Rate limiting**: The Ratio cloud API enforces rate limits. The integration backs off after a 429 (see [Rate limiting](#rate-limiting)), but aggressive polling or frequent command calls may trigger temporary throttling.
- **Changing the maximum charging current can silently lower the smart-solar starting current.** The charger derives `smartSolarStartingCurrent`'s own `upperLimit` from `maximumChargingCurrent`, so lowering the maximum tightens that bound and clamps the smart-solar value into it: a `maximumChargingCurrent` write of 16 → 15 A drops `smartSolarStartingCurrent` from 16 to 15 A *and* moves its reported `upperLimit` from 16 to 15. Raising the maximum again reopens the bound but does **not** restore the clamped value. The cascade happens in the Ratio cloud and cannot be prevented from HA. It is triggered by a *change*, not by the PUT itself — re-writing the maximum's current value moves nothing. If you rely on a specific smart-solar starting current, write it explicitly after changing the maximum charging current. If you also changed the smart-solar current less than 60 s earlier, wait out that minute first: repeating the same value within it can be suppressed (see the next item).
- **A stale cache can suppress a needed number write.** A `number.set_value` requesting the value the entity already reports is not sent (#66). If a settings fetch keeps failing, HA carries the old document forward (those failures are only debug-logged, rate limits aside), so after a change in the Ratio app a request matching the old value returns success without correcting the charger. There is no `force` escape hatch and no time bound on that cache; the next successful refresh clears it. Similarly, within 60 s of an HA write the cloud has not yet confirmed, repeating that write is suppressed while the reported value is one the entity held or requested just before it, because that looks the same as a read that is still catching up. This also hides a change made elsewhere back to such a value. The `charging` switch is not affected: it reads the charger again before skipping a command.
- **DSO power reduction is read-only.** The `power_reduced_by_dso` binary sensor reflects whether the Distribution System Operator has reduced available power, but this cannot be controlled from HA — it is set by the DSO via the charger's smart grid interface.
- **`import_session_history` only accepts a backfill into an empty statistic series.** The service raises `ServiceValidationError` if `begin_time` predates the history-import baseline (latest imported session timestamp, advanced by the live polling coordinator) for any charger, *or* if that charger already has any external energy statistics recorded at all — regardless of where the requested window falls relative to them. The recorder overwrites rows by `(metadata_id, start)` without recalculating later rows, so the manual service does not insert into a series that already has data; manual backfill is only for charging history that predates the integration's first successful poll. **Re-adding the integration does not reset this.** The statistic id (`ratio:energy_<serial>`) is derived from the charger serial number, not the config entry, so the recorder series survives a remove-and-re-add. The live polling coordinator reads that series back on its first poll after a re-add: it resumes the running total from the recorder's last row instead of restarting at 0, starts its fetch window at the hour after that row instead of re-running the 30-day backfill, and on that first poll discards any session that would land in an hour the recorder has already written. Later late sessions are merged.
- **Energy is booked to the hour a session started.** The cloud gives only one energy total per session, so for long sessions the hourly and daily figures, and any time-of-use costs built on them, are unreliable; totals are right.
- **A very late session can be missed.** Polls look back only 1 hour before the end of the last imported session, so a session the cloud publishes long after a newer one has ended may never be fetched.

## Diagnostics

`Settings → Devices & Services → Ratio EV Charging → ⋮ → Download diagnostics`. The dump redacts: email, password, all tokens, device key/group/password, charger serial numbers, license plates, vehicle names and IDs, OCPP operator names, CPMS URLs, charge point identifiers, WiFi SSIDs, and IP addresses.

## Troubleshooting

### Authentication errors

- **"Invalid email or password"** during setup: verify you can sign in with the same credentials in the Ratio mobile app.
- **Reauth prompted after working**: the Ratio cloud tokens expired and could not be refreshed. Re-enter your password when prompted. This can happen after a password change. An outage of the login service does not trigger it.

### Stale or missing data

- Entities showing "unavailable": the charger may be offline or the Ratio cloud may be unreachable. Check your charger's internet connection. A single transient cloud failure is retried and, if data exists from a prior poll, graced for one cycle (a `WARNING` in the logs, no unavailable entities) — you'll only see `unavailable` after two consecutive failing cycles (#88).
- Settings not updating: the integration polls every 60 seconds. If you changed a setting via the Ratio app, wait up to a minute for HA to reflect it (longer while [rate limited](#rate-limiting)).
- After a restart, entities may briefly show "unknown" until the first poll completes.
- Settings changed **from Home Assistant** take about 20 seconds to show their confirmed value. The cloud needs 5–17 s to make a write visible to a subsequent read, so the post-write refresh is deliberately deferred (`POST_WRITE_SETTLE_SECONDS`) rather than reading back stale data.

### Rate limiting

The Ratio cloud API enforces rate limits, and the integration backs off on its own. A limited overview poll is retried after 120, 240, 480, then every 900 s; a limited history poll after 600, 1200, 2400, then every 3600 s. You'll see `rate limited; backing off for N s` in the logs. If only the settings, vehicle, diagnostics or OCPP fetches are limited, the overview keeps polling every 60 s, the other values are kept as they were and retried with a growing delay (up to 900 s). Normal polling resumes after a successful poll.

### Cloud connectivity

The integration requires an active internet connection to communicate with the Ratio cloud. It does not support local-only operation. If the Ratio cloud is down, all cloud-backed entities will become unavailable until connectivity is restored.

### Debug logging

To enable debug logs for the integration:

```yaml
logger:
  logs:
    custom_components.ratio: debug
    aioratio: debug
```

## Develop

Requires Python 3.13+ (matching HA 2025.11's own minimum).

```bash
git clone https://github.com/aaearon/home-assistant-ratio
cd home-assistant-ratio
pip install "pytest-homeassistant-custom-component==0.13.294" aioratio ruff "mypy==1.18.2" aiousbwatcher "pycares<5"
pytest
ruff check custom_components tests   # lint
ruff format custom_components tests  # format
mypy custom_components/ratio/        # type check
```

Tests use `MockConfigEntry`, the real `device_registry` fixture, and a
`setup_integration` fixture that runs the full `async_setup_entry` path with a
mocked `RatioClient`. Coordinator tests call
`async_config_entry_first_refresh()` / `async_refresh()` (not the private
`_async_update_data()`). Time-dependent tests use the `freezer` fixture.

Bumping the library: land changes in [`aioratio`](https://github.com/aaearon/aioratio), publish the release to PyPI, then bump the pin in **three** places — missing the CI ones makes CI install the old library while the code imports the new types, which fails at import, not subtly:

1. `custom_components/ratio/manifest.json` — the `requirements` entry (`aioratio[ble]==X.Y.Z`).
2. `.github/workflows/ci.yaml` — the `mypy` job's `pip install` line.
3. `.github/workflows/ci.yaml` — the `pytest` job's `pip install` line.

The pin is `==`, matching HA Core convention. The integration's own `version` in `manifest.json` is bumped separately, as part of cutting an integration release. `pyproject.toml` holds only tool configuration — there is no dependency there to bump.

### Cloud write contract

The Ratio cloud API is asymmetric. GET returns descriptor objects
(`{"value": 16, "lowerLimit": 6, "upperLimit": 32}`); PUT takes bare
serializer-native values, sparse at the top level — the app sends only the keys
the current screen changed. Write paths therefore use the `*Update` DTOs
(`UserSettingsUpdate`, `SolarSettingsUpdate`, `OcppSettingsUpdate`,
`ChargeScheduleUpdate`) and never write a GET model back. Every write test
asserts the exact body, and its keys come from the matching
`$$serializer.java` in the decompiled app, never from recollection.

`tests/conftest.py` mocks every cloud setter, so the per-platform tests stop at
the DTO. `tests/test_cloud_contract.py` closes that gap: it wires the **real**
`RatioClient` to a recording transport (the same pattern as `aioratio`'s own
`tests/test_client.py`) and asserts the JSON that would go on the wire —
`_coerce_body()`, the `{transactionId, <kind>Settings}` envelope, the `?id=`
parameter and the `set_charge_schedule()` type guard included. Any write path
whose contract with the library matters belongs there as well as in its
platform test; a breaking library change should turn it red.

The charger states, per setting, whether it will accept a write. Entities that
own such a setting gate their `available` on that flag rather than letting the
write fail at the cloud: `select.charge_mode` on
`chargingMode.isChangeAllowed`, `select.cpms` and
`text.charge_point_identifier` on their `OcppFieldStatus`, and
`switch.ocpp_enabled` likewise. Home Assistant filters unavailable entities out
of `entity_service_call`, so the gate is what actually blocks the write. The
other selects and the numbers follow the same rule. A
*missing* settings document is never treated as a lock — only an explicit
`false` — and `aioratio` defaults the flag to `True` when the key is absent, so
a charger that omits it stays controllable.

Range validation on writes is fail-closed. `_default_min` / `_default_max` on
the number entities exist only so the frontend slider has two floats to render
when the cache is empty — they are **not** charger limits (the reference
charger reports `upperLimit` 16 where the constant says 32). Writes validate
against `_bounds()`, which returns the charger's own `lowerLimit`/`upperLimit`
or `None`, and a `None` refuses the write with `number_bounds_unknown`.

`_bounds()` returns `None` unless both limits are finite and `lower <= upper`;
`"NaN"` parses to a float, and a `NaN` bound would make every range comparison
false and wave any value through. `lower == upper` is legitimate (a charger
pinned to one value). A `None` also makes the entity **unavailable** — Home
Assistant's `number.set_value` handler range-checks and clamps against the
display fallbacks before the integration sees the call, so leaving an
unwritable entity available produced two different errors for the same state
depending on where the requested value fell.

Writes are not immediately readable. A PUT takes roughly 5-17 seconds to become
visible to a subsequent GET, so a command does not refresh inline; it arms a
one-shot settle timer (`POST_WRITE_SETTLE_SECONDS`, 20 s) and returns. An
inline refresh lands inside the propagation window, caches the pre-write
values, and leaves them on screen until the next 60 s poll.

The settle timer is deliberately **not** HA's request-refresh debouncer, which
fails this job in two independent ways. Non-immediate, it anchors its timer to
the *first* call of a burst — `Debouncer._async_schedule_or_call_now` only
flips `_execute_at_end_of_timer` when a timer already exists and never
reschedules — so writes at t=0 and t=19 would refresh at t=20, one second after
the second write. And `DataUpdateCoordinator._async_refresh` calls
`self._debounced_refresh.async_cancel()`, so any ordinary 60 s poll landing
inside the settle window would swallow the confirming read entirely. The
dedicated one-shot re-arms from the latest write and cannot be consumed by a
poll; it still delegates to `async_request_refresh()` so the debouncer's
execute lock keeps serialising refreshes. It is cancelled on entry unload
(`async_shutdown`, which the coordinator registers via
`config_entry.async_on_unload`) so it can never fire through a closed client.

The cloud also applies its own cross-document cascades. The charger derives
`solarSettings.smartSolarStartingCurrent`'s `upperLimit` from
`userSettings.maximumChargingCurrent`, so lowering the maximum tightens that
bound and clamps the smart-solar value into it — one-directionally: raising the
maximum reopens the bound but does not restore the clamped value. Nothing is
sent for the second document; the server rewrites it. This is why the
post-write refresh must re-read *all* settings documents rather than only the
one written, and why no optimistic state is set for the cascaded value: the
write path knows the new bound only once the refresh reports it.

A number write asking for the value the entity already holds is suppressed
before it reaches the cloud (#66). The comparison is against the *validated
int*, and it runs strictly after `_validate()`, so an out-of-range or
non-integral request is still reported as invalid rather than silently
swallowed by matching the cache. Writes to one entity are serialised. Two
sources feed the comparison, in order:

1. A **pending target** — the value of the last PUT, until the cloud confirms
   it. While one exists the cache is known-stale and is not consulted (cache 16
   plus a pending 20 makes a request for 16 a real change). Only a repeat of a
   target whose PUT succeeded is suppressed, for at most 60 s
   (`WRITE_PENDING_SECONDS`) from the end of the PUT, and only while the reported
   value can predate the write: any other value means the app or the cloud's own
   clamping changed it, so the repeat is sent. A fresh read reporting the
   target clears it, unless the entity held or requested that value before
   (16 -> 20 -> 16), when only the time limit can tell. After the limit the next
   request is sent, and the next fresh read clears the pending target. A graced
   cycle (#88) or a failed settings fetch is not a fresh read.
2. The **cached value**, when it is a finite number equal to the request.
   `_bounds()` checks the finiteness of the *limits*, not of the value, so an
   available entity can hold `NaN`; a `NaN`, a missing, or a non-integral
   cached value all fall through to sending.

Suppression is safe on all six number entities, including
`maximum_charging_current`: the `smartSolarStartingCurrent` cascade is
change-triggered, not PUT-triggered — re-writing the maximum's current value
was verified on a live charger to move nothing, not even the smart-solar
entity's `last_updated`. Nothing is returned to the caller; a suppressed write
succeeds silently.

## Notes for contributors

The integration is intentionally a thin shell over [`aioratio`](https://github.com/aaearon/aioratio). If you find yourself reaching for `boto3`, `warrant`, or HTTP code inside this repo, that work belongs in the library, not here.

## License

MIT.

## Disclaimer

Unofficial. Use at your own risk; the underlying API is reverse-engineered from the official mobile app and is not contractually stable. No affiliation with Ratio.
