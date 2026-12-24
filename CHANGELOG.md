# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased]

## [0.17.0] — 2026-12-24

### Changed

- **Requires `aioratio` 0.14.0** (was 0.13.0).
- **Behaviour change: an empty device list is now an error** for `ratio.start_charge`, `ratio.stop_charge` and `ratio.set_schedule`, instead of doing nothing.
- **Behaviour change: those three actions show a Ratio device picker** in the UI. Entities and areas, which were always rejected, are no longer offered. Existing `device_id` under `target:` or `data:` keeps working.
- **Behaviour change: `select.active_vehicle` has a `None` option** that clears the preference, and shows it instead of `unknown` when nothing is preferred and no session vehicle is reported.
- **Behaviour change: a number the charger locks (`isChangeAllowed: false`) is now unavailable.**
- **Behaviour change: writes are confirmed after 20 s instead of 10 s.** The cloud can take up to 17 s to show a write.
- **Behaviour change: times without an offset in `ratio.import_session_history` use Home Assistant's time zone**, not the time zone of the host process.

### Fixed

- **A stop right after a start, or a start right after a stop, is no longer dropped** by the charging switch, and a start just after plugging in is no longer refused on old data. A start or stop repeated within 60 s is sent again, and simultaneous calls are sent in order.
- **Turning the charging switch off now stops a started session whose car draws no power.** The switch shows `off` in that state and ignored the request, so the car could still begin charging later. Turning it on in that state no longer raises an error.
- **A number write is no longer swallowed** when changing a value back before the cloud has caught up (for example 16 → 20 → 16 A).
- **Energy statistics stay consistent when the cloud publishes a session late.** The cumulative `sum` could go backwards, and a second session in an hour could overwrite the first; later rows are now recalculated. This does not repair rows already recorded.
- **A rate limit (429) no longer makes every entity unavailable** when only settings, vehicle or diagnostics requests are limited, and polling now backs off (up to 15 minutes, 60 minutes for session history).
- **A rejected request to one secondary endpoint no longer makes every entity unavailable**, and a command rejected for authentication reports a normal error. The same applies to the vehicle and history import actions.
- **The preferred vehicle is no longer lost after an empty or partial charger list**; a charger is forgotten only after 10 polls without it, and its last sessions survive a short absence.
- **A vehicle deleted in the Ratio app is no longer sent with a start.**
- **Unloading or removing one account no longer removes the `ratio.*` actions** for the other accounts.
- **Bluetooth sensors recover from an unexpected reading** instead of stopping until a reload, and a charger that keeps dropping the link is retried with a growing delay (up to 60 s).
- **A failed first session-history poll is logged, or starts re-authentication,** instead of leaving an unhandled task error.
- **Re-authentication, reconfiguration and enabling Bluetooth reload the integration once**, not twice.
- **Diagnostics downloads redact vehicle names and IDs and the OCPP operator name.**
- **Re-authentication cannot loop if the login service rejects the stored device.** This is a safeguard: Ratio's login service had device tracking disabled when checked on 2026-12-24, so the loop could not occur then.
- **A login-service outage or throttling no longer asks for new credentials.**
- **`ratio.reconfigure_wifi` sends the password in the format the Ratio app uses**, waits up to 45 s for the charger to join, and reports an error when the charger rejects the network instead of reporting success. The password format has not been confirmed on hardware.
- **`ratio.ble_probe` reports an error** when the charger rejects the sensor read.
- **The Bluetooth connection is released** after the charger drops it, and when the integration unloads while connecting.
- **A charge session without a charger serial no longer blocks the history import.**

## [0.16.2] — 2026-09-20

### Fixed

- **Transient cloud 500s on `chargers_overview()` no longer flip every entity to `unavailable` for a full poll cycle (#88).**
  The Ratio cloud intermittently returns HTTP 500 on `chargers_overview()` (~8 times in 3 days
  observed on one instance), and the polling coordinator previously raised `UpdateFailed` on
  the first such failure, so every cloud-backed entity went `unavailable` for one 60 s cycle.
  A connection error or HTTP 5xx on `chargers_overview()` is now retried once after a 1–3 s
  jittered sleep. If the retry also fails and the coordinator already holds data from a prior
  successful poll, it grants **one grace cycle**: it logs a `WARNING` (with the error and the
  age of the cached data), returns the previous data unchanged, and sets
  `last_update_stale = True` — entities stay available and unaffected. A second consecutive
  failing cycle still raises `UpdateFailed` as before, taking entities `unavailable`; any
  genuine success in between resets the failure counter. There is no grace at startup — a
  first refresh that fails still fails setup and HA retries as before. 4xx errors, auth errors
  (which still trigger reauth), and 429 rate limiting are unchanged: not retried, not graced.
  The history (session import) coordinator, which polls every 5 minutes, gets the identical
  treatment: retry once, then one graced 5-minute cycle returning the cached sessions dict
  (statistics and last-session sensors stay available), with a second consecutive failure
  taking it `unavailable`. Grace is a whole-update decision, not per-charger — if any one
  charger's fetch fails transiently after its retry, the entire cycle is graced and the
  previous cached sessions for every charger are returned unchanged. Fetching and processing
  are two separate phases, so a later charger's graced (or outright failing) fetch cannot
  strand an earlier charger's already-fetched sessions: nothing is imported or persisted for
  any charger on a graced history cycle, so no session can be lost.
  A graced state-poll cycle carries no fresh read of charger state, so it does not clear the
  number entities' post-write suppression guard (#69) — a write made just before a graced
  cycle is still only confirmed on the next real successful poll.

## [0.16.1] — 2026-09-07

### Fixed

- **Non-monotonic `sum` on `ratio:energy_<serial>` external statistics (#84).**
  Two independent causes:
  - The live polling coordinator only ever seeded a new session import's
    starting total from its own per-`entry_id` storage, defaulting to `0.0`
    when that storage had no entry for the serial. Since the statistic id
    is derived from the charger serial, not the config entry
    (`statistic_id_for()`), a remove-and-re-add of the integration wiped the
    storage while the recorder kept the full historical series — the next
    poll then restarted `sum` at `0.0`, producing a large downward jump. The
    coordinator now seeds from the recorder's last recorded row
    (`statistics.async_get_last_statistic`) whenever its own storage has no
    value for the serial, and continues to use the storage value verbatim
    (never combined with the recorder value, e.g. via `max()`) once one
    exists.
  - A re-add also wiped the import cursor and the seen-session ids, so the
    first poll fetched the full 30-day backfill window and treated every
    already-imported session in it as new. Those sessions were re-imported
    on top of the recorder rows that already existed for their hours, and
    the recorder upserts by `(metadata_id, start)` without recalculating
    later rows — so each historical row's `sum` was rewritten to the seeded
    lifetime total plus its own cumulative energy. Monotonicity was
    preserved, so nothing warned, but the lifetime total was permanently
    inflated by the whole window and the energy dashboard gained a large
    spike at the window boundary. Seeding now also advances the import
    cursor to the hour after the recorder's last row, so the first fetch
    window starts past everything already written, and any session whose
    hour is at or before that row is dropped from that one poll (while
    still being recorded as seen, so it is not reconsidered later).
  - The recorder is only consulted when it is actually loaded. Seeding runs
    on the first poll of every fresh config entry, so on an installation
    without the `recorder` integration (i.e. not using `default_config`) the
    lookup raised and the config entry failed to set up. A missing recorder
    now means "no series exists", which correctly yields a `0.0` baseline; a
    genuine recorder query error still propagates rather than silently
    re-seeding at zero.
  - `ratio.import_session_history` always imported with a hardcoded `0.0`
    baseline, and only rejected a backfill window that predated its own
    storage-tracked baseline — a check trivially bypassed by the same
    remove-and-re-add. The service now also rejects whenever the target
    charger already has *any* recorder statistics at all, regardless of
    where the requested window falls relative to them, since the recorder
    overwrites rows by `(metadata_id, start)` without recalculating later
    rows and there is no safe way to insert into a non-empty series. Manual
    backfill is now only accepted into a provably empty series.

  **This release does not repair history that is already corrupted.** It
  only stops the corruption from happening on future remove-and-re-add
  cycles and future manual backfills. If your `ratio:energy_<serial>` energy
  dashboard already shows a drop or a spike from hitting this bug before
  upgrading, that bad data is still there and has to be corrected by hand
  (e.g. via Home Assistant's Developer Tools → Statistics tool) — upgrading
  alone will not fix it.

## [0.16.0] — 2026-09-06

### Changed

- **Breaking: minimum Home Assistant version raised to 2025.11.0.** The
  external-statistics metadata built by `build_metadata()` now requires
  `mean_type` (added in HA 2025.4) and `unit_class` (added in HA 2025.11);
  earlier recorder schemas reject or mishandle a payload carrying them, so the
  integration can no longer support HA releases before 2025.11.0.
- **Documented a Ratio cloud defect that makes `select.<charger>_start_mode`
  look broken.** A `startMode` write is accepted and persists, but no
  subsequent `GET` reflects it until some other `userSettings` key is written.
  Measured directly: 60 s of forced refreshes returned the old value, and one
  write to `cable_settings` revealed it at once. The vendor's own app has the
  same defect, so this is not something the integration can fix — there is no
  read that returns the truth. The entity deliberately does not fake the value,
  so a write the cloud genuinely rejects still surfaces as a failure. (#80)

### Fixed

- **`build_metadata()` no longer sends a `has_mean` key to the recorder.**
  `StatisticsMeta.from_meta` does an unfiltered `StatisticsMeta(**meta)`
  kwargs unpack, so a key without a matching DB column raises `TypeError`
  inside a recorder executor job — an error the recorder swallows, silently
  never creating the statistic while the coordinator still advances its
  watermark, permanently losing the affected sessions. PR #82 added
  `mean_type`/`unit_class` but left the deprecated `has_mean` key in place,
  which only happened to work because HA <= 2026.3 still defines the column;
  dropping it removes the trap outright rather than continuing to depend on
  that column's continued existence. A recorder round-trip test
  (`tests/test_statistics_recorder.py`) now exercises the real recorder so a
  rejected metadata payload fails the test suite instead of failing silently
  in production.

## [0.15.0] — 2026-08-25

### Added

- **`select.<charger>_start_mode` exposes the charger's start mode.** The
  `startMode` user setting (`Auto` / `Manual`) was read by the coordinator but
  had no entity, so it could only be changed from the Ratio app. The select
  writes a sparse single-key PUT on `startMode`
  (`SetUserSettings$$serializer.java`:42) and is gated on the setting's own
  `isChangeAllowed`, like `select.charge_mode`. Options come from the
  charger's reported `allowedValues` with no fallback list — the live charger
  reports `[Manual, Auto]`, the reverse of the `StartMode.java` enum ordinals,
  so ordinals are not a safe source. What `Manual` actually changes is not
  characterised; it is offered because the charger reports it as allowed. (#65)
- **README documents external control (evcc and friends).** A new "External
  control" section covers `select.charge_mode` as the primary control with the
  vendor's own mode descriptions quoted from the decompiled app, reading the
  current range from the entity's `min`/`max` rather than hard-coding 32 A
  (`step` is hardcoded `1.0` and is not charger-reported; whole amps are
  enforced separately by `_validate`), the selective per-field
  `isChangeAllowed` locking that means one unavailable entity is not a charger
  outage, and write/confirm timing against `POST_WRITE_SETTLE_SECONDS`. It
  states plainly that the relationship between `maximumChargingCurrent` and
  delivered current is **not yet characterised** in the solar modes or in
  `Smart`, and names the measurements that would settle it. Also adds the
  previously undocumented `ratio.ble_probe` service and the
  `connectivity_serial_number` diagnostic sensor to the reference tables. (#67)
- **`select.<charger>_cable_settings` exposes the cable-lock behaviour.** The
  `cableSettings` user setting (`LockWhenCarConnected` / `LockAutomatically` /
  `LockAlways`) was likewise read but unexposed. Same shape as above: sparse
  single-key PUT on `cableSettings`
  (`SetUserSettings$$serializer.java`:43), `isChangeAllowed` gate, options
  straight from `allowedValues` with no fallback. The effect of each option —
  `LockAlways` in particular — is uncharacterised and has not been verified on
  a live charger. (#76)

### Fixed

- **A `number.set_value` asking for the value the entity already holds no
  longer PUTs to the cloud.** An external controller re-asserting its target
  faster than the cloud settles produced a PUT on every tick: a write takes
  3-6 s to become readable and the confirming refresh waits 10 s, so the
  cached value could not catch up and every repeat looked like a change.
  Writes are now suppressed against the cached value *and* against a pending
  target — the value of the last successful PUT, dropped on the next
  coordinator update so a write that never landed server-side is still
  retried. Suppression runs after validation, so an out-of-range or
  non-integral request is still reported as invalid rather than swallowed,
  and a `NaN`, missing, or non-integral cached value falls through to
  sending. All six number entities are covered: the
  `maximumChargingCurrent` → `smartSolarStartingCurrent` cascade was verified
  on a live charger to be triggered by a *change*, not by the PUT, so
  re-writing the current value moves nothing. Caveat: the coordinator carries
  a settings document forward when its fetch fails, so a value changed in the
  Ratio app while that fetch is failing can be suppressed against a stale
  cache — see the README's known limitations. (#66)

## [0.14.1] — 2026-08-25

### Fixed

- **`select.<charger>_charge_mode` no longer offers a write a locked charger
  will refuse.** The charger reports `isChangeAllowed` for `chargingMode` on
  every GET — `ChargeModeSettings$$serializer.java`:41-43 declares it a
  required element — but the entity had no availability gate at all, unlike
  `select.cpms`, `text.charge_point_identifier` and `switch.ocpp_enabled`,
  which have gated on their equivalent flag since 0.10.0. A charger that locks
  the mode presented a fully writable select whose every write the cloud
  rejected. Requires `aioratio` 0.13.0, which is the release that stopped
  discarding the flag. Only an explicit `false` blocks; a missing settings
  document does not.

- **Settings written from HA no longer show a stale value for up to a minute.**
  Every command scheduled an immediate refresh, but the Ratio cloud needs ~3-6 s
  to make a PUT visible to a subsequent GET, so that refresh cached pre-write
  values and nothing read again until the next 60 s poll. A command now arms a
  one-shot settle timer (`POST_WRITE_SETTLE_SECONDS`, 10 s) instead, re-armed
  from the latest write and immune to being cancelled by an ordinary poll, so
  the single refresh it already performed lands after the write has propagated.
  This also surfaces the cloud's server-side cascade from
  `maximumChargingCurrent` onto `smartSolarStartingCurrent` within ~10 s instead
  of ~60 s. Cost: confirmed feedback for a write now takes ~10 s instead of
  appearing instantly with the wrong value. (#69)
- **The CPMS select no longer offers an option that cannot be written.** An
  options-list entry missing `centralSystem` or `url` was offered (labelled with
  whichever field was present), and selecting it raised an unhandled
  `ValueError` from DTO serialisation — `ConfiguredCpms$$serializer.java`
  declares both fields required and non-nullable. Such entries are now filtered
  out. An empty-string `centralSystem` remains selectable; only `None` is
  rejected. (#70)

## [0.14.0] — 2026-08-25

### Added

- **`ratio.set_schedule` accepts an `enabled` flag.** The service hardcoded
  `enabled: true`, so changing the charging times also forcibly activated the
  schedule, and nothing in the integration could ever deactivate it — a charger
  left with stored-but-inactive times armed a live charging window the moment
  the times were adjusted, recoverable only from the vendor app. `enabled` is
  now an optional boolean field defaulting to `true`, preserving existing
  automation behaviour (and matching the app's own week-plan save) while making
  `false` expressible. Pre-existing behaviour, not a regression. (#72)

### Fixed

- **Settings writes now send only the key that changed.** Changing maximum or
  minimum charging current failed with `HTTP 400 ... "cableSettings" ... is out
  of range` because the integration rewrote the whole cached settings document,
  in the GET descriptor shape, on every one-field change. The six number
  entities and the three OCPP writers (CPMS select, OCPP switch, charge point
  identifier text) now emit a sparse, flat one-key body via the `*Update` DTOs
  added in `aioratio` 0.12.0. (#61, #62)
- **`ratio.set_schedule` no longer sends non-sparse defaults.** It sent
  `randomizedTimeOffsetEnabled: false` on every call and omitted the
  `scheduleType` discriminator. It now sends exactly `enabled`,
  `scheduleType: "WeekSchedule"` and `weekSchedule`, mirroring the app's
  week-plan screen. Under `aioratio` 0.12.0 the previous call would have raised
  `TypeError`. (#63)
- **`number.set_value` validates its input.** Non-finite (`NaN`, `±inf`) and
  fractional values are refused with a translated `HomeAssistantError` instead
  of an unhandled traceback, and values outside the setting's `lowerLimit` /
  `upperLimit` are refused rather than forwarded to the cloud — they are never
  silently clamped. Validation no longer depends on the coordinator cache being
  populated; previously an empty cache let a float reach the wire, violating the
  `Int?` serializer contract. (#64)
- **`number.set_value` range checking is fail-closed.** With an empty
  coordinator cache the entity used to validate against its own display
  fallback constants (`0`-`60`, `6`-`32`), which are not the charger's limits —
  the reference charger reports an `upperLimit` of 16 for the solar starting
  currents. An integral value inside the fallback but outside the real limits
  was accepted and sent. The write is now refused with a new
  `number_bounds_unknown` error whenever the settings descriptor or either
  bound is missing. Finiteness and integrality remain unconditional.
  `native_min_value` / `native_max_value` keep the fallbacks for frontend
  rendering only.
- **Number entities go unavailable when the charger's bounds are unknown.**
  They previously stayed available and advertised the display fallbacks as
  `min` / `max`, so `number.set_value` answered the same unwritable state with
  two different errors: Home Assistant's own `out_of_range` for a value outside
  the fallback (its handler range-checks and clamps before the integration is
  reached) and `number_bounds_unknown` for one inside it. Entities without both
  charger bounds are now unavailable, so the write is refused consistently.
- **Malformed charger bounds are treated as unknown, not authoritative.** A
  `NaN` upper limit disabled range checking altogether — every comparison
  against `NaN` is false, so any value passed and was sent to the cloud.
  Non-finite (`NaN`, `±inf`) and reversed (`lowerLimit` > `upperLimit`) bounds
  now count as unknown, and non-finite values no longer leak into the entity's
  `min` / `max` state attributes. Equal bounds (a charger pinned to a single
  legal value) remain valid.

- BLE poll period read from options is now validated on setup: a corrupt or
  hand-edited stored value (None, non-numeric, zero, negative, or out of the
  1–60 s range) falls back to the 3 s default instead of busy-looping or
  crashing the poller.
- The options walkthrough no longer carries orphan poll-period entries for
  serials that were removed externally; only periods for serials walked this
  session are persisted.
- Disabling a charger in the options walkthrough no longer requires a valid
  poll period — the field is now optional and falls back to its default when
  left blank. Out-of-range values are still rejected.

### Changed

- Requires `aioratio` 0.12.0 (was 0.11.0). The pin is bumped in
  `custom_components/ratio/manifest.json` and both `pip install` lines in
  `.github/workflows/ci.yaml`.
- The BLE poll-period field in the options flow now uses Home Assistant's
  number/boolean selectors (`NumberSelector`/`BooleanSelector`), making
  `const.py` the single source of the 1–60 s bounds.
- Removed the redundant `_original_periods` flow field and the dead `init`
  options-step strings (the step always redirects to `charger`).

## [0.13.0] — 2026-05-16

### Changed

- **BLE poll period is now configurable per charger** via the integration's
  Configure dialog (default 3 s, range 1–60 s). Lower values give faster
  sensor refresh on capable proxy setups; higher values reduce radio
  activity. Previously hard-coded at 3 s. (#42)

## [0.12.0] — 2026-05-16

### Added

- New `binary_sensor.ratio_<serial>_charging` reports whether current is
  actually flowing (`chargingState in {Charging, ChargingWithVentilation,
  PausedByEVSE}`), matching the Android app's power-display semantics.
  Recommended for dashboards and automations that ask "is the car charging
  right now?". (#40)

### Changed

- The existing binary sensor backed by `isChargeSessionActive` was renamed
  from "Charging" to "Session active". Its value is unchanged — it still
  reports whether the cloud holds an open session record, which stays `on`
  through the post-stop VehicleDetected window. Existing automations
  referencing the entity by `entity_id` keep working with identical
  semantics. **Upgrade note:** existing installs will see the new
  "Charging" sensor land at `binary_sensor.ratio_<serial>_charging_2`
  because the `_charging` slug is already taken by the renamed entity.
  Rename via the HA UI if desired. Fresh installs get clean entity_ids
  (`_charging` for the new, `_session_active` for the renamed). (#40)

### Fixed

- Charging switch (`switch.ratio_<serial>_charging`) no longer gets stuck in
  the ON state after the user stops a session while the vehicle is still
  plugged in. The switch (and the `binary_sensor.charging` it shares logic
  with) now reflects whether current is actually flowing
  (`chargingState in {Charging, ChargingWithVentilation, PausedByEVSE}`,
  with `isChargingDisabled` forcing off and a missing `chargingState`
  reporting `unknown` rather than `off`)
  instead of whether a session record exists on the cloud side, which
  remained `true` through the post-stop VehicleDetected phase. (#37)
- BLE diagnostics no longer leak charger serial numbers as top-level dict
  keys; the section now mirrors the cloud-data redaction pattern (list of
  dicts with a redacted `serial_number` field).
- Added missing `connectivity_serial_number` translation so the
  Connectivity-serial-number diagnostic sensor renders with a human name.
- Token file at `.storage/ratio_<entry_id>.tokens` is now deleted on
  integration removal via a new `async_remove_entry` handler.
- Entities for chargers that have been removed from the Ratio cloud account
  now correctly report `available=False` instead of `available=True` with
  a `None` state until next teardown.

### Changed

- `reconfigure_wifi` and `ble_probe` service schemas now accept either a
  single `device_id` string or a list, matching the other Ratio services.
  The handlers raise a clear ``single_device_required`` validation error
  when given a list with more than one device, rather than silently
  acting on only the first entry.

### Fixed (post-review)

- `last_session_*` sensors no longer report `unavailable` for a healthy
  charger that has not yet completed a session; availability is now gated
  on the main coordinator's view of the charger, not on the presence of a
  session in the history coordinator.

### Internal

- Removed dead `_pi` helper from `sensor.py`; dropped unused `_LOGGER`
  imports in `number.py` and `switch.py`.
- `async_setup` removed — the integration is config-flow only and services
  are registered from `async_setup_entry`.
- `pyrightconfig.json` no longer includes `tests/` (test mocks use loose
  typing; a follow-up will type the fixtures separately).
- `quality_scale.yaml` corrected: `discovery` is `done` (BLE), not exempt;
  `discovery-update-info` remains exempt with an updated rationale.

## [0.11.2] — 2026-05-16

### Fixed

- **BLE session loop no longer parks indefinitely after a transport
  disconnect** ([#36](https://github.com/aaearon/home-assistant-ratio/pull/36)).
  `RatioBleCoordinator._session_loop` was gating retries on `_wake_event`,
  which is set only by the `RATIO_<serial>` local-name advert callback (or
  by one-shot priming at `async_start`). When the callback was not re-fired
  after a transport drop, the loop blocked forever on `_wake_event.wait()`
  even though `async_discovered_service_info` still exposed a usable advert
  — voltage/current entities went `unavailable` until the integration was
  reloaded. The loop now (a) reprimes the wake event from the validated
  discovery cache at the top of each iteration so a cached advert is enough
  to re-attempt without a fresh callback, and (b) waits on `_wake_event`
  with a `_WAKE_WAIT_TIMEOUT_S = 60 s` `wait_for` backstop so even a
  pathological callback-suppression scenario can't park the loop — when the
  cache is empty, `_pick_best_device` still returns `None` and the loop
  continues without churn. Startup priming now uses the same validated
  `parse_advertisement` predicate as `_pick_best_device` so a name-only
  spoof cannot prime the loop into picking nothing.

## [0.11.1] — 2026-05-15

### Fixed

- **BLE candidate picker now validates Ratio manufacturer data** before
  selecting an advert as a connection target ([#34](https://github.com/aaearon/home-assistant-ratio/pull/34)). The previous picker filtered
  only on `local_name == RATIO_<serial>`, so any device advertising the same
  local name could win on RSSI and receive subsequent GATT operations —
  including Wi-Fi credentials passed through `reconfigure_wifi`. Both
  `RatioBleCoordinator._pick_best_device` and the `ratio.ble_probe`
  diagnostic service now require the advert to also carry payload under
  Ratio's Bluetooth SIG Company Identifier `0x0BFF` (validated via
  `aioratio.ble.parse_advertisement`), matching the same check the config
  flow already performs at discovery time.
- **BLE voltage/current entities no longer get stuck `unavailable` while
  the BT-proxy session is live** ([#35](https://github.com/aaearon/home-assistant-ratio/pull/35)). `RatioBleCoordinator` previously inherited
  its `available` flag from `BasePassiveBluetoothCoordinator`, which is
  driven by HA's address-keyed unavailable tracker. When the local hci
  scanner lost sight of the charger's configured (BlueZ-routed) address but
  an ESPHome Bluetooth proxy was still serving it under a rotating RPA, the
  tracker flipped the flag to False indefinitely — entities went stuck
  `unavailable` even though the always-on session loop held an open
  proxy-routed link and was pushing fresh snapshots every 3 s. The
  coordinator now overrides `available` to ride on `BleClient.is_connected`
  directly, so entity availability tracks the live transport rather than
  HA's address-keyed advert bookkeeping. Related: `_pick_best_device` no
  longer mutates `self.address` (the parent class had already captured it
  by value, so the mutation only misled diagnostics); the picked device's
  MAC is now tracked on `RatioBleCoordinator._active_address` and surfaced
  in diagnostics alongside the configured `address` so operators can see
  both the bound address and the scanner currently in use.

## [0.11.0] — 2026-05-15

### Changed

- **BLE sensors now update every ~3 s instead of every 1–5 minutes** ([#32](https://github.com/aaearon/home-assistant-ratio/pull/32)). The
  coordinator no longer connects/pairs/disconnects per poll; it now holds a
  single `BleClient` open continuously and consumes
  `aioratio.BleClient.poll_sensor_values(period=3.0)` — matching the cadence
  the official Ratio app uses (decompiled APK
  `ChargerInformationRepository.java:236` → `POLL_TIME.DEFAULT_BLE = 3s`).
  Each yield pushes a fresh `BleSnapshot` to `self.data` and notifies
  listeners. Combined with a stable `local_name`-keyed advert subscription,
  reconnects fire reliably even when the chosen scanner is an ESPHome
  Bluetooth proxy (which routes adverts under rotating RPAs the parent
  class's address-keyed callback can never resolve). Pins `aioratio[ble]==0.11.0`.
- The `ratio.reconfigure_wifi` service now re-uses the session loop's live
  `BleClient` when one is open, falling back to a one-shot connect only when
  the session is in its reconnect backoff. aioratio's transaction mutex
  serializes the Wi-Fi command against the running 3 s poll.

### Fixed

- **BLE poll fails on every cycle when connecting via an ESPHome BT proxy.** The proxy keeps its `is_paired_` flag per-connection and resets it on every disconnect, so the previous `_try_pair` (which paired on a *separate* `BleakClient` and then dropped the connection) succeeded but did not propagate to the next read — the proxy still issued GATT ops with `ESP_GATT_AUTH_REQ_NONE` and the charger rejected them with `status=15` (Insufficient encryption). Fixed in `aioratio==0.10.2` (and rolled into the `aioratio[ble]==0.11.0` pin) by moving the pair-and-retry into `BleakBleTransport` so it runs on the same `BleakClient` connection as the read. The now-redundant `_try_pair` helper + `RatioBleNotBondedError` retry branch are removed from `RatioBleCoordinator._async_update`. A `RatioBleNotBondedError` reaching the coordinator after the upgrade means aioratio's pair-and-retry itself failed (charger rejected SMP, proxy lacks the `PAIRING` feature flag, etc.) — the repair issue still fires.

## [0.10.2] — 2026-05-15

### Fixed

- **BLE pairing failures were silently swallowed ([#27](https://github.com/aaearon/home-assistant-ratio/issues/27)).** `_try_pair` previously caught all exceptions and returned `False` without logging, so an upgrade-needed `NotImplementedError` from an ESPHome BT proxy was indistinguishable from a transient adapter glitch. The helper now (a) narrows the catch to `BleakError`/`TimeoutError`/`OSError` and logs the concrete exception class + message at `WARNING`, and (b) emits a firmware hint on `NotImplementedError` ("ESPHome BT proxies need firmware 2024.6+ with `bluetooth_proxy: active: true`"). A new `_scanner_info` helper tags every pairing-related log with the concrete scanner class, source, and a `proxy=` flag (using HA's public `BaseHaRemoteScanner` marker), giving reports of BLE-via-proxy issues enough signal to classify the failure mode (firmware-too-old vs. transient adapter glitch vs. wrong scanner routing).
- **Last-session sensors stuck on stale values after a long charging session ([#26](https://github.com/aaearon/home-assistant-ratio/issues/26)).** During a charge, repeated empty `session_history` polls advanced `_last_imported_end_time` to "now", shrinking the next poll's fetch window to the last hour. A session whose begin was more than `HISTORY_OVERLAP_SECONDS` (1 h) before unplug — typical for overnight charges — fell outside that window and was never imported. `_last_imported_end_time` is now anchored only to actual imported session ends, with a separate `_empty_poll_watermark` field handling the "how far back to look" optimization for chargers that haven't yet produced any completed session (so brand-new chargers don't repeat the full 30-day backfill on every poll). Existing affected installs are self-healed on next load: a drifted persisted cursor is clamped back to the latest persisted session end, so the next poll's overlap window catches the missed session(s) without requiring users to remove and re-add the integration.

### Internal

- Tighten pyright surface to zero errors. Removed lazy `# type: ignore` suppressions in `number.py`, `services.py`, and `test_history_coordinator.py` by adopting structural fixes (literal-kwarg `dataclasses.replace`, widened `ServiceResponse` value, assert-then-use pattern). Entity property overrides remain `@property` (matching `CoordinatorEntity`'s dynamic semantics) with documented per-site `# pyright: ignore[reportIncompatibleVariableOverride]` suppressions to bridge the HA `Entity`/`CoordinatorEntity` base-class inconsistency. Test files using HA TypedDicts (`ConfigFlowResult`, `StatisticData`) use a small `_r`/`_sd` cast helper to satisfy `reportTypedDictNotRequiredAccess`.

## [0.10.0] — 2026-05-13

> ⚠️ **BLE feature is included but real-hardware validation is pending community reports.** Discovery/config flow and unit tests are green; the live GATT poll path against a charger has not been fully verified by the maintainer. Existing cloud-only installs are unaffected.

### Added

- **Optional Bluetooth (BLE) support** via the Inspiro IPC GATT protocol. BLE is disabled by default; existing installations are unaffected.
  - When a charger is Bluetooth-bonded with the HA host and BLE is enabled for it via the integration options, three new sensor groups appear per charger: per-phase **voltage** (V), per-phase **current** (A), and **BLE protocol version** — all sourced from the `GetChargerSensorValues` BLE command and all unavailable from the cloud API.
  - BLE sensors go **unavailable** when the charger is out of range or the phone app preempts the GATT link; existing cloud sensors are unaffected.
  - Bond loss (e.g. after a charger factory reset) surfaces as a **Repair issue** with re-bonding instructions.
  - New service: **`ratio.reconfigure_wifi`** (`device_id`, `ssid`, `password?`) — reconnects the charger to a different Wi-Fi SSID via BLE without the official app.
  - Bluetooth discovery: HA automatically discovers Ratio chargers in range (`RATIO_*` advertisement) and prompts to enable BLE for chargers already in your cloud account.
  - Options flow: enable/disable BLE per charger post-setup via **Settings → Devices & Services → Ratio EV Charging → Configure**.
  - BLE coordinator state (address, last poll success, last error) included in the diagnostics download.
- **`aioratio[ble]==0.10.1`** pinned — installs `bleak` + `bleak-retry-connector` as transitive dependencies only when BLE is used.

### Changed

- `manifest.json`: bumped `version` to `0.10.0`, updated `aioratio` requirement to `aioratio[ble]==0.10.1`, added `bluetooth` dependency and Bluetooth discovery matcher (`local_name: "RATIO_*"`, `manufacturer_id: 3071`).

## [0.9.1] — prior release

See git history.
