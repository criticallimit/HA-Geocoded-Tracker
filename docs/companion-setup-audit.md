# Companion setup audit (2026-10-07)

## Follow-up: missing restart Repair after an App update (0.1.26)

The control-state listener in `__init__.py` used an undecorated lambda wrapping
the decorated `_handle_control_change`. Core classifies the outer callable:
an undecorated synchronous lambda is an executor job, even if it calls a
`@callback` function internally. Therefore update-time Repair creation/deletion
ran outside the Core event-loop thread. Setup-time synchronization ran directly
on the loop, which could mask this defect during initial checks.

The listener now uses `functools.partial` around the decorated callback. Core
unwraps partials for job classification and dispatches it on the event loop.
See [Core job classification](https://github.com/home-assistant/core/blob/2026.9.4/homeassistant/core.py)
and [issue-registry async/thread-safe APIs](https://github.com/home-assistant/core/blob/2026.9.4/homeassistant/helpers/issue_registry.py).

Three additional regressions cover update-time issue creation and removal,
an already pending update at setup, and a matching loaded version. The previous
lambda fails the update regression's thread guard; the corrected listener passes.
All 27 offline tests pass. Actual issue visibility still needs checking on the
user's Core; these tests use HA boundary doubles.

Update/start App 0.1.26 and restart Core once manually to load the corrected
listener. The old running Companion cannot acquire this fix merely by copying
new files. Subsequent companion-version updates should create a fixable warning
under **Settings → System → Repairs** once the App posts the required version
(normally on its next 30-second scan). An unloaded companion cannot create
Repairs, so Ingress provides the first-install/unloaded restart hint separately.

## Follow-up: unloaded address sensor and iCloud selection (0.1.25)

The user supplied a state screenshot of `sensor.iphone_von_mo_geocoded_location`
showing `unavailable` and `restored: true`, with no address attributes. Core's
[entity restore mechanism](https://github.com/home-assistant/core/blob/2026.9.4/homeassistant/helpers/entity_registry.py)
writes this placeholder when a registered enabled entity has no active state at
startup. It is not evidence of a failed Nominatim request. The screenshots
identify the source tracker but do not expose its integration registry record
or full state attributes, so the exact installation-specific trigger remains
unobserved.

The old selector required `tracking_type: position` and two iCloud-like state
attributes, and excluded trackers without coordinates. This can skip a genuine
iCloud tracker during setup or drop it during a transient state. A regression
reproduces an unloaded placeholder with a real iCloud registry entry, valid GPS
coordinates and absent attribute markers. The corrected selector uses entity
platform/config-entry ownership (`icloud`), excludes disabled entries and
retains membership through missing/temporary state attributes. Sensors are
created when coordinates are available. Explicit extra-tracker selection is
preserved. Other integrations tracking the same phone are not auto-selected.

The companion now publishes registered iCloud source IDs and an address-sensor
map through its live runtime state. The App consumes this map instead of
guessing IDs, and shows an explicit unloaded/restored status. Sensor IDs chosen
by Home Assistant or the user are preserved; they are no longer forcibly renamed
from `async_added_to_hass`. Each active sensor exposes `source_entity_id`.
Both App and companion are 0.1.25; update/start the App, then restart Core once.

The suite now has 24 passing offline tests. New cases cover multiple trackers
of one phone, disabled/non-tracker entries, marker-free iCloud ownership,
explicit extras, placeholder takeover and geocoding, temporary missing GPS,
registered sensor suffixes/renames and the displayed restored status. The
boundary doubles do not replace verification on the user's running Core.

Baseline: `main` at `d4a33e8`. All repository source files were inspected.
No access to the affected Home Assistant installation or its logs was available.

## Proven primary cause

The manifest declared `integration_type: helper`. The frontend Integrations tab
requests only `device`, `hub`, `service`, and `hardware`. Core applies that filter
to the manifest. Thus even a successfully created and loaded entry is excluded
from this page. Repeating discovery or removing a confirmation step cannot fix
that classification. The companion now declares `service`.

References inspected:

- [Frontend Integrations subscription](https://github.com/home-assistant/frontend/blob/dev/src/panels/config/integrations/ha-config-integrations.ts)
- [Core 2026.9.4 entry filtering](https://github.com/home-assistant/core/blob/2026.9.4/homeassistant/components/config/config_entries.py)
- [Manifest integration types](https://developers.home-assistant.io/docs/creating_integration_manifest/#integration-type)

## Additional defects and corrections

- A persistent `.geocoded_tracker_loaded_version` file could outlive a Core
  restart, unloaded entry or failed setup. It is no longer used as evidence.
  The companion publishes `geocoded_tracker.companion` in the current Core state
  machine. The App requires both this live version and a `loaded` Config Entry
  before acknowledging an update. Successful unload removes the runtime state
  and restart Repair. Old version files are harmless and ignored.
- The restart requirement was only exposed to the companion through a control
  state. On first installation, an unloaded companion cannot create a Repair.
  Ingress now displays the restart requirement directly, and the installer logs
  it. Core is not restarted automatically.
- Config Entry API errors and malformed responses were silently treated as an
  empty list. Diagnostics now distinguish an API failure from a missing entry.
- Discovery acceptance was treated as success even without an `ok` result/UUID.
  Acknowledgement is now validated. The App waits for Core's `RUNNING` state
  before publishing. Discovery includes the companion version: Supervisor
  suppresses identical messages, but pushes changed configurations. Acceptance
  still does not mean that the asynchronous Core config flow succeeded.
- The sensor platform listened only to tracker IDs present at platform setup.
  It now uses a domain-filtered listener, including trackers created later.
  Previously the App's periodic control updates happened to compensate for this.
- Config flow uses the Supervisor discovery UUID for deduplication and preserves
  existing manual/legacy entries through its single-entry guard. Empty manual
  and Repair forms omit a schema, avoiding a dependency on a specific schema
  library during Core's voluptuous/probatio transition. `probatio` is already
  present in 2026.9.4 dependencies; its import is **not** a proven primary cause.
- The installer refuses a missing `/homeassistant` directory and records the
  pending version only after the staged installation succeeds.

## Paths and APIs that were already correct

`config.yaml` declares `discovery: [geocoded_tracker]`, `homeassistant_api`,
`hassio_api`, and a writable `homeassistant_config` mount. That mount is
`/homeassistant` in the App and the same config directory used by Core.
`run.sh` stages the full companion below `custom_components/geocoded_tracker`,
validates Python/JSON and manifest/runtime versions, and restores its backup
on a failed final move. The Dockerfile copies the bundle and starts this script.

`POST http://supervisor/discovery` with a declared service is correct. The App
must not use the Core-only discovery-list endpoint. The Supervisor stores
messages, and Core replays discoveries for running Apps during startup.
`HassioServiceInfo` and `async_step_hassio` are the correct interfaces. Direct
`async_create_entry` needs no confirmation. A Config Entry exists independently
of whether any GPS tracker is currently available. Sensor forwarding, Restore
State, entity-registry association and the Repairs factory have valid APIs.

The domain-filtered REST endpoint
`/core/api/config/config_entries/entry?domain=geocoded_tracker` exists; replacing
it with WebSockets is not required. Supervisor/Core requests use the supplied
Supervisor token, not a user-created long-lived token.

References:

- [Supervisor discovery API and authorization](https://github.com/home-assistant/supervisor/blob/main/supervisor/api/discovery.py)
- [Supervisor persistence and duplicate suppression](https://github.com/home-assistant/supervisor/blob/main/supervisor/discovery/__init__.py)
- [Core Supervisor discovery dispatch](https://github.com/home-assistant/core/blob/2026.9.4/homeassistant/components/hassio/discovery.py)
- [Core cached custom integrations](https://github.com/home-assistant/core/blob/2026.9.4/homeassistant/loader.py)
- [Core event helpers](https://github.com/home-assistant/core/blob/2026.9.4/homeassistant/helpers/event.py)
- [Core stable dependencies](https://github.com/home-assistant/core/blob/2026.9.4/pyproject.toml)

## Upgrade and verification

1. Refresh the App repository and update/build App **0.1.24** from `main`.
2. Start the App and let it copy companion **0.1.24**.
3. Restart **Core once**, keeping the App running. Core caches custom integration
   manifests and imported Python modules, so restarting only the App is insufficient.
4. Check **Devices & services → Integrations → HA Geocoded Tracker**. Existing
   entries remain intact. Ingress should show entry state `loaded`, both versions
   `0.1.24`, and no restart requirement after its next 30-second scan.

No release or tag is necessary; the version bump enables App update detection.

The offline tests execute App logic and companion flow/Repair decisions with
explicit HA boundary doubles. They cover discovery acknowledgement, duplicate
entries, manual setup, restart confirmation, live version acknowledgement,
diagnostic failures, startup waiting, Python/JSON parsing and manifest/version
consistency. These checks are not an end-to-end Core/Supervisor boot test.
The user's installed Core version, actual filesystem and final UI result still
require verification on the installation; this audit does not claim they were
observed remotely.
