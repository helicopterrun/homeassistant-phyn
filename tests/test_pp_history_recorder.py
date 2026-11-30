"""Recorder round-trip for the Phyn Plus hourly usage import."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

pytest.importorskip("homeassistant", reason="homeassistant package required")
pytest.importorskip("aiophyn", reason="aiophyn package required")

from tests.test_pp_extra_data import DEVICE_ID, load, make_device
from custom_components.phyn.devices.pp_history import statistic_id_for


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock, enable_custom_integrations):
    """Override conftest so the recorder is set up before hass."""
    yield


async def test_import_writes_recorder_statistics(recorder_mock, hass):
    """End-to-end: rows land in the recorder and a second run doesn't duplicate."""
    from homeassistant.components.recorder.statistics import get_last_statistics
    from homeassistant.components.recorder import get_instance
    from pytest_homeassistant_custom_component.components.recorder.common import (
        async_wait_recording_done,
    )
    from custom_components.phyn.devices.pp_history import async_import_hourly_usage

    d = make_device()
    d.coordinator.hass = hass
    d._summary_state = {"timezone": "America/Los_Angeles"}
    d._usage_yesterday = load("consumption_yesterday.json")
    d._water_usage = load("consumption_today.json")
    now = datetime(2026, 11, 30, 20, 0, tzinfo=timezone.utc)  # 12:00 PST

    await async_import_hourly_usage(d, now)
    await async_wait_recording_done(hass)
    sid = statistic_id_for(DEVICE_ID)
    last = await get_instance(hass).async_add_executor_job(
        get_last_statistics, hass, 1, sid, True, {"sum"})
    first_sum = last[sid][0]["sum"]
    # yesterday (39.5) + today's settled hours 0-9 (23.0)
    assert first_sum == pytest.approx(39.5 + 23.0)

    await async_import_hourly_usage(d, now)
    await async_wait_recording_done(hass)
    last = await get_instance(hass).async_add_executor_job(
        get_last_statistics, hass, 1, sid, True, {"sum"})
    assert last[sid][0]["sum"] == pytest.approx(first_sum)


async def test_entities_register_and_report_states(hass):
    """Every PP entity is accepted by HA's entity platform with fixture data."""
    import asyncio as _asyncio
    from homeassistant.components.sensor import SensorEntity
    from pytest_homeassistant_custom_component.common import MockEntityPlatform

    from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

    hass.config.units = US_CUSTOMARY_SYSTEM
    d = make_device()
    d.coordinator.hass = hass
    await d.async_update_data()
    await hass.async_block_till_done(wait_background_tasks=True)
    await d.on_device_update(DEVICE_ID, load("mqtt_packet.json"))
    sensors = [e for e in d.entities if isinstance(e, SensorEntity)]
    platform = MockEntityPlatform(hass, domain="sensor", platform_name="phyn")
    await platform.async_add_entities(sensors)
    await hass.async_block_till_done()

    states = {s.attributes.get("friendly_name"): s.state for s in hass.states.async_all("sensor")}
    assert states["Water Flowing"] == "low"
    assert states["Pressure median"] == "69.52"
    assert states["Leak test valve failures"] == "11"
    assert states["Water usage this month"] == "1965.0"
    assert states["Last leak test"].startswith("2024-08-17T10:30:23")
    assert states["Pressure maximum"] == "72.78"
    assert states["Current water flow rate"] == "0.08"
    assert states["Wi-Fi signal"] == "-73"
    # Disabled-by-default entities are not added as states.
    assert "IP address" not in states
