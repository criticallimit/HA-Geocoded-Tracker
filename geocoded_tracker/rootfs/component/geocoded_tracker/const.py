"""Constants for HA Geocoded Tracker."""

DOMAIN = "geocoded_tracker"
VERSION = "1.0.2"
RUNTIME_ENTITY_ID = "geocoded_tracker.companion"
CONTROL_ENTITY_ID = "sensor.ha_geocoded_tracker_control"
RESTART_ISSUE_ID = "restart_required"
GPS_JITTER_THRESHOLD_METERS = 5.0
NOMINATIM_URL = "https://nominatim.openstreetmap.org/reverse"
REQUEST_INTERVAL_SECONDS = 1.1
REQUEST_TIMEOUT_SECONDS = 15
USER_AGENT = (
    "HA-Geocoded-Tracker/1.0.2 (https://github.com/criticallimit/HA-Geocoded-Tracker)"
)
