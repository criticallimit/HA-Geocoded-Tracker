"""HA Geocoded Tracker companion integration."""

from __future__ import annotations

from functools import partial

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_state_change_event

from .const import (
    CONTROL_ENTITY_ID,
    DOMAIN,
    RESTART_ISSUE_ID,
    RUNTIME_ENTITY_ID,
    VERSION,
)
from .geocoder import NominatimGeocoder

PLATFORMS = [Platform.SENSOR]


@callback
def _sync_restart_issue(hass: HomeAssistant) -> None:
    """Create or remove the official restart-required repair."""
    control = hass.states.get(CONTROL_ENTITY_ID)
    required_version = ""
    if control is not None:
        required_version = str(
            control.attributes.get("required_companion_version") or ""
        )

    if required_version and required_version != VERSION:
        ir.async_create_issue(
            hass=hass,
            domain=DOMAIN,
            issue_id=RESTART_ISSUE_ID,
            is_fixable=True,
            issue_domain=DOMAIN,
            severity=ir.IssueSeverity.WARNING,
            translation_key="restart_required",
            translation_placeholders={
                "version": required_version,
            },
        )
        return

    ir.async_delete_issue(hass, DOMAIN, RESTART_ISSUE_ID)


@callback
def _handle_control_change(event: Event, hass: HomeAssistant) -> None:
    """Refresh the restart repair when the App changes its control state."""
    _sync_restart_issue(hass)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up the companion integration."""
    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = {
        "geocoder": NominatimGeocoder(
            async_get_clientsession(hass),
            language=hass.config.language or "de",
        )
    }
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # This state belongs to the running Core process; a file survives restarts
    # and cannot prove that the integration is currently active.
    runtime = hass.states.get(RUNTIME_ENTITY_ID)
    attributes = dict(runtime.attributes) if runtime else {}
    attributes["version"] = VERSION
    hass.states.async_set(RUNTIME_ENTITY_ID, "loaded", attributes)

    entry.async_on_unload(
        async_track_state_change_event(
            hass,
            [CONTROL_ENTITY_ID],
            partial(_handle_control_change, hass=hass),
        )
    )
    _sync_restart_issue(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload the companion integration."""
    manager = hass.data[DOMAIN][entry.entry_id].get("manager")
    if manager:
        await manager.async_flush()
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        hass.states.async_remove(RUNTIME_ENTITY_ID)
        ir.async_delete_issue(hass, DOMAIN, RESTART_ISSUE_ID)
    return unloaded
