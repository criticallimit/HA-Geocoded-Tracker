# Full add-on audit, 0.1.27

Reviewed the container/build configuration, config mount and installer, Supervisor
discovery and Core startup, REST diagnostics and options, config flow, entry
setup/unload, Repairs/translations, source selection, sensor lifecycle, reverse
geocoding, restoration, and Ingress. Changes are on `main`; no release or tag.

## Confirmed faults and fixes

| Fault in previous code | Correction |
| --- | --- |
| A failed first geocode stayed unavailable until another source event. | A failed request schedules a retry after 60 seconds using the current source state. GPS changes cannot bypass this backoff. Removal cancels the retry. |
| `Location` changed before a successful geocode, but restore treated it as the address position. | Persist `geocoded_coordinates` independently from current `Location`; restore only the successful position. Legacy restored addresses are refreshed once. |
| Every source event queued a separate request for potentially obsolete coordinates. | One worker per sensor retains only the latest pending event. Entry-owned background tasks do not block startup and are canceled on unload; entity removal also cancels its worker. |
| A queued reconciliation could recreate sensors after unload, or miss a selection change while removing an entity. | Entry-owned reconciliation, a pending flag, and an explicit stopped state prevent both cases. |
| The geocoder accepted Core's shared HTTP session but ignored it and used an unmanaged thread. Network failures beyond urllib's limited exceptions could escape. | Use the shared aiohttp session, explicit timeout, handled HTTP/JSON/connection errors, and cancellation propagation. |
| Native trackers without `in_zones` lost their active zone. | Fall back to the tracker's native zone state, including the friendly name of `zone.home`. |
| `nan`, infinity and out-of-range coordinates were accepted; rounding could break distance calculation. | Validate finite latitude/longitude and geographic bounds; clamp the haversine input. Bound the sensor state to Core's 255-character limit. |
| Restart after an interrupted installation could erase the only backup. | Recover the previous directory before installation, validate source/staged copies, restore on swap failure, and record the restart marker before swapping. Compare file contents and ignore generated Python caches; an unchanged App restart does not replace the package. |
| Ingress froze its optional tracker list after the first response, even before the initial scan. Unavailable selected trackers could not be deselected. | Refresh the list when candidates/options change while retaining unsaved choices. Allow deselecting unavailable saved trackers. |
| Settings POSTs could collide on the same temporary file; an unacknowledged Supervisor response was treated as success. | Serialize writes, require Supervisor `result: ok`, preserve other options, validate IDs/body size, and show storage errors. |
| Ingress labeled any sensor update as the last successful geocode and escaped some values twice. Every browser poll also fetched Supervisor metadata. | Show the successful geocode timestamp/error explicitly, escape once, and cache metadata from discovery. Prevent overlapping status requests. |

Existing sensor unique IDs, registered entity IDs, devices, manual choices,
config entries, and automatic selection of native iCloud trackers are preserved.
An `_2` assigned earlier by Core is not renamed automatically; existing template
references must continue to use their configured entity ID.

## Geocoding service

The public Nominatim service remains the default. Successful coordinate lookups
are cached (at most 256 positions). Automatic requests to the public hostname
are serialized with at least 15.1 seconds after the previous response, below
four requests/minute for long-running use. A failed lookup retries no sooner
than 60 seconds. This means multiple moving phones may wait longer for an address.

Set `geocoding_url` in the App configuration to a Nominatim-compatible reverse
endpoint to switch providers without updating the software. No Home Assistant
token or embedded URL credentials are sent to that endpoint. Changing the URL
clears the provider cache and refreshes addresses after the next control scan.
Ingress links OpenStreetMap attribution and the
[Nominatim usage policy](https://operations.osmfoundation.org/policies/nominatim/).
The public service has no availability guarantee; provider outages retain the
last valid address and expose an error. Use a suitable private/hosted provider
for substantial traffic. Service restrictions apply across installations.

## Home Assistant compatibility

The visibility/startup corrections from previous versions remain: `service`
integration type, declared Supervisor discovery, direct `async_step_hassio`
entry creation, cached Core manifest restart, and event-loop-safe Repair callbacks.
There is no need to change these working paths or access Core storage files.

The new worker uses `ConfigEntry.async_create_background_task`; short
reconciliation uses `ConfigEntry.async_create_task`. Both are public lifecycle
APIs in stable Core 2026.9.4 and the current `dev` branch. Home Assistant owns
the shared session. There is no dependency on a particular form-schema library.

The new GitHub Actions workflow runs offline regressions on Python 3.12/3.14,
checks Python and shell syntax, and separately imports all companion modules
against actual stable/development Core installations. It also exercises a real
Core state-change callback. These checks run on pushes/PRs and weekly, so a
future public API break can be detected before an App update. A future Core
release, Python dependency, or Supervisor behavior cannot be guaranteed today.

Primary references:

- [Core config-entry task lifecycle, stable](https://github.com/home-assistant/core/blob/2026.9.4/homeassistant/config_entries.py)
- [Core config-entry task lifecycle, development](https://github.com/home-assistant/core/blob/dev/homeassistant/config_entries.py)
- [Async Core integration guidance](https://developers.home-assistant.io/docs/asyncio_working_with_async/)
- [Callback/thread-safety guidance](https://developers.home-assistant.io/docs/asyncio_thread_safety/)
- [Original discovery/visibility audit](companion-setup-audit.md)

## Validation and upgrade

Local validation: 54 passing regression tests, Ruff semantic/import checks,
Python/JSON/YAML parsing, POSIX shell parsing, and executable Ingress JavaScript regressions. Tests include real temporary
filesystem swaps and explicit HA boundary doubles; they do not boot HA OS or
Supervisor. The separate stable/dev Core workflow must complete successfully
before claiming those live import checks passed. A full installation/UI check
still requires the user's Home Assistant system.

Changed files: `config.yaml`; `rootfs/app.py`, `run.sh`, and new
`install_companion.py`; companion `const.py`, `manifest.json`, `geocoder.py`,
`sensor.py`; `.github/workflows/checks.yml`; new regression/API checks and the
existing tests; `README.md`, `DOCS.md` and this report. Companion `__init__.py`,
`config_flow.py` and `repairs.py` have formatting-only changes.

Update/start App **0.1.27**, then restart **Home Assistant Core once** to load
the changed companion. Do not delete the integration or its sensors. After the
next scan Ingress should show installed/loaded version 0.1.27, entry `loaded`,
and no restart requirement. Future App restarts with unchanged files require
no further Core restart. Always bump the companion version when changing its
code: the running-version handshake identifies the imported version, not a
hash of live Python modules.
