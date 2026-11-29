"""How the meter shows up in Home Assistant: names, device info, diagnostics."""
import json
import os
from datetime import datetime, timezone
from unittest.mock import MagicMock

from homeassistant.const import EntityCategory

from perific_integration.binary_sensor import PerificOnlineSensor, is_recent
from perific_integration.coordinator import Device
from perific_integration.perific.client import LatestPackets
from perific_integration.sensor import SENSOR_TYPES, PerificSensor

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DEVICE = Device(id=1743090273405, name="Lastbalancer", type="Phase", mac="c0:5d:89:a9:1e:5c",
                item_sub_type="EM2One", time_zone="Europe/Stockholm")
NOW_MS = 1792145950000
PACKETS = LatestPackets(**{
    "PhaseRealTime": {"hdr": 1002, "iid": 1, "ts": NOW_MS, "seqno": 1, "it": "Phase", "pv": 3,
                      "fw": "4.5.9-b", "rssi": -82,
                      "data": {"dv": 2, "hiavg": [0.7, 2.5, 1.3], "huavg": [236.9, 237.6, 238.2]}},
    "PhaseMinute": {"hdr": 1004, "iid": 1, "ts": NOW_MS - 70000, "seqno": 1, "it": "Phase", "pv": 3,
                    "fw": "4.5.9-b", "rssi": -80, "data": {"dv": 2, "hwi": 123139.597, "hwo": 0}},
})
METADATA_KEYS = {"MacAddress", "CreationTime", "ItemId", "ItemCategory", "ItemSubType",
                 "ItemType", "Name", "SystemName", "TimeZone"}


def _coordinator(packets=PACKETS):
    coordinator = MagicMock()
    coordinator.get_device.return_value = DEVICE
    coordinator.get_device_data.return_value = packets
    return coordinator


def _sensor(key):
    [description] = [d for d in SENSOR_TYPES if d.key == key]
    return PerificSensor(_coordinator(), DEVICE.id, description)


def test_entity_names_come_from_translations():
    sensor = _sensor("current_l1")
    assert "_attr_name" not in vars(sensor)  # HA adds the device name itself
    assert sensor.translation_key == "current_l1"


def test_every_entity_has_a_translated_name():
    with open(os.path.join(ROOT, "translations", "en.json")) as f:
        names = json.load(f)["entity"]
    for d in SENSOR_TYPES:
        assert names["sensor"][d.translation_key]["name"], d.translation_key
    assert names["binary_sensor"]["online"]["name"]


def test_device_info_has_model_firmware_and_serial():
    info = _sensor("current_l1").device_info
    assert info["model"] == "Perific One"
    assert info["sw_version"] == "4.5.9-b"
    assert info["serial_number"] == "1743090273405"
    assert info["manufacturer"] == "Perific Technologies AB"


def test_metadata_sensors_are_hidden_diagnostics():
    for d in SENSOR_TYPES:
        if d.key in METADATA_KEYS:
            assert d.entity_category is EntityCategory.DIAGNOSTIC, d.key
            assert d.entity_registry_enabled_default is False, d.key


def test_wifi_signal_and_firmware():
    wifi = _sensor("wifi_signal")
    assert wifi.native_value == -82
    assert wifi.entity_description.native_unit_of_measurement == "dBm"
    assert wifi.entity_description.entity_category is EntityCategory.DIAGNOSTIC
    assert _sensor("firmware").native_value == "4.5.9-b"


def test_is_recent():
    now = datetime.fromtimestamp(NOW_MS / 1000, timezone.utc)
    assert is_recent(NOW_MS - 60_000, now)
    assert not is_recent(NOW_MS - 10 * 60_000, now)
    assert not is_recent(None, now)


def test_online_sensor_uses_newest_packet():
    sensor = PerificOnlineSensor(_coordinator(), DEVICE.id)
    assert sensor.translation_key == "online"
    assert sensor.entity_category is EntityCategory.DIAGNOSTIC
    assert sensor.newest_packet_ts() == NOW_MS
    assert PerificOnlineSensor(_coordinator(None), DEVICE.id).newest_packet_ts() is None


def test_strings_json_matches_english_translation():
    with open(os.path.join(ROOT, "strings.json")) as f:
        strings = json.load(f)
    with open(os.path.join(ROOT, "translations", "en.json")) as f:
        english = json.load(f)
    assert strings == english


# --- review fixes: flapping, packet choice, future timestamps, firmware ---

def _hour_day_newer():
    data = PACKETS.model_dump(by_alias=True)
    for key in ("PhaseHour", "PhaseDay"):
        data[key] = dict(data["PhaseMinute"], ts=NOW_MS + 3_600_000, fw="9.9.9", rssi=-10)
    return LatestPackets(**data)


def test_newest_packet_ignores_hour_and_day_packets():
    from perific_integration.entity import newest_packet

    assert newest_packet(_hour_day_newer()).ts == NOW_MS
    assert newest_packet(_hour_day_newer()).fw == "4.5.9-b"


def test_future_timestamp_is_not_recent():
    now = datetime.fromtimestamp(NOW_MS / 1000, timezone.utc)
    assert not is_recent(NOW_MS + 10 * 60_000, now)
    assert is_recent(NOW_MS + 30_000, now)  # small clock skew is fine


def test_device_info_omits_unknown_firmware():
    coordinator = _coordinator(None)
    info = PerificSensor(coordinator, DEVICE.id,
                         [d for d in SENSOR_TYPES if d.key == "current_l1"][0]).device_info
    assert "sw_version" not in info


def _update_fake(previous, last_success_age_s, result=None, error=None):
    import time
    from types import SimpleNamespace

    async def get_sensor_data():
        if error:
            raise error
        return result

    return SimpleNamespace(hub=SimpleNamespace(get_sensor_data=get_sensor_data), data=previous,
                           _devices_checked=float("inf"),  # device list not due for a check
                           _last_success=(time.monotonic() - last_success_age_s)
                           if last_success_age_s is not None else None)


def test_one_failed_poll_keeps_previous_data():
    import asyncio

    from perific_integration.coordinator import PerificCoordinator

    previous = ["previous"]
    fake = _update_fake(previous, 20, result=None)  # hub returns None on failure
    assert asyncio.run(PerificCoordinator.update(fake)) == previous
    fake = _update_fake(previous, 20, error=RuntimeError("timeout"))
    assert asyncio.run(PerificCoordinator.update(fake)) == previous


def test_long_outage_raises_update_failed():
    import asyncio

    from homeassistant.helpers.update_coordinator import UpdateFailed

    from perific_integration.coordinator import PerificCoordinator

    for fake in (_update_fake(["previous"], 600, result=None), _update_fake(None, None, result=None)):
        try:
            asyncio.run(PerificCoordinator.update(fake))
        except UpdateFailed:
            continue
        raise AssertionError("expected UpdateFailed")


def test_successful_poll_returns_data_and_marks_time():
    import asyncio

    from perific_integration.coordinator import PerificCoordinator

    fake = _update_fake(None, None, result=["fresh"])
    assert asyncio.run(PerificCoordinator.update(fake)) == ["fresh"]
    assert fake._last_success is not None


def test_icons_live_in_icons_json():
    with open(os.path.join(ROOT, "translations", "en.json")) as f:
        sensors = json.load(f)["entity"]["sensor"]
    assert all("icon" not in v for v in sensors.values())
    with open(os.path.join(ROOT, "icons.json")) as f:
        icons = json.load(f)["entity"]["sensor"]
    assert icons["firmware"]["default"] == "mdi:chip"
    assert icons["current_l1"]["default"].startswith("mdi:")


def test_public_model_names():
    from perific_integration.entity import public_model

    assert public_model("Phase", "EM2One") == "Perific One"
    assert public_model("Phase", "EM2Max") == "Perific Max"
    assert public_model("Flow", None) == "Perific Flow"
    for legacy in ("CurrentSensor", "OpticalSensor", "None", "EM1", "EM1One"):
        assert public_model("Phase", legacy) == "Perific (older model)"
    assert public_model("Phase", "EM9Future") == "EM9Future"
    assert public_model("Phase", None) == "Perific"


def test_device_info_has_public_model_and_internal_id():
    info = _sensor("current_l1").device_info
    assert info["model"] == "Perific One"
    assert info["model_id"] == "EM2One"


def test_minute_currents_disabled_by_default_when_energy_counter_exists():
    # PACKETS' minute packet has hwi: the device reports an energy counter.
    assert _sensor("minute_current_l1").entity_registry_enabled_default is False
    assert _sensor("current_l1").entity_registry_enabled_default is True


def test_minute_currents_enabled_without_energy_counter():
    no_counter = LatestPackets(**{"PhaseMinute": {
        "hdr": 1004, "iid": 1, "ts": NOW_MS, "seqno": 1, "it": "Phase", "pv": 2, "fw": "4.2.3",
        "rssi": -81, "data": {"iavg": [0.98, 1.07, 0.60, 0.0], "uavg": [231, 232, 233, 0]}}})
    [description] = [d for d in SENSOR_TYPES if d.key == "minute_current_l1"]
    sensor = PerificSensor(_coordinator(no_counter), DEVICE.id, description)
    assert sensor.entity_registry_enabled_default is True
    assert sensor.native_value == 0.98


def test_platforms_do_not_limit_parallel_updates():
    # Entities read the shared coordinator; Home Assistant should not serialise them.
    import perific_integration.binary_sensor as binary_sensor
    import perific_integration.sensor as sensor

    assert sensor.PARALLEL_UPDATES == 0
    assert binary_sensor.PARALLEL_UPDATES == 0


def test_metadata_sensor_values():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    full = Device(id=1743090273405, name="Lastbalancer", type="Phase", mac="c0:5d:89:a9:1e:5c",
                  item_sub_type="EM2One", item_category="LocalPhysical", system_name="Hemma",
                  time_zone="Europe/Stockholm", creation_time="2025-03-27T15:44:33")
    coordinator = _coordinator()
    coordinator.get_device.return_value = full
    expected = {"MacAddress": "c0:5d:89:a9:1e:5c", "ItemId": 1743090273405, "Name": "Lastbalancer",
                "SystemName": "Hemma", "ItemType": "Phase", "ItemSubType": "EM2One",
                "ItemCategory": "LocalPhysical", "TimeZone": "Europe/Stockholm",
                "CreationTime": datetime(2025, 3, 27, 15, 44, 33, tzinfo=ZoneInfo("Europe/Stockholm"))}
    for key, value in expected.items():
        [description] = [d for d in SENSOR_TYPES if d.key == key]
        assert PerificSensor(coordinator, full.id, description).native_value == value, key


def test_sensor_without_data_is_unknown():
    [description] = [d for d in SENSOR_TYPES if d.key == "current_l1"]
    assert PerificSensor(_coordinator(None), DEVICE.id, description).native_value is None


def test_entity_for_unknown_device_is_refused():
    coordinator = _coordinator()
    coordinator.get_device.return_value = None
    [description] = [d for d in SENSOR_TYPES if d.key == "current_l1"]
    try:
        PerificSensor(coordinator, 999, description)
    except ValueError:
        return
    raise AssertionError("expected ValueError")


def test_coordinator_device_lookup():
    from types import SimpleNamespace

    from perific_integration.coordinator import PerificCoordinator, _settings_dict

    item = SimpleNamespace(item_id=1, latest_packets="packets")
    fake = SimpleNamespace(devices=[DEVICE], data=[item])
    assert PerificCoordinator.get_device(fake, DEVICE.id) is DEVICE
    assert PerificCoordinator.get_device(fake, 42) is None
    assert PerificCoordinator.get_device_data(fake, 1) == "packets"
    assert PerificCoordinator.get_device_data(fake, 2) is None
    assert PerificCoordinator.get_device_data(SimpleNamespace(data=None), 1) is None
    assert _settings_dict('{"phase": {"voltage": 240}}') == {"phase": {"voltage": 240}}
    assert _settings_dict("not json") is None
    assert _settings_dict([1]) is None


def test_created_is_a_timestamp():
    from datetime import datetime

    from homeassistant.components.sensor import SensorDeviceClass

    device = Device(id=1743090273405, name="Lastbalancer", type="Phase",
                    time_zone="Europe/Stockholm", creation_time="2025-03-27T15:44:33")
    coordinator = _coordinator()
    coordinator.get_device.return_value = device
    [description] = [d for d in SENSOR_TYPES if d.key == "CreationTime"]
    sensor = PerificSensor(coordinator, device.id, description)
    assert sensor.device_class == SensorDeviceClass.TIMESTAMP
    import asyncio

    from homeassistant.util import dt as dt_util

    asyncio.run(dt_util.async_get_time_zone("Europe/Stockholm"))  # what async_added_to_hass does
    value = sensor.native_value
    assert isinstance(value, datetime) and value.tzinfo is not None
    assert value.isoformat() == "2025-03-27T15:44:33+01:00"
    device.creation_time = "garbage"
    assert sensor.native_value is None
