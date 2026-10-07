# HA Geocoded Tracker

HA Geocoded Tracker creates Companion-style **Geocoded Location** sensors from existing Home Assistant GPS device trackers.

The app also provides an **Ingress overview** in Home Assistant. It lists each detected iCloud tracker next to the generated sensor and shows its current state, address, zone, coordinates, GPS accuracy and the time of the last successful reverse-geocoding request.

The app is designed primarily for iCloud-based trackers. It automatically detects trackers that expose latitude/longitude together with the iCloud-style position attributes and creates a geocoded sensor for each one.

## How it works

The app reads Home Assistant states through the internal Core API. Apps can use this API when `homeassistant_api: true` is enabled.

For every detected tracker, the app:

1. Reads latitude and longitude.
2. Reverse-geocodes the position through OpenStreetMap Nominatim.
3. Creates or updates a Home Assistant sensor.
4. Reuses the previous address until the tracker moves farther than the configured minimum distance.
5. Keeps the last valid geocoded result when Nominatim is temporarily unavailable.

A tracker named:

```text
iPhone von Dirk
```

normally creates:

```text
sensor.iphone_von_dirk_geocoded_location
```

## Sensor attributes

The generated sensor contains:

- Administrative Area
- Areas Of Interest
- Country
- Inland Water
- ISO Country Code
- Locality
- Location
- Name
- Ocean
- Postal Code
- Sub Administrative Area
- Sub Locality
- Sub Thoroughfare
- Thoroughfare
- Time Zone
- Zones

It also uses `mdi:map` and a friendly name ending in `Geocoded Location`.

## Configuration

### `min_distance`

Minimum movement in metres before a new reverse-geocoding request is made.

Default:

```yaml
min_distance: 25
```

### `scan_interval`

How often the app checks Home Assistant for changed tracker positions.

This does **not** mean Nominatim is called every scan. A geocoding request is only made when a tracker has moved far enough.

Default:

```yaml
scan_interval: 30
```

### `include_all_gps_trackers`

By default the app uses an iCloud-specific attribute signature. Enable this option to process every `device_tracker` that currently exposes latitude and longitude.

Default:

```yaml
include_all_gps_trackers: false
```

### `log_level`

Available values:

```text
debug
info
warning
error
```

## Existing YAML sensors

Do not run an old REST/template implementation with the same target entity IDs at the same time. Remove the old geocoding REST/template sensors once this app is working.

## Privacy

Coordinates are sent to the public OpenStreetMap Nominatim reverse-geocoding service. Home Assistant credentials are not sent to Nominatim.

## Nominatim usage

The app serializes requests and waits at least 1.1 seconds between Nominatim requests. It also caches results and only requests a new address after the configured movement threshold is exceeded.
