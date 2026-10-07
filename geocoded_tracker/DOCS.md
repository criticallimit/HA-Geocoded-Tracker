# HA Geocoded Tracker

HA Geocoded Tracker creates Companion-style **Geocoded Location** sensors from GPS-based Home Assistant `device_tracker` entities.

The app is designed primarily for iCloud trackers. Compatible iCloud trackers are detected automatically. Additional GPS trackers can be selected individually in the Ingress web interface.

For each active tracker, the app:

- reads the current latitude and longitude from Home Assistant,
- reverse-geocodes the position through OpenStreetMap Nominatim,
- creates or updates a matching `sensor.*_geocoded_location`,
- exposes address data such as street, house number, locality, postal code, country and administrative areas,
- mirrors Home Assistant zones in the generated sensor,
- uses the active zone as the sensor state when the tracker is inside a zone,
- otherwise uses the geocoded address as the sensor state,
- keeps the last valid address if reverse geocoding is temporarily unavailable,
- ignores small GPS jitter before requesting a new address.

The Ingress page shows the detected trackers, the generated sensors, current position information and the time of the last successful geocoding. It also allows additional GPS trackers to be selected.

Coordinates are sent to the public OpenStreetMap Nominatim service for reverse geocoding. Home Assistant credentials are not sent to Nominatim.
