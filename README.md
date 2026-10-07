# HA Geocoded Tracker

A Home Assistant **App** (formerly add-on) that automatically creates geocoded location sensors from iCloud GPS device trackers.

## Installation

Add this repository in Home Assistant:

**Settings → Apps → Install app → ⋮ → Repositories**

```text
https://github.com/criticallimit/HA-Geocoded-Tracker
```

After the repository is added, install **HA Geocoded Tracker** from the App Store and start it.

No HACS installation and no YAML sensor configuration are required.

After the App has started and installed its bundled companion, restart **Home
Assistant Core once**. Keep the App running during that restart. The companion
then appears under **Settings → Devices & services → Integrations** as
**HA Geocoded Tracker**. Updating to 0.1.24 also requires this one-time restart
because the integration manifest and loaded Python code have changed.

## What it does

The companion automatically selects `device_tracker` entities owned by Home Assistant's `icloud` integration. It uses the entity/config-entry registries, so other trackers belonging to the same iPhone are not automatically selected. Once coordinates are available, it reverse-geocodes their positions through OpenStreetMap Nominatim and creates sensors such as:

```text
sensor.iphone_von_dirk_geocoded_location
sensor.iphone_von_mo_geocoded_location
```

The sensors expose Companion-style address attributes including street, locality, postal code, country, administrative areas, coordinates, timezone and zones.

## Configuration

The App configuration offers:

- additional GPS trackers selected individually in the Ingress interface
- log level
- a Nominatim-compatible reverse-geocoding endpoint (`geocoding_url`)

Tracker scans run every 30 seconds. The companion ignores GPS movement below
5 metres before requesting a new address.

## Companion setup diagnostics

The Ingress page separates the installed version, live loaded version, Config
Entry state, restart requirement and API errors. A Supervisor discovery UUID
means that Supervisor accepted the message; it does not prove that Core loaded
the integration. A Core restart is acknowledged only when the Config Entry is
`loaded` and the running companion reports the required version.

From **0.1.25**, Ingress reads the actual registered address-sensor ID reported
by the companion, including renamed or suffixed IDs. It distinguishes an active
sensor waiting for an address from an unloaded `restored: true` placeholder.
Update/start the App, then restart Core once to activate this companion update.

See [the setup audit](docs/companion-setup-audit.md) for the root cause, upstream
references and verification limits. Run the offline regression suite with
`python -m unittest discover -s tests -v`.

Version **0.1.27** adds automatic geocoding recovery, accurate restoration and
timestamps, safer installation/unload, and corrected Ingress settings. Update
the App and restart Core once. See [the full audit](docs/addon-audit-0.1.27.md)
for the confirmed faults, validation and compatibility checks. Install `aiohttp`
before running the offline tests; it is already provided by Home Assistant Core.

The public Nominatim endpoint is limited to four automatic requests per minute
per installation and caches successful positions. For more traffic, configure
a suitable Nominatim-compatible provider. Follow the
[service usage policy](https://operations.osmfoundation.org/policies/nominatim/).
Address data: [© OpenStreetMap contributors](https://www.openstreetmap.org/copyright).

## Notes

The app talks to Home Assistant through the internal Core API and does not require a Home Assistant access token from the user.

Coordinates are sent to the public OpenStreetMap Nominatim service for reverse geocoding.

## License

MIT
