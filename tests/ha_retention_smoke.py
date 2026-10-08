"""Exercise actual Core registry, entity platform, storage, restore and timers.

Called by ha_api_smoke.py in the stable/dev Core CI jobs, separately from doubles.
Only the reverse-geocoding network boundary is replaced.
"""

import asyncio
from datetime import UTC, datetime, timedelta
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

from homeassistant.config_entries import ConfigEntries
from homeassistant.core import CoreState
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers import restore_state
from homeassistant.helpers.entity_platform import EntityPlatform


async def check_retention(hass, sensor):
    hass.config_entries = ConfigEntries(hass, {})
    hass.state = CoreState.running
    hass.config.set_time_zone("Europe/Berlin")
    await dr.async_load(hass)
    await er.async_load(hass)
    await restore_state.async_load(hass)
    registry = er.async_get(hass)
    source = registry.async_get_or_create(
        "device_tracker", "icloud", "phone", suggested_object_id="mo"
    )
    source_id = source.entity_id
    legacy = registry.async_get_or_create(
        "sensor",
        "geocoded_tracker",
        f"{source_id}_geocoded_location",
        suggested_object_id="custom_address",
    )
    target_id = legacy.entity_id
    hass.states.async_set(source_id, "Schule", {"latitude": 51, "longitude": 6})
    geocoder = SimpleNamespace(
        provider_id="test",
        async_reverse=AsyncMock(return_value={"address": {"road": "A"}}),
    )
    # Real Core platform/registry/RestoreSensor, without booting an iCloud account.
    platform = EntityPlatform(
        hass=hass,
        logger=logging.getLogger(__name__),
        domain="sensor",
        platform_name="geocoded_tracker",
        platform=None,
        scan_interval=timedelta(seconds=30),
        entity_namespace=None,
    )
    pending = []
    entry = SimpleNamespace(entry_id="retention_probe")
    entry.async_create_task = lambda hass, coro, name, **kwargs: hass.async_create_task(
        coro
    )
    entry.async_create_background_task = lambda hass, coro, name, **kwargs: (
        hass.async_create_background_task(coro, name)
    )

    async def settle():
        if pending:
            entities = list(pending)
            pending.clear()
            await platform.async_add_entities(entities)
        await hass.async_block_till_done()
        for entity in list(platform.entities.values()):
            if entity._update_task and not entity._update_task.done():
                await entity._update_task
        await hass.async_block_till_done()

    manager = sensor.TrackerEntityManager(hass, pending.extend, geocoder, entry)
    await manager.async_load()
    unsubscribe = hass.bus.async_listen(
        er.EVENT_ENTITY_REGISTRY_UPDATED, manager.async_registry_changed
    )
    try:
        await manager.async_reconcile()
        await settle()
        entity = manager._entities[source_id]
        assert entity.entity_id == target_id, (
            "Legacy migration changed the user-facing ID"
        )
        assert hass.states.get(target_id).state == "Schule"
        assert (
            registry.async_get(target_id).unique_id
            == f"registry_{source.id}_geocoded_location"
        )

        hass.states.async_remove(source_id)
        await settle()
        assert hass.states.get(target_id).state == "Schule"
        assert hass.states.get(target_id).attributes["source_status"] == "missing"
        deadline = entity.extra_state_attributes["retention_expires_at"]
        await manager.async_flush()
        manager.async_stop()
        unsubscribe()
        await platform.async_reset()
        await hass.async_block_till_done()

        # Reload the persisted Store and RestoreSensor through a real platform.
        manager = sensor.TrackerEntityManager(hass, pending.extend, geocoder, entry)
        await manager.async_load()
        unsubscribe = hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED, manager.async_registry_changed
        )
        await manager.async_reconcile()
        await settle()
        entity = manager._entities[source_id]
        assert entity.entity_id == target_id
        assert hass.states.get(target_id).state == "Schule"
        assert entity.extra_state_attributes["retention_expires_at"] == deadline

        renamed = registry.async_update_entity(
            source_id, new_entity_id="device_tracker.mo_renamed"
        )
        await settle()
        assert manager._entities[renamed.entity_id] is entity
        assert entity.entity_id == target_id
        assert entity.extra_state_attributes["retention_expires_at"] == deadline

        # Use the actual HA time helper; no manual callback and no source event.
        entity._offline_since = (
            datetime.now(UTC) - sensor.RETENTION + timedelta(milliseconds=150)
        )
        entity._observe_source(None)
        await asyncio.sleep(0.3)
        await settle()
        assert hass.states.get(target_id).state == "unavailable"
        assert registry.async_get(target_id) is not None

        hass.states.async_set(
            renamed.entity_id, "Schule", {"latitude": 51, "longitude": 6}
        )
        await settle()
        assert hass.states.get(target_id).state == "Schule"
        assert not hass.states.get(target_id).attributes["location_stale"]
        geocoder.async_reverse.assert_awaited_once()

        registry.async_remove(renamed.entity_id)
        await settle()
        assert not manager._entities
        assert registry.async_get(target_id) is None
        assert not manager._records
        await manager.async_flush()
        print(
            "Real Core retention, expiry timer, Store reload, RestoreSensor, source rename and deletion passed"
        )
    finally:
        unsubscribe()
        manager.async_stop()
        await platform.async_reset()
        await hass.async_stop(force=True)
