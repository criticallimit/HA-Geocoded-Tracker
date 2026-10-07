# Changelog

## 0.1.2

- Added an Ingress overview page.
- Shows every detected iCloud tracker and its generated geocoded sensor.
- Displays sensor state, address, zone, coordinates, GPS accuracy and last successful geocoding time.

## 0.1.1

- Match Companion-style geocoded location sensor state behavior.
- Use the active Home Assistant zone as the sensor state when available.
- Fall back to the geocoded address outside zones.

## 0.1.0

- Initial Home Assistant App version.
- Automatic iCloud GPS tracker detection.
- Reverse geocoding through OpenStreetMap Nominatim.
- Companion-style geocoded location sensor attributes.
- Persistent address cache and configurable movement threshold.
