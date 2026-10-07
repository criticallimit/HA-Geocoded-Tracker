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

## What it does

The app automatically searches Home Assistant for iCloud-style `device_tracker` entities with latitude and longitude. It reverse-geocodes their positions through OpenStreetMap Nominatim and creates sensors such as:

```text
sensor.iphone_von_dirk_geocoded_location
sensor.iphone_von_mo_geocoded_location
```

The sensors expose Companion-style address attributes including street, locality, postal code, country, administrative areas, coordinates, timezone and zones.

## Configuration

The App configuration offers:

- minimum movement before a new geocoding request (default 25 m)
- Home Assistant tracker scan interval (default 30 s)
- optional support for all GPS device trackers instead of only iCloud-style trackers
- log level

## Notes

The app talks to Home Assistant through the internal Core API and does not require a Home Assistant access token from the user.

Coordinates are sent to the public OpenStreetMap Nominatim service for reverse geocoding.

## License

MIT
