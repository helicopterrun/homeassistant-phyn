"""Tests for the extra Phyn Plus data: summary stats, usage, leak tests, diagnostics.

Fixtures in tests/fixtures/pp2 are anonymized payloads captured from a real
PP2 (firmware 40905004) with tools/phyn_probe.py.
"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

pytest.importorskip("homeassistant", reason="homeassistant package required")
pytest.importorskip("aiophyn", reason="aiophyn package required")

from custom_components.phyn.devices.pp import PhynPlusDevice
from custom_components.phyn.devices.pp_history import (
    build_statistics,
    hourly_points,
    statistic_id_for,
)
from custom_components.phyn.entities.pp import (
    PP_EXTRA_SENSORS,
    PhynCurrentFlowRateSensor,
    PhynDescribedSensor,
    PhynFlowState,
    PhynLeakTestLeakDetected,
)

FIX = Path(__file__).parent / "fixtures" / "pp2"
DEVICE_ID = "AABBCC000001"


def load(name: str):
    return json.loads((FIX / name).read_text())


def make_device() -> PhynPlusDevice:
    coordinator = MagicMock()
    coordinator._alert_active_summary = {}
    coordinator._alert_latest_by_home = {}
    api = MagicMock()
    api.device.get_state = AsyncMock(return_value=load("state.json"))
    api.device.get_consumption = AsyncMock(
        # Today's call is the only one that asks for a comparison.
        side_effect=lambda dev, duration, **kw: load(
            "consumption_today.json" if kw.get("comparison")
            else {10: "consumption_yesterday.json", 7: "consumption_month.json",
                  4: "consumption_year.json"}[len(duration)]
        )
    )
    api.device.get_health_tests = AsyncMock(return_value=load("health_tests.json"))
    api.device.get_autoshuftoff_status = AsyncMock(return_value={"auto_shutoff_enable": False})
    api.device.get_device_preferences = AsyncMock(return_value=[])
    api.device.get_latest_firmware_info = AsyncMock(return_value=[{}])
    coordinator.api_client = api
    device = PhynPlusDevice(coordinator, "home1", DEVICE_ID, "PP2")
    device._update_alert_events = AsyncMock()
    # Collect background tasks so tests can run them deterministically.
    device.pending = []
    coordinator.hass.async_create_background_task = (
        lambda coro, name=None, **kw: device.pending.append(coro) or MagicMock(done=lambda: False)
    )
    return device


def update(device: PhynPlusDevice) -> None:
    """One coordinator cycle, including any background slow refresh."""
    asyncio.run(device.async_update_data())
    while device.pending:
        asyncio.run(device.pending.pop(0))
    device._slow_task = None


def sensor(device: PhynPlusDevice, key: str) -> PhynDescribedSensor:
    return next(e for e in device.entities if isinstance(e, PhynDescribedSensor) and e._desc.key == key)


@pytest.fixture
def device() -> PhynPlusDevice:
    d = make_device()
    update(d)
    asyncio.run(d.on_device_update(DEVICE_ID, load("mqtt_packet.json")))
    return d


class TestUpdateCycle:
    def test_first_cycle_requests_details_and_history(self, device):
        calls = device.coordinator.api_client.device.get_consumption.await_args_list
        durations = [c.args[1] for c in calls]
        assert len(durations) == 4  # today + yesterday/month/year
        assert all(c.kwargs.get("details") for c in calls)
        # REST state fetched once; the summary refresh is skipped that cycle.
        assert device.coordinator.api_client.device.get_state.await_count == 1

    def test_summary_refresh_runs_when_mqtt_is_live(self, device):
        api = device.coordinator.api_client.device
        device._update_count = 10  # next slow cycle; MQTT just refreshed state
        update(device)
        assert api.get_state.await_count == 2


    def test_slow_refresh_not_stacked(self, device):
        device._update_count = 10
        asyncio.run(device.async_update_data())
        device._update_count = 20
        asyncio.run(device.async_update_data())
        assert len(device.pending) == 1  # second cycle saw the first still running
        for c in device.pending:
            c.close()

    def test_slow_refresh_failure_is_contained(self, device):
        today = load("consumption_today.json")

        async def flaky(dev, duration, **kw):
            if kw.get("comparison"):
                return today
            raise RuntimeError("boom")  # only the background history calls fail

        device.coordinator.api_client.device.get_consumption = flaky
        device._update_count = 10
        update(device)  # must not raise
        assert sensor(device, "usage_month").native_value == 1965.0  # last good value kept


class TestSummaryStats:
    def test_values_from_rest_state(self, device):
        assert sensor(device, "pressure_median").native_value == 69.52
        assert sensor(device, "pressure_p95").native_value == 71.4
        assert sensor(device, "pressure_alert_threshold").native_value == 73.9
        assert sensor(device, "temperature_max").native_value == 79.81
        assert sensor(device, "flow_peak").native_value == 1.6
        assert sensor(device, "pressure_min").extra_state_attributes["summary_time"].startswith("2026-")

    def test_mqtt_does_not_erase_summary(self, device):
        # The live pressure is now the MQTT value, but stats survive.
        assert device._device_state["pressure"] == load("mqtt_packet.json")["sensor_data"]["pressure"]
        assert sensor(device, "pressure_max").native_value == 72.78

    def test_empty_summary_is_unknown(self):
        d = make_device()
        assert sensor(d, "pressure_max").native_value is None


class TestFlow:
    def test_small_flow_kept(self, device):
        # Captured packet: 0.083812 gpm, which one-decimal rounding showed as 0.1
        assert PhynCurrentFlowRateSensor(device).native_value == 0.08

    def test_negative_idle_flow_clamped(self, device):
        asyncio.run(device.on_device_update(DEVICE_ID, {"flow": {"v": -0.007, "ts": 1}}))
        assert PhynCurrentFlowRateSensor(device).native_value == 0.0

    def test_flow_state_enum(self, device):
        s = PhynFlowState(device)
        assert s.options == ["off", "low", "medium", "high"]
        assert s.native_value == "low"
        asyncio.run(device.on_device_update(DEVICE_ID, {"flow_state": {"v": "turbo"}}))
        assert s.native_value is None


class TestUsage:
    def test_period_totals(self, device):
        assert sensor(device, "usage_yesterday").native_value == 39.5
        assert sensor(device, "usage_month").native_value == 1965.0
        assert sensor(device, "usage_year").native_value == 22660.0
        assert sensor(device, "usage_events_today").native_value == 20

    def test_breakdowns_are_ordered(self, device):
        month = sensor(device, "usage_month").extra_state_attributes["daily_gallons"]
        assert list(month)[:3] == ["1", "2", "3"] and list(month)[-1] == "30"
        today = sensor(device, "usage_events_today").extra_state_attributes
        assert today["hourly_gallons"]["7"] == 12.5
        assert today["average_consumption"] == 40.0

    def test_no_state_class_on_period_totals(self, device):
        # Keeps them out of the Energy dashboard picker next to the meter.
        assert sensor(device, "usage_month").state_class is None


class TestLeakTests:
    def test_last_test_is_newest_attempt(self, device):
        s = sensor(device, "last_leak_test")
        assert s.native_value == datetime(2024, 8, 17, 10, 30, 23, 117000, tzinfo=timezone.utc)
        assert s.extra_state_attributes["end_reason"] == "experiment_complete"
        assert s.extra_state_attributes["duration_type"] == "short"

    def test_valve_failures_counted_per_run(self, device):
        s = sensor(device, "leak_test_valve_failures")
        assert s.native_value == 11
        assert s.extra_state_attributes["runs_checked"] == 12

    def test_leak_result_ignores_failed_attempts(self):
        d = make_device()
        tests = load("health_tests.json")
        ok = next(t for t in tests["data"] if t["is_success"])
        failed = {**ok, "id": "x", "is_success": False, "is_leak": False, "is_warn": False,
                  "leak_severity": "na", "end_time": ok["end_time"] + 1000,
                  "resets": [{"reset_reasons": "sov_response_fail", "reset_time": 1}]}
        ok_leak = {**ok, "is_leak": True, "leak_severity": "minor"}
        d.coordinator.api_client.device.get_health_tests = AsyncMock(
            return_value={"data": [failed, ok_leak]})
        asyncio.run(d._update_device_health_tests())
        assert d.latest_health_test["id"] == "x"
        assert PhynLeakTestLeakDetected(d).is_on is True
        assert sensor(d, "last_leak_test_result").native_value == "minor"

    def test_no_tests(self):
        d = make_device()
        assert sensor(d, "leak_test_valve_failures").native_value is None
        assert sensor(d, "last_leak_test").native_value is None


class TestDiagnostics:
    def test_realtime_fields(self, device):
        assert sensor(device, "wifi_signal").native_value == -73
        assert sensor(device, "ip_address").native_value == "192.0.2.10"
        assert sensor(device, "active_flow_threshold").native_value == 0.01
        assert sensor(device, "ip_address").entity_registry_enabled_default is False

    def test_rssi_falls_back_to_rest(self):
        d = make_device()
        d._summary_state = {"signal_strength": -60}
        assert sensor(d, "wifi_signal").native_value == -60

    def test_unique_ids_distinct(self, device):
        ids = [e.unique_id for e in device.entities]
        assert len(ids) == len(set(ids))
        assert len(PP_EXTRA_SENSORS) == 19


LA = ZoneInfo("America/Los_Angeles")


class TestHourlyStatistics:
    def test_points_convert_local_hours_and_settle(self):
        now = datetime(2026, 11, 30, 18, 30, tzinfo=timezone.utc)  # 10:30 PST
        pts = hourly_points([(date(2026, 11, 30), {"7": 12.5, "9": 4.0})], LA, now)
        # Settled hours: those ending <= 08:30 local -> 00:00..07:00 (8 hours)
        assert len(pts) == 8
        assert pts[0][0] == datetime(2026, 11, 30, 8, tzinfo=timezone.utc)
        assert dict(pts)[datetime(2026, 11, 30, 15, tzinfo=timezone.utc)] == 12.5
        assert sum(v for _, v in pts) == 12.5  # hour 9 not settled yet

    def test_sum_continues_and_skips_imported(self):
        t0 = datetime(2026, 11, 30, 8, tzinfo=timezone.utc)
        pts = [(t0 + timedelta(hours=i), float(i)) for i in range(4)]
        stats = build_statistics(pts, last_start=t0 + timedelta(hours=1), last_sum=100.0)
        assert [s["start"] for s in stats] == [t0 + timedelta(hours=2), t0 + timedelta(hours=3)]
        assert [s["sum"] for s in stats] == [102.0, 105.0]

    def test_dst_spring_forward_has_no_duplicates(self):
        now = datetime(2026, 3, 10, tzinfo=timezone.utc)
        pts = hourly_points([(date(2026, 3, 8), {})], LA, now)
        starts = [p[0] for p in pts]
        assert len(starts) == len(set(starts)) == 23

    def test_statistic_id(self):
        assert statistic_id_for(DEVICE_ID) == "phyn:aabbcc000001_water_usage"
