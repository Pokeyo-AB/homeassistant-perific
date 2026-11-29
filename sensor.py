"""Platform for sensor integration."""

from __future__ import annotations

from datetime import datetime

import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
)

from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass
)
from homeassistant.const import (
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfPower,
    UnitOfElectricPotential,
    UnitOfElectricCurrent,
    UnitOfEnergy
)


from .const import (
    ATTR_POWER_L1,
    ATTR_POWER_L2,
    ATTR_POWER_L3,
    ATTR_VOLTAGE_L1,
    ATTR_VOLTAGE_L2,
    ATTR_VOLTAGE_L3,
    ATTR_CURRENT_L1,    
    ATTR_CURRENT_L2,
    ATTR_CURRENT_L3,
    ATTR_MINUTE_CURRENT_L1,
    ATTR_MINUTE_CURRENT_L2,
    ATTR_MINUTE_CURRENT_L3,
    ATTR_POWER_TOTAL,
    ATTR_ENERGY_TOTAL,
    ATTR_ENERGY_EXPORT_TOTAL,
    ATTR_MAC_ADDRESS,
    ATTR_CREATION_TIME,
    ATTR_ID,
    ATTR_ITEM_CATEGORY,
    ATTR_ITEM_SUB_TYPE,
    ATTR_ITEM_TYPE,
    ATTR_NAME,
    ATTR_SYSTEM_NAME,
    ATTR_TIME_ZONE,
    ATTR_WIFI_SIGNAL,
    ATTR_FIRMWARE,
)
from .coordinator import Device, PerificCoordinator
from collections.abc import Callable
from dataclasses import dataclass
from .perific import ItemPacket, LatestPackets
from .perific.client import ItemPacketData

from .entity import PerificEntity, newest_packet

if TYPE_CHECKING:
    from . import HubConfigEntry

_LOGGER = logging.getLogger(__name__)

# All entities read the shared coordinator, so updates need no throttling.
PARALLEL_UPDATES = 0

@dataclass(frozen=True, kw_only=True)
class PerificSensorEntityDescription(SensorEntityDescription):
    value_func: Callable[[ItemPacket], float | str | None]
    # Which latest packet the value comes from: "real_time" or "minute".
    packet: str = "real_time"


MINUTE_CURRENT_KEYS = {ATTR_MINUTE_CURRENT_L1, ATTR_MINUTE_CURRENT_L2, ATTR_MINUTE_CURRENT_L3}


def _reports_energy_counter(packets: LatestPackets | None) -> bool:
    """True if the device's minute packet carries the meter's kWh counter."""
    minute = getattr(packets, "phase_minute", None) if packets else None
    return bool(minute and minute.data.hwi)


def safe_get(data: ItemPacketData, attr: str, index: int) -> Any:
    """Return data.attr[index], or the whole value when index is -1.

    Missing fields give None. Real zeros are kept: an energy counter at 0.0
    (e.g. hwo with no export) is a valid reading, not a missing one.
    """
    try:
        value = getattr(data, attr)
        if value is None:
            return None
        if index == -1:
            return value
        if len(value) > index:
            return value[index]
    except Exception:
        return None
    return None

def get_current(data: ItemPacket, idx: int) -> float | None:
    v: float | None = safe_get(data.data, "hiavg", idx)
    result: float | None = v if v is not None else safe_get(data.data, "iavg", idx)
    return result

def get_voltage(data: ItemPacket, idx: int) -> float | None:
    v: float | None = safe_get(data.data, "huavg", idx)
    result: float | None = v if v is not None else safe_get(data.data, "uavg", idx)
    return result


SENSOR_TYPES: tuple[PerificSensorEntityDescription, ...] = (
    PerificSensorEntityDescription(
        key=ATTR_VOLTAGE_L1,
        translation_key="voltage_l1",
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        suggested_display_precision=0,
        value_func=lambda data: get_voltage(data, 0),
    ),
    PerificSensorEntityDescription(
        key=ATTR_VOLTAGE_L2,
        translation_key="voltage_l2",
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        suggested_display_precision=0,
        value_func=lambda data: get_voltage(data, 1),
    ),
    PerificSensorEntityDescription(
        key=ATTR_VOLTAGE_L3,
        translation_key="voltage_l3",
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        suggested_display_precision=0,
        value_func=lambda data: get_voltage(data, 2),
    ),
    
    PerificSensorEntityDescription(
        key=ATTR_CURRENT_L1,
        translation_key="current_l1",
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        suggested_display_precision=1,
        value_func=lambda data: get_current(data, 0),
    ),
    PerificSensorEntityDescription(
        key=ATTR_CURRENT_L2,
        translation_key="current_l2",
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        suggested_display_precision=1,
        value_func=lambda data: get_current(data, 1),
    ),
    PerificSensorEntityDescription(
        key=ATTR_CURRENT_L3,
        translation_key="current_l3",
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        suggested_display_precision=1,
        value_func=lambda data: get_current(data, 2),
    ),
    # Average current over the last minute. It averages out the load swings a
    # single real-time sample misses, which matters on devices that report no
    # energy counter, where consumption is estimated by integrating current.
    PerificSensorEntityDescription(
        key=ATTR_MINUTE_CURRENT_L1,
        translation_key="minute_current_l1",
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        suggested_display_precision=1,
        packet="minute",
        value_func=lambda data: get_current(data, 0),
    ),
    PerificSensorEntityDescription(
        key=ATTR_MINUTE_CURRENT_L2,
        translation_key="minute_current_l2",
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        suggested_display_precision=1,
        packet="minute",
        value_func=lambda data: get_current(data, 1),
    ),
    PerificSensorEntityDescription(
        key=ATTR_MINUTE_CURRENT_L3,
        translation_key="minute_current_l3",
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        suggested_display_precision=1,
        packet="minute",
        value_func=lambda data: get_current(data, 2),
    ),
    
    
    PerificSensorEntityDescription(
        key=ATTR_POWER_L1,
        translation_key="power_l1",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=2,
        value_func=lambda data: (
            ((get_current(data, 0) or 0) * ((get_voltage(data, 0) or 230.0))) / 1000
        ),
    ),
    PerificSensorEntityDescription(
        key=ATTR_POWER_L2,
        translation_key="power_l2",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=2,
        value_func=lambda data: (
            ((get_current(data, 1) or 0) * ((get_voltage(data, 1) or 230.0))) / 1000
        ),
    ),
    PerificSensorEntityDescription(
        key=ATTR_POWER_L3,
        translation_key="power_l3",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=2,
        value_func=lambda data: (
            ((get_current(data, 2) or 0) * ((get_voltage(data, 2) or 230.0))) / 1000
        ),
    ),
    PerificSensorEntityDescription(
        key=ATTR_POWER_TOTAL,
        translation_key="power_total",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        suggested_display_precision=2,
        value_func=lambda data: sum(
            (get_current(data, i) or 0)
            * (get_voltage(data, i) or 230.0)
            for i in range(3)
        )
        / 1000,
    ),
    PerificSensorEntityDescription(
        key=ATTR_ENERGY_TOTAL,
        translation_key="energy_total",
        packet="minute",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=3,
        value_func=lambda data: safe_get(data.data, "hwi", -1),
    ),
    PerificSensorEntityDescription(
        key=ATTR_ENERGY_EXPORT_TOTAL,
        translation_key="energy_export_total",
        packet="minute",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=3,
        # None (unknown) when the device does not report hwo; older firmware
        # (packet version 2) has no hwi/hwo. A -1 sentinel here would be
        # recorded as a reading and break the long-term statistics.
        value_func=lambda data: safe_get(data.data, "hwo", -1),
    ),
    PerificSensorEntityDescription(
        key=ATTR_WIFI_SIGNAL,
        translation_key="wifi_signal",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_func=lambda packet: packet.rssi,
    ),
    PerificSensorEntityDescription(
        key=ATTR_FIRMWARE,
        translation_key="firmware",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_func=lambda packet: packet.fw,
    ),
    PerificSensorEntityDescription(
        key=ATTR_MAC_ADDRESS,
        translation_key="mac_address",
        device_class=None,
        state_class=None,
        native_unit_of_measurement=None,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_func=lambda data: None,  # read from the device model
    ),
        PerificSensorEntityDescription(
        key=ATTR_CREATION_TIME,
        translation_key="creation_time",
        device_class=SensorDeviceClass.TIMESTAMP,
        state_class=None,
        native_unit_of_measurement=None,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_func=lambda data: None,  # read from the device model
    ),
    PerificSensorEntityDescription(
        key=ATTR_ID,
        translation_key="item_id",
        device_class=None,
        state_class=None,
        native_unit_of_measurement=None,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_func=lambda data: None,  # read from the device model
    ),
    PerificSensorEntityDescription(
        key=ATTR_ITEM_CATEGORY,
        translation_key="item_category",
        device_class=None,
        state_class=None,
        native_unit_of_measurement=None,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_func=lambda data: None,  # read from the device model
    ),
    PerificSensorEntityDescription(
        key=ATTR_ITEM_SUB_TYPE,
        translation_key="item_sub_type",
        device_class=None,
        state_class=None,
        native_unit_of_measurement=None,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_func=lambda data: None,  # read from the device model
    ),
    PerificSensorEntityDescription(
        key=ATTR_ITEM_TYPE,
        translation_key="item_type",
        device_class=None,
        state_class=None,
        native_unit_of_measurement=None,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_func=lambda data: None,  # read from the device model
    ),
    PerificSensorEntityDescription(
        key=ATTR_NAME,
        translation_key="name",
        device_class=None,
        state_class=None,
        native_unit_of_measurement=None,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_func=lambda data: None,  # read from the device model
    ),
    PerificSensorEntityDescription(
        key=ATTR_SYSTEM_NAME,
        translation_key="system_name",
        device_class=None,
        state_class=None,
        native_unit_of_measurement=None,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_func=lambda data: None,  # read from the device model
    ),
    PerificSensorEntityDescription(
        key=ATTR_TIME_ZONE,
        translation_key="time_zone",
        device_class=None,
        state_class=None,
        native_unit_of_measurement=None,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_func=lambda data: None,  # read from the device model
    ),
)

def _sensor_keys(device: Device) -> list[str]:
    """The sensors a device gets (Phase devices only for now)."""
    sensors: list[str] = []
    if device.type == "Phase":
        sensors.extend([
            ATTR_CURRENT_L1,
            ATTR_CURRENT_L2,
            ATTR_CURRENT_L3,
            ATTR_MINUTE_CURRENT_L1,
            ATTR_MINUTE_CURRENT_L2,
            ATTR_MINUTE_CURRENT_L3,
            ATTR_VOLTAGE_L1,
            ATTR_VOLTAGE_L2,
            ATTR_VOLTAGE_L3,
            ATTR_POWER_L1,
            ATTR_POWER_L2,
            ATTR_POWER_L3,
            ATTR_POWER_TOTAL,
            ATTR_ENERGY_TOTAL,
            ATTR_ENERGY_EXPORT_TOTAL,
            ATTR_WIFI_SIGNAL,
            ATTR_FIRMWARE,
            ATTR_MAC_ADDRESS,
            ATTR_CREATION_TIME,
            ATTR_ID,
            ATTR_ITEM_CATEGORY,
            ATTR_ITEM_SUB_TYPE,
            ATTR_ITEM_TYPE,
            ATTR_NAME,
            ATTR_SYSTEM_NAME,
            ATTR_TIME_ZONE
        ])
    return sensors


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: HubConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add sensors, also for devices added to the Perific account later."""
    coordinator = config_entry.runtime_data
    known: set[int] = set()

    @callback
    def _add_new_devices() -> None:
        # Forget removed devices, so one that comes back gets entities again.
        known.intersection_update(d.id for d in coordinator.devices)
        new = [d for d in coordinator.devices if d.id not in known]
        known.update(d.id for d in new)
        entities = [
            PerificSensor(coordinator, device.id, description)
            for device in new
            for description in SENSOR_TYPES
            if description.key in _sensor_keys(device)
        ]
        if entities:
            async_add_entities(entities)

    _add_new_devices()
    config_entry.async_on_unload(coordinator.async_add_listener(_add_new_devices))
        
class PerificSensor(PerificEntity, SensorEntity):
    entity_description: PerificSensorEntityDescription
    def __init__(self, coordinator: PerificCoordinator, device_id: int, description: PerificSensorEntityDescription) -> None:
        PerificEntity.__init__(self, coordinator, device_id)
        SensorEntity.__init__(self)
        self.entity_description = description
        self._attr_unique_id = f"{self.device.id}_{description.key}"
        self._attr_translation_key = description.translation_key
        if description.key in MINUTE_CURRENT_KEYS and _reports_energy_counter(
            coordinator.get_device_data(device_id)
        ):
            # With a meter counter (hwi) these duplicate Energy Total's purpose;
            # keep them for devices that only report current.
            self._attr_entity_registry_enabled_default = False
       
    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self.entity_description.key == ATTR_CREATION_TIME and self.device.time_zone:
            # Load the zone off the event loop; _created() then finds it cached.
            await dt_util.async_get_time_zone(self.device.time_zone)

    def _created(self) -> datetime | None:
        """Creation time; Perific sends it in the device's local time."""
        if not self.device.creation_time:
            return None
        try:
            value = datetime.fromisoformat(self.device.creation_time)
        except ValueError:
            return None
        if value.tzinfo is None:
            zone = dt_util.get_time_zone(self.device.time_zone) if self.device.time_zone else None
            value = value.replace(tzinfo=zone or dt_util.get_default_time_zone())
        return value

    @property 
    def native_value(self) -> float | str | datetime | None:
        """Return the state of the sensor."""
        key = self.entity_description.key
        # Device metadata-based sensors
        if key == ATTR_MAC_ADDRESS:
            return self.device.mac
        if key == ATTR_ID:
            return self.device.id
        if key == ATTR_NAME:
            return self.device.name
        if key == ATTR_SYSTEM_NAME:
            return getattr(self.device, "system_name", None)
        if key == ATTR_ITEM_TYPE:
            return getattr(self.device, "type", None)
        if key == ATTR_ITEM_SUB_TYPE:
            return getattr(self.device, "item_sub_type", None)
        if key == ATTR_ITEM_CATEGORY:
            return getattr(self.device, "item_category", None)
        if key == ATTR_TIME_ZONE:
            return getattr(self.device, "time_zone", None)
        if key == ATTR_CREATION_TIME:
            return self._created()

        latest_data = self.coordinator.get_device_data(self.device.id)
        if not latest_data:
            return None
        if key in (ATTR_WIFI_SIGNAL, ATTR_FIRMWARE):
            packet = newest_packet(latest_data)
            return self.entity_description.value_func(packet) if packet else None
        try:
            packet = getattr(latest_data, f"phase_{self.entity_description.packet}")
            if packet is None:
                return None
            return self.entity_description.value_func(packet)
        
        except Exception as e:
            _LOGGER.exception("Error in native_value computation for sensor '%s' on device '%s': %s", self.entity_description.key, self.device.id, e)
            return None
