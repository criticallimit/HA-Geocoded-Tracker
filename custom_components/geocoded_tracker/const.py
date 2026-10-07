"""Constants for HA Geocoded Tracker."""

DOMAIN = "geocoded_tracker"
PLATFORMS = ["sensor"]

CONF_TRACKERS = "trackers"
CONF_MIN_DISTANCE = "min_distance"

DEFAULT_MIN_DISTANCE = 25
MIN_DISTANCE_MIN = 0
MIN_DISTANCE_MAX = 1000

NOMINATIM_URL = "https://nominatim.openstreetmap.org/reverse"
USER_AGENT = (
    "HA-Geocoded-Tracker/0.1.0 "
    "(+https://github.com/criticallimit/HA-Geocoded-Tracker)"
)
REQUEST_INTERVAL_SECONDS = 1.1
REQUEST_TIMEOUT_SECONDS = 15
