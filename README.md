# HA Geocoded Tracker

**Turn your iCloud device locations into readable addresses.**

HA Geocoded Tracker adds location sensors with street, house number, postal code and city. Inside a Home Assistant zone, the sensor shows its name instead.

## Features

- Automatically discovers iCloud device trackers; optional additional GPS trackers.
- Real companion sensor entities for dashboards and automations.
- Retains the last known location and zone for up to twelve hours when a device is offline.
- Manual location refresh through Home Assistant’s `icloud.update` action.
- Live overview updates from filtered Home Assistant events without periodic polling. Data is reconciled on startup, reconnects, tracker registry/selection changes and manual location updates. Visible pages receive status changes over a stream; hidden pages disconnect. Connection failures trigger reconnection, with a fresh snapshot when the stream returns.
- English, German, French, Spanish, Italian, Dutch, Polish, Danish, Norwegian (Bokmål) and Swedish across the interface, app options, companion setup and restart notices.
- Automatic language and light/dark appearance from the signed-in Home Assistant profile. Browser language and system appearance serve as fallback; unsupported languages use English.
- Localized **Info and help** inside the app UI. Home Assistant’s native README/documentation tabs serve fixed Markdown files, so those contain multilingual information rather than automatic language switching.

## Installation

Requires Home Assistant with Supervisor and the iCloud integration supplying location data.

1. Under **Settings → Apps → Install app → ⋮ → Repositories**, add `https://github.com/criticallimit/HA-Geocoded-Tracker`.
2. Install and start **HA Geocoded Tracker**.
3. Restart Home Assistant once while keeping the app running.
4. Open the app UI. Your devices appear as their location data becomes available.

After companion updates, follow Home Assistant’s restart notice. When upgrading from a preview version to 1.0.0, restart Home Assistant once to load the companion integration. Existing device names, addresses, zone names, entity IDs and technical sensor attributes are preserved.

## Privacy and troubleshooting

Only device coordinates are sent to the configured reverse-geocoding service (OpenStreetMap Nominatim by default). Home Assistant credentials and device names are not sent. Temporary lookup failures are retried automatically; incomplete map data may leave some address fields missing.

See **Info and help** in the app UI or the [documentation](geocoded_tracker/DOCS.md). [Report an issue](https://github.com/criticallimit/HA-Geocoded-Tracker/issues).

[© OpenStreetMap contributors](https://www.openstreetmap.org/copyright) · [Nominatim usage policy](https://operations.osmfoundation.org/policies/nominatim/) · [MIT license](LICENSE)

