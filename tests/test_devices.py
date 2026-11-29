"""Device info from the account overview reaches the device model."""
from perific_integration.coordinator import device_from_item
from perific_integration.perific.client import Item

ITEM = Item(ItemId=1743090273405, Name="Lastbalancer", SystemName="Framsidan",
            ItemCategory="Meter", ItemType="Phase", ItemSubType="EM2One",
            MacAddress="c0:5d:89:a9:1e:5c", TimeZone="Europe/Stockholm",
            CreationTime="2025-03-27T15:44:33")


def test_device_from_item_keeps_all_metadata():
    device = device_from_item(ITEM)
    assert device.id == 1743090273405
    assert device.type == "Phase"
    assert device.item_sub_type == "EM2One"
    assert device.item_category == "Meter"
    assert device.system_name == "Framsidan"
    assert device.time_zone == "Europe/Stockholm"
    assert device.creation_time == "2025-03-27T15:44:33"
    assert device.mac == "c0:5d:89:a9:1e:5c"


def test_setup_warns_when_no_devices(caplog):
    import asyncio
    from types import SimpleNamespace

    from perific_integration.coordinator import PerificCoordinator

    async def no_devices():
        return []

    fake = SimpleNamespace(hub=SimpleNamespace(fetch_devices=no_devices), devices=None)
    with caplog.at_level("WARNING"):
        asyncio.run(PerificCoordinator.setup(fake))
    assert fake.devices == []
    assert "No Perific devices" in caplog.text
