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
    assert info["model"] == "EM2One"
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
