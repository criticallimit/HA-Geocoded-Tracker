"""Import against an actual Core installation; run separately from offline doubles."""

import asyncio
import importlib.util
import sys
import tempfile
from pathlib import Path

from homeassistant.core import HomeAssistant, callback, is_callback
from homeassistant.helpers.event import TrackStates, async_track_state_change_event

ROOT = Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "geocoded_tracker/rootfs/component/geocoded_tracker"


async def main():
    with tempfile.TemporaryDirectory() as directory:
        hass = HomeAssistant(directory)
        package_name = "custom_components.geocoded_tracker"
        spec = importlib.util.spec_from_file_location(
            package_name,
            COMPONENT / "__init__.py",
            submodule_search_locations=[str(COMPONENT)],
        )
        component = importlib.util.module_from_spec(spec)
        sys.modules[package_name] = component
        spec.loader.exec_module(component)
        for name in ("sensor", "config_flow", "repairs"):
            importlib.import_module(f"{package_name}.{name}")
        sensor = sys.modules[f"{package_name}.sensor"]
        assert is_callback(component._handle_control_change)
        assert is_callback(sensor.GeocodedTrackerSensor._handle_source_change)
        TrackStates(False, set(), {"device_tracker"})
        received = []

        @callback
        def changed(event):
            received.append(event.data["new_state"].state)

        remove = async_track_state_change_event(hass, ["sensor.api_probe"], changed)
        hass.states.async_set("sensor.api_probe", "working")
        await hass.async_block_till_done()
        remove()
        assert received == ["working"]
        from ha_retention_smoke import check_retention

        await check_retention(hass, sensor)
        print(
            "Companion imports and state callbacks work with installed Home Assistant Core"
        )


asyncio.run(main())
