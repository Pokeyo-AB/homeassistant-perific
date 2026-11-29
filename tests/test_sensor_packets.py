"""Each sensor reads the latest packet its description names."""
from unittest.mock import MagicMock

from perific_integration.perific.client import LatestPackets
from perific_integration.sensor import SENSOR_TYPES, PerificSensor


def _packet(iavg):
    return {"hdr": 1, "iid": 1, "ts": 0, "seqno": 1, "it": "Phase", "pv": 2,
            "fw": "1", "rssi": -60, "data": {"seqno": 1, "iavg": iavg}}


def _sensor(key, latest):
    coordinator = MagicMock()
    coordinator.get_device_data.return_value = latest
    sensor = PerificSensor.__new__(PerificSensor)
    sensor.coordinator = coordinator
    sensor.device = MagicMock(id=1)
    sensor.entity_description = next(d for d in SENSOR_TYPES if d.key == key)
    return sensor


def test_minute_current_reads_minute_packet_and_current_reads_real_time():
    latest = LatestPackets.model_validate({
        "PhaseMinute": _packet([1.5, 2.5, 3.5]),
        "PhaseRealTime": _packet([9.0, 9.0, 9.0]),
    })
    assert _sensor("minute_current_l1", latest).native_value == 1.5
    assert _sensor("minute_current_l3", latest).native_value == 3.5
    assert _sensor("current_l1", latest).native_value == 9.0


def test_minute_current_is_unknown_without_minute_packet():
    latest = LatestPackets.model_validate({"PhaseRealTime": _packet([9.0, 9.0, 9.0])})
    assert _sensor("minute_current_l2", latest).native_value is None
