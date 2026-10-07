"""Config flow for HA Geocoded Tracker."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, State
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.selector import (
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
)

from .const import (
    CONF_MIN_DISTANCE,
    CONF_TRACKERS,
    DEFAULT_MIN_DISTANCE,
    DOMAIN,
    MIN_DISTANCE_MAX,
    MIN_DISTANCE_MIN,
)


def _has_coordinates(state: State) -> bool:
    """Return whether a tracker currently exposes usable coordinates."""
    latitude = state.attributes.get("latitude")
    longitude = state.attributes.get("longitude")
    try:
        float(latitude)
        float(longitude)
    except (TypeError, ValueError):
        return False
    return True


def _gps_tracker_candidates(hass: HomeAssistant) -> list[str]:
    """Return positional device trackers, sorted by entity ID."""
    return sorted(
        state.entity_id
        for state in hass.states.async_all(Platform.DEVICE_TRACKER)
        if _has_coordinates(state)
    )


def _schema(default_trackers: list[str], default_distance: float) -> vol.Schema:
    """Build the config form schema."""
    return vol.Schema(
        {
            vol.Required(CONF_TRACKERS, default=default_trackers): EntitySelector(
                EntitySelectorConfig(
                    domain=Platform.DEVICE_TRACKER,
                    multiple=True,
                )
            ),
            vol.Required(CONF_MIN_DISTANCE, default=default_distance): NumberSelector(
                NumberSelectorConfig(
                    min=MIN_DISTANCE_MIN,
                    max=MIN_DISTANCE_MAX,
                    step=5,
                    unit_of_measurement="m",
                    mode=NumberSelectorMode.BOX,
                )
            ),
        }
    )


class GeocodedTrackerConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle the config flow."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Set up the integration."""
        if user_input is not None:
            trackers = list(user_input.get(CONF_TRACKERS, []))
            if not trackers:
                return self.async_show_form(
                    step_id="user",
                    data_schema=_schema(
                        _gps_tracker_candidates(self.hass),
                        DEFAULT_MIN_DISTANCE,
                    ),
                    errors={CONF_TRACKERS: "select_tracker"},
                )

            return self.async_create_entry(
                title="HA Geocoded Tracker",
                data={
                    CONF_TRACKERS: trackers,
                    CONF_MIN_DISTANCE: float(
                        user_input.get(CONF_MIN_DISTANCE, DEFAULT_MIN_DISTANCE)
                    ),
                },
            )

        return self.async_show_form(
            step_id="user",
            data_schema=_schema(
                _gps_tracker_candidates(self.hass),
                DEFAULT_MIN_DISTANCE,
            ),
        )

    @staticmethod
    def async_get_options_flow(config_entry: ConfigEntry) -> config_entries.OptionsFlow:
        """Return the options flow."""
        return GeocodedTrackerOptionsFlow(config_entry)


class GeocodedTrackerOptionsFlow(config_entries.OptionsFlow):
    """Handle integration options."""

    def __init__(self, config_entry: ConfigEntry) -> None:
        """Initialize options flow."""
        self._config_entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Manage tracker selection and movement threshold."""
        current_trackers = list(
            self._config_entry.options.get(
                CONF_TRACKERS,
                self._config_entry.data.get(CONF_TRACKERS, []),
            )
        )
        current_distance = float(
            self._config_entry.options.get(
                CONF_MIN_DISTANCE,
                self._config_entry.data.get(CONF_MIN_DISTANCE, DEFAULT_MIN_DISTANCE),
            )
        )

        if user_input is not None:
            trackers = list(user_input.get(CONF_TRACKERS, []))
            if not trackers:
                return self.async_show_form(
                    step_id="init",
                    data_schema=_schema(current_trackers, current_distance),
                    errors={CONF_TRACKERS: "select_tracker"},
                )

            return self.async_create_entry(
                title="",
                data={
                    CONF_TRACKERS: trackers,
                    CONF_MIN_DISTANCE: float(
                        user_input.get(CONF_MIN_DISTANCE, DEFAULT_MIN_DISTANCE)
                    ),
                },
            )

        return self.async_show_form(
            step_id="init",
            data_schema=_schema(current_trackers, current_distance),
        )
