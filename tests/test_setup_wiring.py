"""The energy import runs once after setup and then at :10 past every hour."""
from unittest.mock import MagicMock, patch

import perific_integration as integration


def _start():
    hass, entry, hub = MagicMock(), MagicMock(), MagicMock()
    with patch.object(integration, "async_track_time_change") as track:
        importer = integration.start_energy_statistics(hass, entry, hub, [MagicMock()])
    return hass, entry, importer, track


def _close_coroutines(entry):
    for call in entry.async_create_background_task.call_args_list:
        call.args[1].close()  # coroutines handed to the task; not run here


def test_first_run_starts_in_background():
    hass, entry, _, _ = _start()
    entry.async_create_background_task.assert_called_once()
    args = entry.async_create_background_task.call_args.args
    assert args[0] is hass and args[2] == "perific_energy_statistics"
    _close_coroutines(entry)


def test_hourly_run_at_ten_past_and_stopped_on_unload():
    hass, entry, _, track = _start()
    track.assert_called_once()
    assert track.call_args.args[0] is hass
    assert track.call_args.kwargs == {"minute": 10, "second": 0}
    entry.async_on_unload.assert_called_once_with(track.return_value)
    _close_coroutines(entry)


def test_hourly_run_is_an_entry_task():
    hass, entry, _, track = _start()
    callback = track.call_args.args[1]
    callback("2026-11-29T19:10:00")
    assert entry.async_create_background_task.call_count == 2
    _close_coroutines(entry)


def test_scan_marks_are_stored_per_config_entry():
    hass, entry, hub = MagicMock(), MagicMock(), MagicMock()
    entry.entry_id = "abc123"
    with patch.object(integration, "async_track_time_change"), \
         patch.object(integration, "Store") as store_cls:
        importer = integration.start_energy_statistics(hass, entry, hub, [MagicMock()])
    store_cls.assert_called_once_with(hass, 1, "perific.energy_statistics.abc123")
    assert importer._store is store_cls.return_value
    _close_coroutines(entry)


def test_importer_gets_the_calibration_options():
    from types import MappingProxyType

    hass, entry, hub = MagicMock(), MagicMock(), MagicMock()
    entry.options = MappingProxyType({"calibration": {"7": {"scale": 1.1, "offset": 0.5}}})
    with patch.object(integration, "async_track_time_change"):
        importer = integration.start_energy_statistics(hass, entry, hub, [MagicMock()])
    assert importer._calibration == {"7": {"scale": 1.1, "offset": 0.5}}
    _close_coroutines(entry)
