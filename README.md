# HA Geocoded Tracker

Home Assistant custom integration that creates geocoded location sensors from existing GPS `device_tracker` entities.

## Features

- UI setup via **Settings → Devices & services → Add integration**
- Automatically preselects `device_tracker` entities that currently expose latitude and longitude
- Lets you choose which trackers should get a geocoded sensor
- Reverse geocoding through OpenStreetMap Nominatim
- Updates on tracker state changes instead of fixed polling
- Configurable minimum movement distance to avoid unnecessary requests
- Preserves the last valid geocoded result if a request fails
- Throttles Nominatim requests to respect the public service usage policy
- German and English UI translations

Each selected tracker gets a sensor named like:

```text
iPhone von Dirk Geocoded Location
```

with attributes compatible with Home Assistant Companion-style geocoded location sensors:

```text
Administrative Area
Areas Of Interest
Country
Inland Water
ISO Country Code
Locality
Location
Name
Ocean
Postal Code
Sub Administrative Area
Sub Locality
Sub Thoroughfare
Thoroughfare
Time Zone
Zones
```

## Installation

### Manual

Copy:

```text
custom_components/geocoded_tracker
```

to:

```text
/config/custom_components/geocoded_tracker
```

and restart Home Assistant.

### HACS

This repository is structured as a HACS custom integration. Add the repository as a custom repository of type **Integration**, install it, and restart Home Assistant.

## Configuration

1. Open **Settings → Devices & services**.
2. Select **Add integration**.
3. Search for **HA Geocoded Tracker**.
4. Select the GPS trackers that should receive a geocoded location sensor.
5. Choose the minimum movement distance. The default is 25 metres.

Trackers that currently expose latitude and longitude are preselected automatically.

## Updating tracker selection

Open the integration's **Configure** dialog to change the selected trackers or the minimum movement distance.

## Reverse geocoding

The integration uses the public OpenStreetMap Nominatim reverse-geocoding service. It does not poll on a fixed interval. Requests are made when a selected tracker moves far enough from its last geocoded position. Requests are serialized and rate-limited.

## Notes

Reverse geocoding returns the nearest suitable OpenStreetMap address object. GPS accuracy and map data can therefore cause a neighbouring address or road to be returned.

## License

MIT
