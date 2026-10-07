"""Config flow for HA Geocoded Tracker."""
from __future__ import annotations

from typing import Any

import probatio

from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.helpers.service_info.hassio import HassioServiceInfo

from .const import DOMAIN


class GeocodedTrackerConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle setup of the companion integration."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Allow manual setup from Devices & services."""
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")

        if user_input is None:
            return self.async_show_form(
                step_id="user",
                data_schema=probatio.Schema({}),
            )

        return self.async_create_entry(title="HA Geocoded Tracker", data={})

    async def async_step_hassio(
        self, discovery_info: HassioServiceInfo
    ) -> ConfigFlowResult:
        """Create the integration directly from official Supervisor discovery."""
        await self._async_handle_discovery_without_unique_id()

        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")

        return self.async_create_entry(
            title="HA Geocoded Tracker",
            data={
                "discovered_by": "hassio",
                "app_slug": discovery_info.slug,
            },
        )
