"""PP-specific entity classes for Phyn Plus devices."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.components.valve import (
    ValveDeviceClass,
    ValveEntity,
    ValveEntityFeature,
)
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from homeassistant.const import (
    EntityCategory,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)
import homeassistant.util.dt as dt_util

from .base import PhynEntity, PhynSwitchEntity, WATER_ICON

if TYPE_CHECKING:
    from ..devices.pp import PhynPlusDevice

NAME_FLOW_RATE = "Current water flow rate"


class PhynAutoShutoffModeSwitch(PhynSwitchEntity):
    """Switch class for the Phyn Away Mode."""

    _device: PhynPlusDevice

    def __init__(self, device: PhynPlusDevice) -> None:
        """Initialize the Phyn Away Mode switch."""
        super().__init__("autoshutoff_enabled", "Autoshutoff Enabled", device)
        self._preference_name: str | None = "autoshutoff_enabled"

    @property
    def _state(self) -> bool | None:
        return self._device.autoshutoff_enabled

    @property
    def icon(self) -> str:
        """Return the icon to use for the away mode."""
        if self.is_on:
            return "mdi:bag-suitcase"
        return "mdi:home-circle"

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on the preference."""
        await self._device.set_autoshutoff_enabled(True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off the preference."""
        await self._device.set_autoshutoff_enabled(False)
        self.async_write_ha_state()


class PhynAwayModeSwitch(PhynSwitchEntity):
    """Switch class for the Phyn Away Mode."""

    _device: PhynPlusDevice

    def __init__(self, device: PhynPlusDevice) -> None:
        """Initialize the Phyn Away Mode switch."""
        super().__init__("away_mode", "Away Mode", device)
        self._preference_name: str | None = "leak_sensitivity_away_mode"

    @property
    def _state(self) -> bool | None:
        return self._device.away_mode

    @property
    def icon(self) -> str:
        """Return the icon to use for the away mode."""
        if self.is_on:
            return "mdi:bag-suitcase"
        return "mdi:home-circle"


FLOW_STATES = ["off", "low", "medium", "high"]


class PhynFlowState(PhynEntity, SensorEntity):
    """Flow level reported by the device: off / low / medium / high."""
    _attr_icon = WATER_ICON
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = FLOW_STATES

    _device: PhynPlusDevice

    def __init__(self, device: PhynPlusDevice) -> None:
        """Initialize the daily water usage sensor."""
        super().__init__("water_flow_state", "Water Flowing", device)
        self._state: str | None = None

    @property
    def native_value(self) -> str | None:
        value = self._device._rt_device_state.get("flow_state", {}).get("v")
        # An ENUM sensor rejects values outside its options; report unknown
        # rather than failing if Phyn adds a new level.
        return value if value in FLOW_STATES else None


class PhynLeakTestSensor(PhynEntity, BinarySensorEntity):
    """Leak Test Sensor"""
    _attr_device_class = BinarySensorDeviceClass.RUNNING

    _device: PhynPlusDevice

    def __init__(self, device: PhynPlusDevice) -> None:
        """Initialize the leak test sensor."""
        super().__init__("leak_test_running", "Leak Test Running", device)

    @property
    def is_on(self) -> bool:
        return self._device.leak_test_running


class PhynLeakTestWarning(PhynEntity, BinarySensorEntity):
    """Leak Test Sensor"""
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    _device: PhynPlusDevice

    def __init__(self, device: PhynPlusDevice) -> None:
        """Initialize the leak test warning sensor."""
        super().__init__("leak_test_warning", "Leak Test Warning", device)

    @property
    def is_on(self) -> bool | None:
        test = self._device.latest_successful_health_test
        if test is None:
            return None
        return bool(test.get('is_warn', False))


class PhynLeakTestLeakDetected(PhynEntity, BinarySensorEntity):
    """Leak Test Sensor"""
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    _device: PhynPlusDevice

    def __init__(self, device: PhynPlusDevice) -> None:
        """Initialize the leak test leak sensor."""
        super().__init__("leak_test_leak", "Leak Detected", device)

    @property
    def is_on(self) -> bool | None:
        test = self._device.latest_successful_health_test
        if test is None:
            return None
        return bool(test.get('is_leak', False))


class PhynScheduledLeakTestEnabledSwitch(PhynSwitchEntity):
    """Switch class for the Phyn Away Mode."""

    _device: PhynPlusDevice

    def __init__(self, device: PhynPlusDevice) -> None:
        """Initialize the Phyn Away Mode switch."""
        super().__init__("scheduled_leak_test_enabled", "Scheduled Leak Test Enabled", device)
        self._preference_name: str | None = "scheduler_enable"

    @property
    def _state(self) -> bool | None:
        return self._device.scheduled_leak_test_enabled

    @property
    def icon(self) -> str:
        """Return the icon to use for the away mode."""
        if self.is_on:
            return "mdi:bag-suitcase"
        return "mdi:home-circle"


class PhynConsumptionSensor(PhynEntity, SensorEntity):
    """Monitors the amount of water usage."""

    _attr_icon = WATER_ICON
    _attr_native_unit_of_measurement = UnitOfVolume.GALLONS
    _attr_state_class: SensorStateClass = SensorStateClass.TOTAL_INCREASING
    _attr_device_class = SensorDeviceClass.WATER

    _device: PhynPlusDevice

    def __init__(self, device: PhynPlusDevice) -> None:
        """Initialize the daily water usage sensor."""
        super().__init__("consumption", "Total Water Usage", device)
        self._state: float | None = None

    @property
    def native_value(self) -> float | None:
        """Return the current daily usage."""
        if self._device.consumption is None:
            return None
        return self._device.consumption


class PhynCurrentFlowRateSensor(PhynEntity, SensorEntity):
    """Monitors the current water flow rate."""

    _attr_state_class: SensorStateClass = SensorStateClass.MEASUREMENT
    _attr_device_class = SensorDeviceClass.VOLUME_FLOW_RATE
    _attr_native_unit_of_measurement = UnitOfVolumeFlowRate.GALLONS_PER_MINUTE

    _device: PhynPlusDevice

    def __init__(self, device: PhynPlusDevice) -> None:
        """Initialize the flow rate sensor."""
        super().__init__("current_flow_rate", NAME_FLOW_RATE, device)
        self._attr_suggested_display_precision = 2
        self._state: float | None = None

    @property
    def native_value(self) -> float | None:
        """Return the current flow rate."""
        if self._device.current_flow_rate is None:
            return None
        # The sensor reads slightly negative at idle (e.g. -0.007 gpm); clamp.
        # Two decimals keep small flows (a running toilet is ~0.05-0.2 gpm)
        # that rounding to one decimal used to hide.
        rate = round(self._device.current_flow_rate, 2)
        return 0.0 if rate <= 0 else rate


class PhynValve(PhynEntity, ValveEntity):
    """ValveEntity for the Phyn valve."""

    _device: PhynPlusDevice

    def __init__(self, device: PhynPlusDevice) -> None:
        """Initialize the Phyn Valve."""
        super().__init__("shutoff_valve", "Shutoff valve", device)
        self._attr_supported_features = ValveEntityFeature(ValveEntityFeature.OPEN | ValveEntityFeature.CLOSE)
        self._attr_device_class = ValveDeviceClass.WATER
        self._attr_reports_position = False
        self._last_known_state: bool = False

    async def async_open_valve(self) -> None:
        """Open the valve."""
        await self._device.coordinator.api_client.device.open_valve(self._device.id)

    def open_valve(self) -> None:
        """Open the valve."""
        raise NotImplementedError()

    async def async_close_valve(self) -> None:
        """Close the valve."""
        await self._device.coordinator.api_client.device.close_valve(self._device.id)

    def close_valve(self) -> None:
        """Close valve."""
        raise NotImplementedError()

    @property
    def _attr_is_closed(self) -> bool | None:
        """ Is the valve closed """
        if self._device.valve_open is None:
            return None
        self._last_known_state = self._device.valve_open
        return not self._device.valve_open

    @property
    def _attr_is_opening(self) -> bool:
        """ Is the valve opening """
        if self._device.valve_changing and self._device._last_known_valve_state is False:
            return True
        return False

    @property
    def _attr_is_closing(self) -> bool:
        """ Is the valve closing """
        if self._device.valve_changing and self._device._last_known_valve_state is True:
            return True
        return False


# ---------------------------------------------------------------------------
# Extra Phyn Plus sensors, driven by data the device already sends.
# ---------------------------------------------------------------------------

def _num(value: Any, digits: int = 2) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return round(float(value), digits)
    return None


def _ms_to_dt(value: Any) -> datetime | None:
    if isinstance(value, (int, float)) and value > 0:
        return dt_util.utc_from_timestamp(value / 1000)
    return None


def _stat(section: str, key: str, digits: int = 2) -> Callable[[PhynPlusDevice], float | None]:
    return lambda d: _num(d.summary_state.get(section, {}).get(key), digits)


def _summary_attrs(section: str) -> Callable[[PhynPlusDevice], dict[str, Any]]:
    def attrs(d: PhynPlusDevice) -> dict[str, Any]:
        ts = _ms_to_dt(d.summary_state.get(section, {}).get("ts"))
        return {"summary_time": ts.isoformat() if ts else None}
    return attrs


def _usage_total(attr: str) -> Callable[[PhynPlusDevice], float | None]:
    return lambda d: _num(getattr(d, attr).get("water_consumption"), 1)


def _usage_details(attr: str, label: str) -> Callable[[PhynPlusDevice], dict[str, Any]]:
    def attrs(d: PhynPlusDevice) -> dict[str, Any]:
        data = getattr(d, attr)
        details = data.get("details") or {}
        return {
            label: {k: _num(v, 2) for k, v in sorted(details.items(), key=lambda i: (len(str(i[0])), str(i[0])))},
            "events": data.get("water_usage_event_count"),
        }
    return attrs


def _rssi(d: PhynPlusDevice) -> int | None:
    value = d.realtime_state.get("rssi")
    if value is None:
        value = d.summary_state.get("signal_strength")
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _last_test_attrs(d: PhynPlusDevice) -> dict[str, Any]:
    test = d.latest_health_test
    if not test:
        return {}
    return {
        "successful": test.get("is_success"),
        "end_reason": d.health_test_end_reason(test),
        "leak_severity": test.get("leak_severity"),
        "started_by": test.get("started_by"),
        "duration_type": {"s": "short", "e": "extended"}.get(test.get("duration_type"), test.get("duration_type")),
        "attempt": test.get("attempt"),
        "max_pressure_drop_psi": _num(test.get("max_pressure_drop"), 3),
    }


def _last_result_attrs(d: PhynPlusDevice) -> dict[str, Any]:
    test = d.latest_successful_health_test
    if not test:
        return {}
    end = _ms_to_dt(test.get("end_time"))
    return {
        "test_time": end.isoformat() if end else None,
        "is_leak": test.get("is_leak"),
        "is_warning": test.get("is_warn"),
        "max_pressure_drop_psi": _num(test.get("max_pressure_drop"), 3),
        "flow_rate_estimate": test.get("flow_rate_estimate"),
    }


@dataclass(frozen=True, kw_only=True)
class PhynSensorDescription:
    """Declarative description of a Phyn Plus sensor."""

    key: str
    name: str
    value_fn: Callable[[PhynPlusDevice], Any]
    attrs_fn: Callable[[PhynPlusDevice], dict[str, Any]] | None = None
    device_class: SensorDeviceClass | None = None
    state_class: SensorStateClass | None = None
    unit: str | None = None
    precision: int | None = None
    icon: str | None = None
    entity_category: EntityCategory | None = None
    enabled_default: bool = True
    options: list[str] | None = field(default=None)


class PhynDescribedSensor(PhynEntity, SensorEntity):
    """Sensor whose value comes from a PhynSensorDescription."""

    _device: PhynPlusDevice

    def __init__(self, device: PhynPlusDevice, desc: PhynSensorDescription) -> None:
        super().__init__(desc.key, desc.name, device)
        self._desc = desc
        self._attr_device_class = desc.device_class
        self._attr_state_class = desc.state_class
        self._attr_native_unit_of_measurement = desc.unit
        self._attr_suggested_display_precision = desc.precision
        self._attr_entity_category = desc.entity_category
        self._attr_entity_registry_enabled_default = desc.enabled_default
        if desc.icon:
            self._attr_icon = desc.icon
        if desc.options:
            self._attr_options = desc.options

    @property
    def native_value(self) -> Any:
        return self._desc.value_fn(self._device)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self._desc.attrs_fn is None:
            return None
        return self._desc.attrs_fn(self._device)


_P = dict(device_class=SensorDeviceClass.PRESSURE, state_class=SensorStateClass.MEASUREMENT,
          unit=UnitOfPressure.PSI, precision=1)
_T = dict(device_class=SensorDeviceClass.TEMPERATURE, state_class=SensorStateClass.MEASUREMENT,
          unit=UnitOfTemperature.FAHRENHEIT, precision=1)
_GAL = dict(device_class=SensorDeviceClass.WATER, unit=UnitOfVolume.GALLONS, precision=1,
            icon=WATER_ICON)

PP_EXTRA_SENSORS: tuple[PhynSensorDescription, ...] = (
    # Summary statistics from the REST state endpoint (Phyn's own window).
    PhynSensorDescription(key="pressure_min", name="Pressure minimum",
                          value_fn=_stat("pressure", "min"), attrs_fn=_summary_attrs("pressure"), **_P),
    PhynSensorDescription(key="pressure_max", name="Pressure maximum",
                          value_fn=_stat("pressure", "max"), attrs_fn=_summary_attrs("pressure"), **_P),
    PhynSensorDescription(key="pressure_median", name="Pressure median",
                          value_fn=_stat("pressure", "median"), attrs_fn=_summary_attrs("pressure"), **_P),
    PhynSensorDescription(key="pressure_p5", name="Pressure 5th percentile", enabled_default=False,
                          value_fn=_stat("pressure", "percentile5"), attrs_fn=_summary_attrs("pressure"), **_P),
    PhynSensorDescription(key="pressure_p95", name="Pressure 95th percentile",
                          value_fn=_stat("pressure", "percentile95"), attrs_fn=_summary_attrs("pressure"), **_P),
    PhynSensorDescription(key="pressure_alert_threshold", name="High pressure alert threshold",
                          value_fn=_stat("pressure", "pressure_threshold_95"),
                          entity_category=EntityCategory.DIAGNOSTIC,
                          device_class=SensorDeviceClass.PRESSURE, unit=UnitOfPressure.PSI, precision=1),
    PhynSensorDescription(key="temperature_min", name="Water temperature minimum",
                          value_fn=_stat("temperature", "min"), attrs_fn=_summary_attrs("temperature"), **_T),
    PhynSensorDescription(key="temperature_max", name="Water temperature maximum",
                          value_fn=_stat("temperature", "max"), attrs_fn=_summary_attrs("temperature"), **_T),
    PhynSensorDescription(key="flow_peak", name="Peak flow rate",
                          value_fn=_stat("flow", "max"), attrs_fn=_summary_attrs("flow"),
                          device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
                          state_class=SensorStateClass.MEASUREMENT,
                          unit=UnitOfVolumeFlowRate.GALLONS_PER_MINUTE, precision=2),
    # Usage breakdowns. No state_class: these are period totals for display,
    # and the lifetime meter is the sensor to use in the Energy dashboard.
    PhynSensorDescription(key="usage_events_today", name="Water use events today",
                          value_fn=lambda d: d.usage_today.get("water_usage_event_count"),
                          attrs_fn=lambda d: {
                              **_usage_details("usage_today", "hourly_gallons")(d),
                              "average_consumption": d.usage_today.get("average_consumption"),
                          },
                          state_class=SensorStateClass.TOTAL_INCREASING, unit="events",
                          icon="mdi:counter"),
    PhynSensorDescription(key="usage_yesterday", name="Water usage yesterday",
                          value_fn=_usage_total("usage_yesterday"),
                          attrs_fn=_usage_details("usage_yesterday", "hourly_gallons"), **_GAL),
    PhynSensorDescription(key="usage_month", name="Water usage this month",
                          value_fn=_usage_total("usage_month"),
                          attrs_fn=_usage_details("usage_month", "daily_gallons"), **_GAL),
    PhynSensorDescription(key="usage_year", name="Water usage this year",
                          value_fn=_usage_total("usage_year"),
                          attrs_fn=_usage_details("usage_year", "monthly_gallons"), **_GAL),
    # Leak tests.
    PhynSensorDescription(key="last_leak_test", name="Last leak test",
                          value_fn=lambda d: _ms_to_dt((d.latest_health_test or {}).get("end_time")),
                          attrs_fn=_last_test_attrs, device_class=SensorDeviceClass.TIMESTAMP,
                          icon="mdi:pipe-leak"),
    PhynSensorDescription(key="last_leak_test_result", name="Last leak test result",
                          value_fn=lambda d: (d.latest_successful_health_test or {}).get("leak_severity"),
                          attrs_fn=_last_result_attrs, icon="mdi:pipe-leak"),
    PhynSensorDescription(key="leak_test_valve_failures", name="Leak test valve failures",
                          value_fn=lambda d: d.recent_valve_failures,
                          attrs_fn=lambda d: d.recent_valve_failure_details,
                          state_class=SensorStateClass.MEASUREMENT, unit="runs",
                          icon="mdi:valve-closed", entity_category=EntityCategory.DIAGNOSTIC),
    # Connectivity diagnostics from the realtime packets.
    PhynSensorDescription(key="wifi_signal", name="Wi-Fi signal", value_fn=_rssi,
                          device_class=SensorDeviceClass.SIGNAL_STRENGTH,
                          state_class=SensorStateClass.MEASUREMENT,
                          unit=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
                          entity_category=EntityCategory.DIAGNOSTIC),
    PhynSensorDescription(key="ip_address", name="IP address", enabled_default=False,
                          value_fn=lambda d: d.realtime_state.get("ip"),
                          icon="mdi:ip-network", entity_category=EntityCategory.DIAGNOSTIC),
    PhynSensorDescription(key="active_flow_threshold", name="Active flow threshold",
                          enabled_default=False,
                          value_fn=lambda d: _num(d.realtime_state.get("active_flow_th"), 3),
                          device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
                          unit=UnitOfVolumeFlowRate.GALLONS_PER_MINUTE, precision=2,
                          entity_category=EntityCategory.DIAGNOSTIC),
)
