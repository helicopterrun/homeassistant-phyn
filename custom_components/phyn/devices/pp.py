"""Support for Phyn Plus Water Monitor sensors."""
from __future__ import annotations
from typing import TYPE_CHECKING, Any

from aiophyn.errors import RequestError
from asyncio import Lock, timeout

from homeassistant.helpers.update_coordinator import UpdateFailed
import homeassistant.util.dt as dt_util

from ..const import LOGGER
from ..entities.base import (
    PhynAlertEvent,
    PhynAlertSensor,
    PhynDailyUsageSensor,
    PhynFirmwareUpdateAvailableSensor,
    PhynFirwmwareUpdateEntity,
    PhynPressureSensor,
    PhynTemperatureSensor,
)
from ..entities.pp import (
    PP_EXTRA_SENSORS,
    PhynDescribedSensor,
    PhynAutoShutoffModeSwitch,
    PhynAwayModeSwitch,
    PhynConsumptionSensor,
    PhynCurrentFlowRateSensor,
    PhynFlowState,
    PhynLeakTestLeakDetected,
    PhynLeakTestSensor,
    PhynLeakTestWarning,
    PhynScheduledLeakTestEnabledSwitch,
    PhynValve,
)
from .base import PhynDevice
from .pp_history import async_import_hourly_usage, device_timezone

import math
import time
from datetime import timedelta

if TYPE_CHECKING:
    from ..update_coordinator import PhynDataUpdateCoordinator

NAME_WATER_TEMPERATURE = "Current water temperature"
NAME_WATER_PRESSURE = "Current water pressure"

# Final reset reason Phyn reports when the shutoff valve did not respond during
# a leak test (seen on a PP2: the test is abandoned and retried).
VALVE_FAIL_REASON = "sov_response_fail"
# How many recent leak-test runs the valve-failure counter looks at.
VALVE_FAIL_WINDOW = 20
# Slow-changing endpoints (summary stats, history) refresh every N cycles.
SLOW_UPDATE_CYCLES = 10

class PhynPlusDevice(PhynDevice):
    """Phyn device object."""

    ALERT_EVENT_TYPES: list[str] = [
        "battery",
        "freeze_warn",
        "high_pressure",
        "leak",
        "offline_leak",
        "periodic_leak",
        "pinhole_leak",
        "temperature",
    ]

    def __init__(
        self,
        coordinator: PhynDataUpdateCoordinator,
        home_id: str,
        device_id: str,
        product_code: str,
        home_name: str = "",
    ) -> None:
        """Initialize the device."""
        super().__init__(coordinator, home_id, device_id, product_code, home_name)
        self._device_state: dict[str, Any] = {
            "flow_state": {
                "v": 0.0,
                "ts": 0,
            }
        }
        self._auto_shutoff: dict[str, Any] = {}
        self._away_mode: dict[str, Any] = {}
        self._water_usage: dict[str, Any] = {}
        self._last_known_valve_state: bool = True
        self._latest_health_test: dict[str, Any] | None = None
        self._latest_successful_health_test: dict[str, Any] | None = None
        self._health_tests: list[dict[str, Any]] = []
        # Last REST get_state() payload, kept whole. MQTT overwrites the live
        # pressure/temperature/flow dicts in _device_state with {"v","ts"},
        # which would drop the min/max/median/percentile summary REST returns.
        self._summary_state: dict[str, Any] = {}
        self._usage_yesterday: dict[str, Any] = {}
        self._usage_month: dict[str, Any] = {}
        self._usage_year: dict[str, Any] = {}
        self._slow_task: Any = None
        self._rt_device_state: dict[str, Any] = {}
        self._state_lock: Lock = Lock()

        self.entities = [
            PhynAlertEvent(self),
            PhynAlertSensor(self, "alert_battery", "Battery Alert", "alert_battery"),
            PhynAlertSensor(self, "alert_freeze_warn", "Freeze Warning Alert", "alert_freeze_warn"),
            PhynAlertSensor(self, "alert_high_pressure", "High Pressure Alert", "alert_high_pressure"),
            PhynAlertSensor(self, "alert_leak", "Leak Alert", "alert_leak"),
            PhynAlertSensor(self, "alert_offline_leak", "Offline Leak Shutoff Alert", "alert_offline_leak"),
            PhynAlertSensor(self, "alert_periodic_leak", "Recurring Flow Alert", "alert_periodic_leak"),
            PhynAlertSensor(self, "alert_pinhole_leak", "Pinhole Leak Alert", "alert_pinhole_leak"),
            PhynAlertSensor(self, "alert_temperature", "Temperature Alert", "alert_temperature"),
            PhynAutoShutoffModeSwitch(self),
            PhynAwayModeSwitch(self),
            PhynFlowState(self),
            PhynDailyUsageSensor(self),
            PhynCurrentFlowRateSensor(self),
            PhynConsumptionSensor(self),
            PhynFirmwareUpdateAvailableSensor(self),
            PhynFirwmwareUpdateEntity(self),
            PhynLeakTestLeakDetected(self),
            PhynLeakTestSensor(self),
            PhynLeakTestWarning(self),
            PhynScheduledLeakTestEnabledSwitch(self),
            PhynTemperatureSensor(self, "temperature", NAME_WATER_TEMPERATURE),
            PhynPressureSensor(self, "pressure", NAME_WATER_PRESSURE),
            PhynValve(self),
            *(PhynDescribedSensor(self, desc) for desc in PP_EXTRA_SENSORS),
        ]

    async def async_update_data(self):
        """Update data via library."""
        try:
            async with timeout(20):
                fetched_state = await self._update_device_state()
                await self._update_alerts()
                await self._update_alert_events()
                await self._update_autoshutoff()
                await self._update_device_preferences()
                await self._update_consumption_data()

                #Update every 10 minutes
                if self._update_count % SLOW_UPDATE_CYCLES == 0:
                    await self._update_device_health_tests()
                    self._schedule_slow_refresh(refresh_summary=not fetched_state)

                #Update every hour
                if (self._update_count % 60 == 0):
                    await self._update_firmware_information()
                
                self._update_count += 1
        except (RequestError) as error:
            raise UpdateFailed(error) from error

    @property
    def consumption(self) -> float | None:
        """Return the lifetime meter reading in gallons."""
        value = self._device_state.get("consumption")
        # REST get_state() stores {"v": ..., "ts": ...}; on_device_update stores
        # a floored scalar. Accept both so a realtime message that lacks
        # "consumption" cannot drop the sensor to unknown.
        if isinstance(value, dict):
            value = value.get("v")
        if value is None:
            return None
        return math.floor(value * 100) / 100

    @property
    def consumption_today(self) -> float | None:
        """Return the current consumption for today in gallons."""
        return self._water_usage.get("water_consumption")

    @property
    def current_flow_rate(self) -> float | None:
        """Return current flow rate in gpm."""
        flow = self._device_state.get("flow", {})
        if "v" not in flow:
            return None
        return round(flow["v"], 3)

    @property
    def current_psi(self) -> float:
        """Return the current pressure in psi."""
        pressure = self._device_state.get("pressure", {})
        if "v" in pressure:
            return round(pressure["v"], 2)
        return round(pressure.get("mean", 0), 2)

    @property
    def leak_test_running(self) -> bool:
        """Check if a leak test is running"""
        sov_status = self._device_state.get("sov_status", {})
        return sov_status.get("v") == "LeakExp"

    @property
    def temperature(self) -> float:
        """Return the current temperature in degrees F."""
        temp = self._device_state.get("temperature", {})
        if "v" in temp:
            return round(temp["v"], 2)
        return round(temp.get("mean", 0), 2)

    # --- Data exposed to the extra sensors (entities/pp.py PP_EXTRA_SENSORS) ---

    @property
    def realtime_state(self) -> dict[str, Any]:
        """Latest raw MQTT packet (rssi, ip, flow_state, packet_ts, ...)."""
        return self._rt_device_state

    @property
    def summary_state(self) -> dict[str, Any]:
        """Latest raw REST get_state() payload, with min/max/percentile stats."""
        return self._summary_state

    @property
    def usage_today(self) -> dict[str, Any]:
        return self._water_usage

    @property
    def usage_yesterday(self) -> dict[str, Any]:
        return self._usage_yesterday

    @property
    def usage_month(self) -> dict[str, Any]:
        return self._usage_month

    @property
    def usage_year(self) -> dict[str, Any]:
        return self._usage_year

    @property
    def latest_health_test(self) -> dict[str, Any] | None:
        """Newest leak-test run, successful or not."""
        return self._latest_health_test

    @property
    def latest_successful_health_test(self) -> dict[str, Any] | None:
        return self._latest_successful_health_test

    @staticmethod
    def health_test_end_reason(test: dict[str, Any]) -> str | None:
        """Return the final reset reason of a leak-test run."""
        resets = test.get("resets") or []
        if not resets:
            return None
        return max(resets, key=lambda r: r.get("reset_time", 0)).get("reset_reasons")

    @property
    def recent_valve_failures(self) -> int | None:
        """Count recent leak-test runs abandoned because the valve didn't respond."""
        if not self._health_tests:
            return None
        window = self._health_tests[:VALVE_FAIL_WINDOW]
        return sum(1 for t in window if self.health_test_end_reason(t) == VALVE_FAIL_REASON)

    @property
    def recent_valve_failure_details(self) -> dict[str, Any]:
        window = self._health_tests[:VALVE_FAIL_WINDOW]
        failures = [t for t in window if self.health_test_end_reason(t) == VALVE_FAIL_REASON]
        last = failures[0] if failures else None
        return {
            "runs_checked": len(window),
            "last_failure": (
                dt_util.utc_from_timestamp(last["end_time"] / 1000).isoformat() if last else None
            ),
        }

    @property
    def scheduled_leak_test_enabled(self) -> bool | None:
        """Return if the scheduled leak test is enabled"""
        if "scheduler_enable" not in self._device_preferences:
            return None
        scheduler = self._device_preferences.get("scheduler_enable", {})
        return scheduler.get("value") == "true"


    @property
    def alert_battery(self) -> bool:
        return self.has_active_alert("battery")

    @property
    def alert_freeze_warn(self) -> bool:
        return self.has_active_alert("freeze_warn")

    @property
    def alert_high_pressure(self) -> bool:
        return self.has_active_alert("high_pressure")

    @property
    def alert_leak(self) -> bool:
        return self.has_active_alert("leak")

    @property
    def alert_offline_leak(self) -> bool:
        return self.has_active_alert("offline_leak")

    @property
    def alert_periodic_leak(self) -> bool:
        return self.has_active_alert("periodic_leak")

    @property
    def alert_pinhole_leak(self) -> bool:
        return self.has_active_alert("pinhole_leak")

    @property
    def alert_temperature(self) -> bool:
        return self.has_active_alert("temperature")

    @property
    def valve_open(self) -> bool:
        """Return the valve state for the device."""
        if self.valve_changing:
            return self._last_known_valve_state
        sov_status = self._device_state.get("sov_status", {})
        return sov_status.get("v") == "Open"

    @property
    def valve_changing(self) -> bool:
        """Return the valve changing status"""
        sov_status = self._device_state.get("sov_status", {})
        return sov_status.get("v") == "Partial"

    async def async_setup(self) -> str:  # type: ignore[override]
        """Setup a new device coordinator"""
        LOGGER.debug("Setting up coordinator")

        await self._coordinator.api_client.mqtt.add_event_handler("update", self.on_device_update)
        await self._coordinator.api_client.mqtt.subscribe(f"prd/app_subscriptions/{self._phyn_device_id}")
        return self._device_state["sov_status"]["v"]
    
    @property
    def autoshutoff_enabled(self) -> bool | None:
        """Return True if auto shutoff enabled"""
        if "auto_shutoff_enable" not in self._auto_shutoff:
            return None
        return self._auto_shutoff["auto_shutoff_enable"] == True
    
    async def set_autoshutoff_enabled(self, state: bool) -> None:
        LOGGER.debug("Setting auto shutoff state: %s" % state)
        await self._coordinator.api_client.device.set_autoshutoff_enabled(self._phyn_device_id, state)
        self._auto_shutoff["auto_shutoff_enable"] = state

    @property
    def away_mode(self) -> bool | None:
        """Return True if device is in away mode."""
        if "leak_sensitivity_away_mode" not in self._device_preferences:
            return None
        return self._device_preferences["leak_sensitivity_away_mode"]["value"] == "true"

    async def set_device_preference(self, name: str, val: bool) -> None:
        """Set Device Preference"""
        if name not in ["leak_sensitivity_away_mode", "scheduler_enable"]:
            LOGGER.debug("Tried setting preference for %s but not avialable", name)
            return None
        if val not in ["true", "false"]:
            return None
        params = [{
            "device_id": self._phyn_device_id,
            "name": name,
            "value": val
        }]
        LOGGER.debug("Setting preference '%s' to '%s'", name, val)
        await self._coordinator.api_client.device.set_device_preferences(self._phyn_device_id, params)
        if name not in self._device_preferences:
            self._device_preferences[name] = {}
        self._device_preferences[name]["value"] = val
    
    async def set_away_mode(self, state: bool) -> None:
        """Manually set away mode value"""
        key = "leak_sensitivity_away_mode"
        val = "true" if state else "false"
        params = [{
            "device_id": self._phyn_device_id,
            "name": key,
            "value": val
        }]
        await self._coordinator.api_client.device.set_device_preferences(self._phyn_device_id, params)
        self._device_preferences[key]["value"] = val

    async def set_scheduler_enabled(self, state: bool) -> None:
        """Manually set the scheduler enabled mode"""
        key = "scheduler_enable"
        val = "true" if state else "false"
        params = [{
            "device_id": self._phyn_device_id,
            "name": key,
            "value": val
        }]
        await self._coordinator.api_client.device.set_device_preferences(self._phyn_device_id, params)
        self._device_preferences[key]["value"] = val
    
    async def _update_autoshutoff(self, *_) -> None:
        """Update auto shutoff status"""
        data = await self._coordinator.api_client.device.get_autoshuftoff_status(self._phyn_device_id)
        LOGGER.debug("Autoshutoff info: %s" % data)
        self._auto_shutoff.update(data)
    
    async def _update_away_mode(self, *_) -> None:
        """Update the away mode data from the API"""
        self._away_mode = await self._coordinator.api_client.device.get_away_mode(
            self._phyn_device_id
        )

    async def _update_device_preferences(self, *_) -> None:
        """Update the device preferences from the API"""
        data = await self._coordinator.api_client.device.get_device_preferences(self._phyn_device_id)
        for item in data:
            self._device_preferences.update({item['name']: item})
        #LOGGER.debug("Device Preferences: %s", self._device_preferences)

    async def _update_consumption_data(self, *_) -> None:
        """Update water consumption data from the API."""
        today = dt_util.now(device_timezone(self)).date()
        duration = today.strftime("%Y/%m/%d")
        self._water_usage = await self._coordinator.api_client.device.get_consumption(
            self._phyn_device_id, duration, details=True, event_count=True, comparison=True
        )
        LOGGER.debug("Updated Phyn consumption data: %s", self._water_usage)
    
    async def _update_device_health_tests(self, *_) -> None:
        """Update the latest health test"""
        try: 
            data = await self._coordinator.api_client.device.get_health_tests(self._phyn_device_id)
        except Exception as error:
            LOGGER.error("Error getting health tests: %s" % error)
            self._latest_health_test = None
            return
        LOGGER.debug("Health data: %s" % data)
        tests = sorted(
            (t for t in data.get("data", []) if t.get("end_time") is not None),
            key=lambda t: t["end_time"],
            reverse=True,
        )
        self._health_tests = tests
        self._latest_health_test = tests[0] if tests else None
        # A failed attempt reports is_leak=False, which is not a "no leak"
        # result, so leak/warning sensors use the newest test that completed.
        self._latest_successful_health_test = next(
            (t for t in tests if t.get("is_success")), None
        )

    def _update_last_known_valve_state(self) -> None:
        """Update last known valve state from device state. Must be called within _state_lock."""
        sov_status = self._device_state.get("sov_status", {})
        if sov_status.get("v") != "Partial":
            self._last_known_valve_state = sov_status.get("v") == "Open"

    async def _update_device_state(self, *_) -> bool:
        """Update the device state from the API.

        Returns True when a full REST state fetch happened this cycle.
        """
        async with self._state_lock:
            if 'last_updated' not in self._device_state or self._device_state['last_updated'] <= (math.floor(time.time()) - 60):
                state_data = await self._coordinator.api_client.device.get_state(
                    self._phyn_device_id
                )
                self._summary_state = dict(state_data)
                self._device_state.update(state_data)
                self._device_state['last_updated'] = math.floor(time.time())
                self._update_last_known_valve_state()
                return True
            elif self._device_state.get("online_status", {}).get("v", "online") != "online":
                # MQTT is delivering, so the full REST fetch above is skipped --
                # but online_status (which drives entity availability) comes
                # only from REST.  If the last REST read caught the device
                # between cloud sessions, "offline" would otherwise stick for
                # as long as MQTT keeps flowing, and every entity would stay
                # unavailable.  Re-read online_status alone: the REST telemetry
                # can be hours old and must not overwrite live MQTT values.
                try:
                    state_data = await self._coordinator.api_client.device.get_state(
                        self._phyn_device_id
                    )
                except RequestError as err:
                    LOGGER.debug("Could not re-check online status: %s", err)
                    return
                self._summary_state = dict(state_data)
                if "online_status" in state_data:
                    self._device_state["online_status"] = state_data["online_status"]
                return True
        return False

    def _schedule_slow_refresh(self, refresh_summary: bool) -> None:
        """Run the slow, non-critical fetches outside the coordinator timeout.

        Summary stats, period usage and the statistics import add several API
        calls; running them inline could push a cycle past the coordinator's
        20 s limit and lose that cycle's live data.
        """
        if self._slow_task is not None and not self._slow_task.done():
            return
        self._slow_task = self._coordinator.hass.async_create_background_task(
            self._slow_refresh(refresh_summary),
            name=f"phyn {self._phyn_device_id} slow refresh",
        )

    async def _slow_refresh(self, refresh_summary: bool) -> None:
        try:
            async with timeout(60):
                if refresh_summary:
                    await self._update_summary_state()
                await self._update_usage_history()
        except Exception as err:  # pylint: disable=broad-except
            LOGGER.debug("Slow refresh for %s failed: %s", self._phyn_device_id, err)
            return
        for entity in self.entities:
            if getattr(entity, "hass", None) is not None:
                entity.async_write_ha_state()

    async def _update_summary_state(self) -> None:
        """Refresh the REST summary stats without touching live MQTT values."""
        try:
            state_data = await self._coordinator.api_client.device.get_state(
                self._phyn_device_id
            )
        except RequestError as err:
            LOGGER.debug("Could not refresh summary state: %s", err)
            return
        self._summary_state = dict(state_data)
        if "online_status" in state_data:
            self._device_state["online_status"] = state_data["online_status"]

    async def _update_usage_history(self) -> None:
        """Fetch yesterday / month / year usage and import hourly statistics."""
        now = dt_util.now(device_timezone(self))
        api = self._coordinator.api_client.device
        periods = {
            "_usage_yesterday": (now - timedelta(days=1)).strftime("%Y/%m/%d"),
            "_usage_month": now.strftime("%Y/%m"),
            "_usage_year": now.strftime("%Y"),
        }
        for attr, duration in periods.items():
            try:
                data = await api.get_consumption(
                    self._phyn_device_id, duration, details=True, event_count=True
                )
            except RequestError as err:
                LOGGER.debug("Could not fetch usage for %s: %s", duration, err)
                continue
            if isinstance(data, dict):
                setattr(self, attr, data)
        try:
            await async_import_hourly_usage(self, now)
        except Exception as err:  # pylint: disable=broad-except
            LOGGER.warning(
                "Failed to import hourly usage statistics for %s: %s",
                self._phyn_device_id, err,
            )

    async def on_device_update(self, device_id, data):
        if device_id == self._phyn_device_id:
            async with self._state_lock:
                self._rt_device_state = data

                update_data = {}
                if "consumption" in data:
                    # Round consumption down to 2 decimal points.
                    update_data.update({"consumption": math.floor(data["consumption"]["v"] * 100) / 100})
                if "flow" in data:
                    update_data.update({"flow": data["flow"]})
                if "flow_state" in data:
                    update_data.update({"flow_state": data["flow_state"]})
                if "sov_state" in data:
                    update_data.update({"sov_status":{"v": data["sov_state"]}})
                if "sensor_data" in data:
                    if "pressure" in data["sensor_data"]:
                        update_data.update({"pressure": data["sensor_data"]["pressure"]})
                    if "temperature" in data["sensor_data"]:
                        update_data.update({"temperature": data["sensor_data"]["temperature"]})
                self._device_state.update(update_data)
                self._device_state['last_updated'] = math.floor(time.time())
                self._update_last_known_valve_state()
                LOGGER.debug("Updating device %s Device State: %s", self._phyn_device_id, self._device_state)

            for entity in self.entities:
                # Skip entities that aren't fully initialized yet
                if getattr(entity, "hass", None) is None:
                    continue
                entity.async_write_ha_state()
