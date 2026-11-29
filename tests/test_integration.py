"""End to end in Home Assistant: entities from a real payload, and the energy
import through the real recorder."""
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)

import custom_components.perific.hub  # noqa: F401  (so patch() can resolve it)
from custom_components.perific.perific.client import Item, LatestItemPackets, PhaseDataPoint

DOMAIN = "perific"
HUB = "custom_components.perific.hub.Hub"
NOW_MS = 1795970000000

ITEM = Item(ItemId=1743090273405, Name="Lastbalancer", SystemName="Lastbalancer",
            ItemCategory="LocalPhysical", ItemType="Phase", ItemSubType="EM2One",
            MacAddress="c0:5d:89:a9:1e:5c", TimeZone="Europe/Stockholm",
            CreationTime="2026-11-29T10:00:00")
PACKETS = LatestItemPackets(**{"ItemId": 1743090273405, "LatestPackets": {
    "PhaseRealTime": {"hdr": 1002, "iid": 1, "ts": NOW_MS, "seqno": 1, "it": "Phase", "pv": 3,
                      "fw": "4.5.9-b", "rssi": -69,
                      "data": {"dv": 2, "hiavg": [1.7, 2.2, 3.5], "huavg": [236.4, 238.6, 234.6]}},
    "PhaseMinute": {"hdr": 1004, "iid": 1, "ts": NOW_MS, "seqno": 1, "it": "Phase", "pv": 3,
                    "fw": "4.5.9-b", "rssi": -69,
                    "data": {"dv": 2, "hiavg": [1.6, 2.1, 3.4], "huavg": [236, 238, 234],
                             "hwi": 124927.06, "hwo": 0}}}})


@pytest.fixture(autouse=True)
async def auto_enable_custom_integrations(recorder_mock, enable_custom_integrations, hass):
    yield
    # Shut down in Home Assistant's order: unload the entry (cancels the energy
    # import) and let the recorder finish its queries before it is closed, or
    # a statistics read can race the recorder's connection close.
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    await async_wait_recording_done(hass)


async def _setup(hass, phase_rows=None):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="me@example.se",
                            data={CONF_USERNAME: "me@example.se", CONF_PASSWORD: "pw"})
    entry.add_to_hass(hass)

    async def phase_data(self, item_id, start, end, time_zone):
        return phase_rows or []

    with patch(f"{HUB}.async_login", return_value=None), patch(
        f"{HUB}.fetch_devices", return_value=[ITEM]
    ), patch(f"{HUB}.get_sensor_data", return_value=[PACKETS]), patch(
        f"{HUB}.get_phase_data", phase_data
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_device_and_entities_from_a_real_payload(hass):
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.LOADED

    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, 1743090273405)})
    assert device.model == "Perific One"
    assert device.model_id == "EM2One"
    assert device.sw_version == "4.5.9-b"

    states = {s.entity_id: s for s in hass.states.async_all() if s.entity_id.startswith(("sensor.", "binary_sensor."))}
    by_name = {s.attributes.get("friendly_name"): s.state for s in states.values()}
    assert by_name["Lastbalancer Current L3"] == "3.5"
    assert by_name["Lastbalancer Energy Total"] == "124927.06"
    assert by_name["Lastbalancer Wi-Fi signal"] == "-69"
    assert by_name["Lastbalancer Firmware"] == "4.5.9-b"
    # Diagnostics-only metadata and minute currents (device has a meter counter)
    # are not enabled by default.
    assert "Lastbalancer MAC address" not in by_name
    assert "Lastbalancer Minute current L1" not in by_name


async def test_energy_history_through_the_real_recorder(hass):
    from homeassistant.components.recorder.statistics import get_last_statistics
    from homeassistant.components.recorder import get_instance

    rows = [PhaseDataPoint(ts=f"2026-11-29T{h:02d}:00:00",
                           data={"dv": 2, "hwi": 124900.0 + h, "hwpi": [0.2, 0.3, 0.5]})
            for h in range(10, 14)]
    entry = await _setup(hass, phase_rows=rows)
    importer_now = datetime(2026, 11, 29, 14, 30, tzinfo=timezone.utc)
    from custom_components.perific.energy_statistics import EnergyStatisticsImporter

    importer = EnergyStatisticsImporter(hass, entry.runtime_data.hub, entry.runtime_data.devices)

    async def phase_data(item_id, start, end, time_zone):
        return rows

    importer._hub = type("H", (), {"get_phase_data": staticmethod(phase_data)})()
    await importer.async_run(importer_now)
    await async_wait_recording_done(hass)

    sid = "perific:energy_import_1743090273405"
    last = await get_instance(hass).async_add_executor_job(
        get_last_statistics, hass, 1, sid, True, {"state", "sum"}
    )
    assert last[sid][0]["state"] == 124913.0
    assert last[sid][0]["sum"] == 3.0  # 10:00 is the baseline, then +1 per hour
    # The importer reads it back the same way on its next run.
    assert (await importer._recorder_get_last(sid))[2] == 3.0
    # Rows are 09..12 UTC (10..13 Stockholm). The base for a rebuild from
    # 12 UTC is the 11 UTC row; before the first row there is none.
    before = await importer._recorder_get_before(sid, datetime(2026, 11, 29, 12, tzinfo=timezone.utc))
    assert before[0] == datetime(2026, 11, 29, 11, tzinfo=timezone.utc) and before[2] == 2.0
    assert await importer._recorder_get_before(sid, datetime(2026, 11, 29, 9, tzinfo=timezone.utc)) is None


# --- devices added to or removed from the Perific account ---

ITEM2 = Item(ItemId=1800000000002, Name="Garage", SystemName="Garage", ItemCategory="LocalPhysical",
             ItemType="Phase", ItemSubType="EM2One", MacAddress="aa:bb:cc:dd:ee:02",
             TimeZone="Europe/Stockholm", CreationTime="2026-11-29T10:00:00")
PACKETS2 = LatestItemPackets(**{**PACKETS.model_dump(by_alias=True), "ItemId": 1800000000002})


async def _refresh_device_list(hass, entry, items, packets):
    coordinator = entry.runtime_data
    coordinator._devices_checked = None  # due for a device-list check
    with patch(f"{HUB}.fetch_devices", return_value=items), patch(
        f"{HUB}.get_sensor_data", return_value=packets
    ):
        await coordinator.async_refresh()
        await hass.async_block_till_done()


def _device(hass, item_id):
    return dr.async_get(hass).async_get_device(identifiers={(DOMAIN, item_id)})


async def test_new_device_gets_entities_without_reload(hass):
    entry = await _setup(hass)
    assert _device(hass, 1800000000002) is None
    await _refresh_device_list(hass, entry, [ITEM, ITEM2], [PACKETS, PACKETS2])
    assert _device(hass, 1800000000002) is not None
    names = {s.attributes.get("friendly_name") for s in hass.states.async_all()}
    assert "Garage Current L1" in names


def _later(hours):
    """time.monotonic() as if `hours` had passed."""
    import time as _time

    real = _time.monotonic
    return patch("custom_components.perific.coordinator.time.monotonic",
                 side_effect=lambda: real() + hours * 3600)


async def test_device_missing_once_is_kept(hass):
    """A device absent from one answer (glitch, moved between systems) stays."""
    entry = await _setup(hass)
    await _refresh_device_list(hass, entry, [ITEM, ITEM2], [PACKETS, PACKETS2])
    await _refresh_device_list(hass, entry, [ITEM2], [PACKETS2])
    assert _device(hass, 1743090273405) is not None
    with _later(12):
        await _refresh_device_list(hass, entry, [ITEM2], [PACKETS2])
    assert _device(hass, 1743090273405) is not None


async def test_device_missing_for_a_day_is_removed(hass):
    entry = await _setup(hass)
    await _refresh_device_list(hass, entry, [ITEM, ITEM2], [PACKETS, PACKETS2])
    await _refresh_device_list(hass, entry, [ITEM2], [PACKETS2])
    with _later(25):
        await _refresh_device_list(hass, entry, [ITEM2], [PACKETS2])
    assert _device(hass, 1743090273405) is None
    assert _device(hass, 1800000000002) is not None


async def test_device_back_after_removal_gets_entities_again(hass):
    entry = await _setup(hass)
    await _refresh_device_list(hass, entry, [ITEM, ITEM2], [PACKETS, PACKETS2])
    await _refresh_device_list(hass, entry, [ITEM2], [PACKETS2])
    with _later(25):
        await _refresh_device_list(hass, entry, [ITEM2], [PACKETS2])
        assert _device(hass, 1743090273405) is None
        await _refresh_device_list(hass, entry, [ITEM, ITEM2], [PACKETS, PACKETS2])
    assert _device(hass, 1743090273405) is not None
    names = {s.attributes.get("friendly_name") for s in hass.states.async_all()}
    assert "Lastbalancer Current L1" in names


async def test_device_back_within_the_grace_period_is_not_removed_later(hass):
    entry = await _setup(hass)
    await _refresh_device_list(hass, entry, [ITEM, ITEM2], [PACKETS, PACKETS2])
    await _refresh_device_list(hass, entry, [ITEM2], [PACKETS2])
    await _refresh_device_list(hass, entry, [ITEM, ITEM2], [PACKETS, PACKETS2])
    with _later(25):
        await _refresh_device_list(hass, entry, [ITEM2], [PACKETS2])
    assert _device(hass, 1743090273405) is not None


async def test_devices_cannot_be_deleted_while_not_loaded(hass):
    from custom_components.perific import async_remove_config_entry_device

    entry = MockConfigEntry(domain=DOMAIN, unique_id="x", data={CONF_USERNAME: "x", CONF_PASSWORD: "y"})
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, 42)}, name="Unknown")
    assert await async_remove_config_entry_device(hass, entry, device) is False


async def test_rejected_relogin_during_setup_starts_reauth(hass):
    from custom_components.perific.hub import InvalidAuth

    entry = MockConfigEntry(domain=DOMAIN, unique_id="me@example.se",
                            data={CONF_USERNAME: "me@example.se", CONF_PASSWORD: "pw"})
    entry.add_to_hass(hass)
    with patch(f"{HUB}.async_login", return_value=None), patch(
        f"{HUB}.fetch_devices", side_effect=InvalidAuth("x")
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert any(f["context"]["source"] == "reauth" for f in hass.config_entries.flow.async_progress())


async def test_empty_device_list_removes_nothing(hass):
    entry = await _setup(hass)
    await _refresh_device_list(hass, entry, [], [])
    assert _device(hass, 1743090273405) is not None


async def test_only_devices_gone_from_the_account_can_be_deleted(hass):
    from custom_components.perific import async_remove_config_entry_device

    entry = await _setup(hass)
    present = _device(hass, 1743090273405)
    assert await async_remove_config_entry_device(hass, entry, present) is False
    gone = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, 42)}, name="Old")
    assert await async_remove_config_entry_device(hass, entry, gone) is True
