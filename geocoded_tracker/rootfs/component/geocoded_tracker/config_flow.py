"""Config flow for HA Geocoded Tracker."""
from __future__ import annotations

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResult

from .const import DOMAIN


class GeocodedTrackerConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Create the single companion integration entry."""

    VERSION = 1

    async def async_step_user(self, user_input=None) -> FlowResult:
        """Create the entry without additional user configuration."""
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        return self.async_create_entry(title="HA Geocoded Tracker", data={})
