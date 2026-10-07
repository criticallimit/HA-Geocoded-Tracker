# HA Geocoded Tracker

HA Geocoded Tracker creates Companion-style **Geocoded Location** sensors from GPS-based Home Assistant `device_tracker` entities.

Trackers owned by the `icloud` integration are detected automatically through
Home Assistant's entity/config-entry registries. Other trackers from the same
iPhone are not automatically selected. Additional GPS trackers can be selected
individually in the Ingress web interface.

The App includes a small Home Assistant companion integration. This companion integration creates the geocoded sensors as real Home Assistant entities and assigns each sensor to the same Home Assistant device as its source `device_tracker`. This makes the generated sensor appear directly on the corresponding iCloud device page.

After installing or updating to the first version that contains the companion integration, **Home Assistant Core must be restarted once** so Home Assistant can load the new custom component. The App then creates the companion integration entry automatically.

Updating to **0.1.24** also requires one Core restart after the App has started.
Keep the App running. This corrects the companion's classification from a Helper
to a Service, so it appears on **Settings → Devices & services → Integrations**.
An existing entry is preserved; do not delete it or reinstall the integration.

Ingress shows the installed and live loaded versions separately. A discovery UUID
only confirms Supervisor acceptance. The restart hint remains until Core reports
a loaded Config Entry and the running companion reports the required version.
This hint also works on first installation, before the companion can create a
Repair. API failures are shown as diagnostic errors, not as missing entries.

Version **0.1.25** also requires one Core restart after updating/starting the
App. It replaces attribute-based iCloud detection and reports the actual
registered address sensor ID. Ingress marks `restored: true` placeholders as
not loaded, separately from a running sensor which has not received an address.

Version **0.1.26** fixes update-time restart Repairs. Update/start the App and
restart Core once manually to load this fix. Subsequent companion updates show
**Restart required** under **Settings → System → Repairs** when the previous
companion is loaded. The App checks every 30 seconds. When no companion is
loaded yet, use the restart hint in Ingress.

For each active tracker, the system:

- reads the current latitude and longitude from Home Assistant,
- reverse-geocodes the position through OpenStreetMap Nominatim,
- creates or updates a matching `sensor.*_geocoded_location`,
- assigns that sensor to the source tracker's existing Home Assistant device,
- exposes street, house number, locality, postal code, country and administrative areas,
- mirrors Home Assistant zones in the generated sensor,
- uses the active zone as the sensor state while inside a zone,
- otherwise uses the geocoded address as the sensor state,
- keeps the last valid address if reverse geocoding is temporarily unavailable,
- ignores small GPS jitter before requesting a new address.

The Ingress page shows the detected trackers, their generated sensors, current position information and the time of the last successful geocoding. It also allows additional GPS trackers to be selected.

Coordinates are sent to the public OpenStreetMap Nominatim service for reverse geocoding. Home Assistant credentials are not sent to Nominatim.

Version **0.1.27** needs one Core restart after updating/starting the App. It
retries failed address lookups after 60 seconds, coalesces rapid position events,
restores the coordinates of the last successful lookup separately, and displays
the actual successful timestamp/error. Sensor IDs and names are preserved.

The public endpoint caches results and processes at most four automatic requests
per minute, shared by all trackers in this installation. Multiple moving devices
may therefore wait longer for addresses. `geocoding_url` in App configuration
can select another Nominatim-compatible `/reverse` endpoint without a software
update. Follow the [Nominatim policy](https://operations.osmfoundation.org/policies/nominatim/);
use an appropriate private/hosted service for substantial traffic. Address data:
[© OpenStreetMap contributors](https://www.openstreetmap.org/copyright).
