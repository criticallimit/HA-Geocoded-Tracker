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

The app automatically searches Home Assistant for iCloud-style `device_tracker` entities with latitude and longitude. It reverse-geocodes their positions through OpenStreetMap Nominatim and creates sensors such as:

```text
sensor.iphone_von_dirk_geocoded_location
sensor.iphone_von_mo_geocoded_location
```

The sensors expose Companion-style address attributes including street, locality, postal code, country, administrative areas, coordinates, timezone and zones.

## Configuration

The App configuration offers:

- additional GPS trackers selected individually in the Ingress interface
- log level

Tracker scans run every 30 seconds. The companion ignores GPS movement below
5 metres before requesting a new address.

## Companion setup diagnostics

The Ingress page separates the installed version, live loaded version, Config
Entry state, restart requirement and API errors. A Supervisor discovery UUID
means that Supervisor accepted the message; it does not prove that Core loaded
the integration. A Core restart is acknowledged only when the Config Entry is
`loaded` and the running companion reports the required version.

See [the setup audit](docs/companion-setup-audit.md) for the root cause, upstream
references and verification limits. Run the offline regression suite with
`python -m unittest discover -s tests -v`.

## Notes

The app talks to Home Assistant through the internal Core API and does not require a Home Assistant access token from the user.

Coordinates are sent to the public OpenStreetMap Nominatim service for reverse geocoding.

## License

MIT
