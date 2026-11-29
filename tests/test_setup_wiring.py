"""The energy import runs once after setup and then every hour."""
from datetime import timedelta
from unittest.mock import MagicMock, patch

import perific_integration as integration


def test_start_energy_statistics_schedules_runs():
    hass, entry, hub = MagicMock(), MagicMock(), MagicMock()
    devices = [MagicMock()]
    with patch.object(integration, "async_track_time_interval") as track:
        importer = integration.start_energy_statistics(hass, entry, hub, devices)

    entry.async_create_background_task.assert_called_once()
    args = entry.async_create_background_task.call_args.args
    assert args[0] is hass and args[2] == "perific_energy_statistics"
    args[1].close()  # the coroutine handed to the task; not run in this test

    track.assert_called_once()
    assert track.call_args.args[0] is hass
    assert track.call_args.args[1] == importer.async_run
    assert track.call_args.args[2] == timedelta(hours=1)
    entry.async_on_unload.assert_called_once_with(track.return_value)
