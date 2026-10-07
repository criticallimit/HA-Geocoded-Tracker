# Changelog

## 0.1.9

- Replaced the "all GPS trackers" switch with a selectable list of additional GPS trackers.
- iCloud trackers continue to be detected and processed automatically.
- Only explicitly selected non-iCloud GPS trackers are additionally processed.
- Selected trackers remain stored in the app options.

## 0.1.7

- Fixed the Ingress "Zurück zur App" button for the current Home Assistant app route.
- The button now opens `/config/app/<slug>`.

## 0.1.6

- Removed the user-facing minimum-distance and scan-interval settings.
- Tracker checks now use a fixed internal 30-second interval.
- Reverse geocoding only runs after a real coordinate change, with a fixed 5 m GPS-jitter guard.
- Ingress settings are reduced to tracker selection mode and log level.

## 0.1.5

- Added a "Zurück zur App" button to the Ingress page.
- Added editable app settings directly to the Ingress page.
- Settings are persisted through the official Supervisor app-options API.
- Runtime settings are reloaded automatically by the running app.

## 0.1.4

- Fixed Supervisor token visibility by starting the app through s6-overlay `with-contenv`.
- Home Assistant Core API access now receives the Supervisor-provided environment as intended.

## 0.1.3

- Fixed Home Assistant Core API authentication in the App container.
- Explicitly enables Supervisor API access with the Home Assistant role.
- Added compatibility fallback for legacy token environments.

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
