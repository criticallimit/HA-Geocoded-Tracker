"""HA Geocoded Tracker companion integration."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from pathlib import Path

from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN, VERSION
from .geocoder import NominatimGeocoder

PLATFORMS = [Platform.SENSOR]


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

    loaded_version_file = Path(hass.config.path(".geocoded_tracker_loaded_version"))
    await hass.async_add_executor_job(
        loaded_version_file.write_text,
        VERSION,
        "utf-8",
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload the companion integration."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unloaded
