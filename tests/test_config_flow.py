"""Setup dialog, re-authentication, setup errors and diagnostics (HA test harness)."""
from unittest.mock import patch

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

import custom_components.perific.hub  # noqa: F401  (so patch() can resolve it)

DOMAIN = "perific"
LOGIN = "custom_components.perific.hub.Hub.async_login"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(recorder_mock, enable_custom_integrations):
    # perific depends on the recorder (energy statistics).
    yield


async def _start(hass):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


async def test_user_flow_creates_entry_with_account_as_unique_id(hass):
    with patch(LOGIN, return_value=None), patch(
        "custom_components.perific.async_setup_entry", return_value=True
    ):
        result = await _start(hass)
        assert result["type"] is FlowResultType.FORM
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_USERNAME: " Me@Example.se ", CONF_PASSWORD: "pw"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "me@example.se"
    assert result["data"] == {CONF_USERNAME: "Me@Example.se", CONF_PASSWORD: "pw"}


@pytest.mark.parametrize(
    ("error", "reason"),
    [("InvalidAuth", "invalid_auth"), ("CannotConnect", "cannot_connect"),
     ("RuntimeError", "unknown")],
)
async def test_user_flow_errors(hass, error, reason):
    from custom_components.perific import hub

    exc = getattr(hub, error, None) or RuntimeError
    with patch(LOGIN, side_effect=exc("x")):
        result = await _start(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_USERNAME: "me@example.se", CONF_PASSWORD: "pw"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": reason}


async def test_same_account_cannot_be_added_twice(hass):
    MockConfigEntry(domain=DOMAIN, unique_id="me@example.se",
                    data={CONF_USERNAME: "me@example.se", CONF_PASSWORD: "pw"}).add_to_hass(hass)
    with patch(LOGIN, return_value=None):
        result = await _start(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_USERNAME: "ME@example.se", CONF_PASSWORD: "pw"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth_updates_password(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="me@example.se",
                            data={CONF_USERNAME: "me@example.se", CONF_PASSWORD: "old"})
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    with patch(LOGIN, return_value=None), patch(
        "custom_components.perific.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: "new"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "new"


async def test_setup_with_wrong_password_starts_reauth(hass):
    from custom_components.perific.hub import InvalidAuth

    entry = MockConfigEntry(domain=DOMAIN, unique_id="me@example.se",
                            data={CONF_USERNAME: "me@example.se", CONF_PASSWORD: "bad"})
    entry.add_to_hass(hass)
    with patch(LOGIN, side_effect=InvalidAuth("x")):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert any(f["context"]["source"] == config_entries.SOURCE_REAUTH for f in flows)


async def test_setup_when_cloud_is_down_retries(hass):
    from custom_components.perific.hub import CannotConnect

    entry = MockConfigEntry(domain=DOMAIN, unique_id="me@example.se",
                            data={CONF_USERNAME: "me@example.se", CONF_PASSWORD: "pw"})
    entry.add_to_hass(hass)
    with patch(LOGIN, side_effect=CannotConnect("x")):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_old_entry_gets_unique_id(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id=None,
                            data={CONF_USERNAME: "Me@Example.se", CONF_PASSWORD: "pw"})
    entry.add_to_hass(hass)
    from custom_components.perific.hub import CannotConnect

    with patch(LOGIN, side_effect=CannotConnect("x")):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.unique_id == "me@example.se"


async def test_diagnostics_redact_credentials(hass):
    from custom_components.perific.diagnostics import async_get_config_entry_diagnostics

    entry = MockConfigEntry(domain=DOMAIN, unique_id="me@example.se",
                            data={CONF_USERNAME: "me@example.se", CONF_PASSWORD: "secret"})
    entry.add_to_hass(hass)

    from custom_components.perific.coordinator import Device

    class Coordinator:
        devices = [Device(id=1, name="Dalavägen 99A", type="Phase", system_name="Hemma",
                          user_settings={"owner": "me@example.se"})]
        data = []
        last_update_success = True

    entry.runtime_data = Coordinator()
    result = await async_get_config_entry_diagnostics(hass, entry)
    text = str(result)
    assert "secret" not in text and "me@example.se" not in text
    assert "Dalavägen" not in text and "Hemma" not in text
    assert result["entry"]["data"][CONF_PASSWORD] == "**REDACTED**"


# --- review fixes ---

async def test_user_flow_recovers_after_an_error(hass):
    from custom_components.perific.hub import InvalidAuth

    with patch(LOGIN, side_effect=InvalidAuth("x")):
        result = await _start(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_USERNAME: "me@example.se", CONF_PASSWORD: "bad"}
        )
    assert result["errors"] == {"base": "invalid_auth"}
    with patch(LOGIN, return_value=None), patch(
        "custom_components.perific.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_USERNAME: "me@example.se", CONF_PASSWORD: "good"}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_reauth_wrong_password_shows_error(hass):
    from custom_components.perific.hub import InvalidAuth

    entry = MockConfigEntry(domain=DOMAIN, unique_id="me@example.se",
                            data={CONF_USERNAME: "me@example.se", CONF_PASSWORD: "old"})
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    with patch(LOGIN, side_effect=InvalidAuth("x")):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PASSWORD: "still-wrong"}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_setup_succeeds_and_loads(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="me@example.se",
                            data={CONF_USERNAME: "me@example.se", CONF_PASSWORD: "pw"})
    entry.add_to_hass(hass)
    with patch(LOGIN, return_value=None), patch(
        "custom_components.perific.hub.Hub.fetch_devices", return_value=[]
    ), patch("custom_components.perific.hub.Hub.get_sensor_data", return_value=[]):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


async def test_migration_skips_a_taken_unique_id(hass):
    from custom_components.perific.hub import CannotConnect

    MockConfigEntry(domain=DOMAIN, unique_id="me@example.se",
                    data={CONF_USERNAME: "me@example.se", CONF_PASSWORD: "pw"}).add_to_hass(hass)
    legacy = MockConfigEntry(domain=DOMAIN, unique_id=None,
                             data={CONF_USERNAME: " Me@Example.se", CONF_PASSWORD: "pw"})
    legacy.add_to_hass(hass)
    with patch(LOGIN, side_effect=CannotConnect("x")):
        await hass.config_entries.async_setup(legacy.entry_id)
        await hass.async_block_till_done()
    assert legacy.unique_id is None


async def test_device_list_failure_retries_setup(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="me@example.se",
                            data={CONF_USERNAME: "me@example.se", CONF_PASSWORD: "pw"})
    entry.add_to_hass(hass)
    with patch(LOGIN, return_value=None), patch(
        "custom_components.perific.hub.Hub.fetch_devices", side_effect=RuntimeError("down")
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_password_rejected_while_running_starts_reauth(hass):
    from custom_components.perific.hub import InvalidAuth

    entry = MockConfigEntry(domain=DOMAIN, unique_id="me@example.se",
                            data={CONF_USERNAME: "me@example.se", CONF_PASSWORD: "pw"})
    entry.add_to_hass(hass)
    with patch(LOGIN, return_value=None), patch(
        "custom_components.perific.hub.Hub.fetch_devices", return_value=[]
    ), patch("custom_components.perific.hub.Hub.get_sensor_data", return_value=[]):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    with patch("custom_components.perific.hub.Hub.get_sensor_data", side_effect=InvalidAuth("x")):
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert any(f["context"]["source"] == config_entries.SOURCE_REAUTH for f in flows)


# --- calibration options ---

def _today(days=0):
    from datetime import timedelta

    from homeassistant.util import dt as dt_util

    return (dt_util.now().date() + timedelta(days=days)).isoformat()


def _effektvakt():
    from custom_components.perific.coordinator import Device

    return Device(id=7, name="Effektvakt", type="Phase", item_sub_type="CurrentSensor",
                  creation_time="2025-03-27T15:44:33")




def _entry_with_devices(hass, devices):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="me@example.se",
                            data={CONF_USERNAME: "me@example.se", CONF_PASSWORD: "pw"})
    entry.add_to_hass(hass)

    class Coordinator:
        pass

    coordinator = Coordinator()
    coordinator.devices = devices
    entry.runtime_data = coordinator
    return entry


async def test_calibration_options_for_a_first_generation_device(hass):
    from custom_components.perific.coordinator import Device

    entry = _entry_with_devices(hass, [_effektvakt()])
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "calibrate"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"apply_from": _today(), "scale": 1.077, "offset": 0.677}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["calibration"] == {"7": [{"from": _today(), "scale": 1.077, "offset": 0.677}]}


async def test_no_calibration_for_meter_counter_devices(hass):
    from custom_components.perific.coordinator import Device

    entry = _entry_with_devices(hass, [Device(id=1, name="Lastbalancer", type="Phase",
                                              item_sub_type="EM2One")])
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_calibration"


async def test_no_calibration_for_optical_sensor_devices(hass):
    from custom_components.perific.coordinator import Device

    entry = _entry_with_devices(hass, [Device(id=8, name="Optisk", type="Phase",
                                              item_sub_type="OpticalSensor")])
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_calibration"


async def test_options_flow_when_not_loaded(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="me@example.se",
                            data={CONF_USERNAME: "me@example.se", CONF_PASSWORD: "pw"})
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_loaded"


async def test_only_option_changes_reload_the_entry(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="me@example.se",
                            data={CONF_USERNAME: "me@example.se", CONF_PASSWORD: "pw"})
    entry.add_to_hass(hass)
    with patch(LOGIN, return_value=None), patch(
        "custom_components.perific.hub.Hub.fetch_devices", return_value=[]
    ), patch("custom_components.perific.hub.Hub.get_sensor_data", return_value=[]):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    with patch.object(hass.config_entries, "async_reload") as reload:
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_PASSWORD: "new"})
        await hass.async_block_till_done()
        assert reload.call_count == 0  # e.g. re-authentication: it reloads by itself
        hass.config_entries.async_update_entry(entry, options={"calibration": {"1": {"scale": 1.1, "offset": 0.0}}})
        await hass.async_block_till_done()
        assert reload.call_count == 1


async def test_calibration_picks_a_device_when_there_are_several(hass):
    from custom_components.perific.coordinator import Device

    entry = _entry_with_devices(hass, [
        Device(id=7, name="Effektvakt", type="Phase", item_sub_type="CurrentSensor"),
        Device(id=8, name="Garage", type="Phase", item_sub_type="CurrentSensor",
               creation_time="2024-05-01T08:00:00")])
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"device": "8"})
    assert result["step_id"] == "calibrate"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"apply_from": "2020-01-01", "scale": 1.2, "offset": 0.1})
    # A date before the device's first data means from the beginning.
    assert entry.options["calibration"] == {"8": [{"from": None, "scale": 1.2, "offset": 0.1}]}


@pytest.mark.parametrize(("error", "reason"), [("CannotConnect", "cannot_connect"), ("RuntimeError", "unknown")])
async def test_reauth_other_errors(hass, error, reason):
    from custom_components.perific import hub

    entry = MockConfigEntry(domain=DOMAIN, unique_id="me@example.se",
                            data={CONF_USERNAME: "me@example.se", CONF_PASSWORD: "old"})
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    with patch(LOGIN, side_effect=(getattr(hub, error, None) or RuntimeError)("x")):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_PASSWORD: "new"})
    assert result["errors"] == {"base": reason}


async def test_unexpected_setup_error_fails_setup(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="me@example.se",
                            data={CONF_USERNAME: "me@example.se", CONF_PASSWORD: "pw"})
    entry.add_to_hass(hass)
    with patch(LOGIN, return_value=None), patch(
        "custom_components.perific.PerificCoordinator", side_effect=RuntimeError("bug")
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR


# --- translated exceptions ---

async def test_setup_errors_are_translated(hass):
    from custom_components.perific.hub import CannotConnect

    entry = MockConfigEntry(domain=DOMAIN, unique_id="me@example.se",
                            data={CONF_USERNAME: "me@example.se", CONF_PASSWORD: "pw"})
    entry.add_to_hass(hass)
    with patch(LOGIN, side_effect=CannotConnect("x")):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert entry.error_reason_translation_key == "cannot_connect"


async def test_coordinator_errors_are_translated(hass):
    from types import SimpleNamespace

    from homeassistant.exceptions import ConfigEntryAuthFailed
    from homeassistant.helpers.update_coordinator import UpdateFailed

    from custom_components.perific.coordinator import PerificCoordinator
    from custom_components.perific.hub import InvalidAuth

    async def rejected():
        raise InvalidAuth("x")

    async def down():
        raise RuntimeError("x")

    cases = (
        (PerificCoordinator.update, SimpleNamespace(hub=SimpleNamespace(get_sensor_data=rejected), data=None, _last_success=None, _devices_checked=float("inf")), ConfigEntryAuthFailed, "auth_failed"),
        (PerificCoordinator.update, SimpleNamespace(hub=SimpleNamespace(get_sensor_data=down), data=None, _last_success=None, _devices_checked=float("inf")), UpdateFailed, "cloud_unavailable"),
        (PerificCoordinator.setup, SimpleNamespace(hub=SimpleNamespace(fetch_devices=down), devices=None), UpdateFailed, "devices_unavailable"),
    )
    for method, fake, error, key in cases:
        try:
            await method(fake)
        except error as err:
            assert err.translation_domain == DOMAIN and err.translation_key == key, key
        else:
            raise AssertionError(f"expected {error.__name__}")


def test_every_exception_key_is_translated():
    import json
    import os

    root = os.path.join(os.path.dirname(__file__), "..")
    with open(os.path.join(root, "translations", "en.json")) as f:
        exceptions = json.load(f)["exceptions"]
    for key in ("auth_failed", "cannot_connect", "cloud_unavailable", "devices_unavailable"):
        assert exceptions[key]["message"], key


# --- reconfigure ---

def _loaded_entry(hass):
    entry = MockConfigEntry(domain=DOMAIN, unique_id="me@example.se",
                            data={CONF_USERNAME: "me@example.se", CONF_PASSWORD: "old"})
    entry.add_to_hass(hass)
    return entry


async def test_reconfigure_updates_credentials(hass):
    entry = _loaded_entry(hass)
    result = await entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    with patch(LOGIN, return_value=None), patch(
        "custom_components.perific.async_setup_entry", return_value=True
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_USERNAME: "Me@Example.se", CONF_PASSWORD: "new"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {CONF_USERNAME: "Me@Example.se", CONF_PASSWORD: "new"}
    assert entry.title == "Perific Cloud (Me@Example.se)"


async def test_reconfigure_to_another_account_is_refused(hass):
    entry = _loaded_entry(hass)
    result = await entry.start_reconfigure_flow(hass)
    with patch(LOGIN, return_value=None):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_USERNAME: "someone@else.se", CONF_PASSWORD: "pw"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert entry.data[CONF_PASSWORD] == "old"


async def test_reconfigure_wrong_password_shows_error(hass):
    from custom_components.perific.hub import InvalidAuth

    entry = _loaded_entry(hass)
    result = await entry.start_reconfigure_flow(hass)
    with patch(LOGIN, side_effect=InvalidAuth("x")):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_USERNAME: "me@example.se", CONF_PASSWORD: "bad"}
        )
    assert result["errors"] == {"base": "invalid_auth"}



# --- calibration periods (#18) ---

async def _open_calibrate(hass, entry):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    if result["type"] is FlowResultType.MENU:
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"next_step_id": "calibrate"})
    return result


def _with_periods(hass, periods):
    entry = _entry_with_devices(hass, [_effektvakt()])
    hass.config_entries.async_update_entry(entry, options={"calibration": {"7": periods}})
    return entry


async def test_calibration_from_a_date_is_added_as_a_period(hass):
    entry = _with_periods(hass, [{"from": None, "scale": 0.93, "offset": 0.5}])
    result = await _open_calibrate(hass, entry)
    assert result["step_id"] == "calibrate"
    # The form shows the periods so far.
    assert "0.93" in result["description_placeholders"]["periods"]
    await hass.config_entries.options.async_configure(
        result["flow_id"], {"apply_from": "2026-10-01", "scale": 1.0769, "offset": 0.6772})
    assert entry.options["calibration"]["7"] == [
        {"from": None, "scale": 0.93, "offset": 0.5},
        {"from": "2026-10-01", "scale": 1.0769, "offset": 0.6772},
    ]


async def test_same_date_replaces_the_period(hass):
    entry = _with_periods(hass, [{"from": "2026-10-01", "scale": 1.0, "offset": 0.0}])
    result = await _open_calibrate(hass, entry)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {"apply_from": "2026-10-01", "scale": 1.1, "offset": 0.2})
    assert entry.options["calibration"]["7"] == [{"from": "2026-10-01", "scale": 1.1, "offset": 0.2}]


async def test_old_single_calibration_is_kept_as_the_first_period(hass):
    entry = _with_periods(hass, {"scale": 1.077, "offset": 0.677})
    result = await _open_calibrate(hass, entry)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {"apply_from": _today(), "scale": 1.1, "offset": 0.7})
    assert entry.options["calibration"]["7"] == [
        {"from": None, "scale": 1.077, "offset": 0.677},
        {"from": _today(), "scale": 1.1, "offset": 0.7},
    ]


async def test_calibration_cannot_start_in_the_future(hass):
    entry = _entry_with_devices(hass, [_effektvakt()])
    result = await _open_calibrate(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"apply_from": _today(2), "scale": 1.1, "offset": 0.0})
    assert result["errors"] == {"apply_from": "future_date"}


async def test_a_period_can_be_removed(hass):
    entry = _with_periods(hass, [{"from": None, "scale": 0.93, "offset": 0.5},
                                 {"from": "2026-10-01", "scale": 1.0769, "offset": 0.6772}])
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["calibrate", "remove"]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "remove"})
    assert result["step_id"] == "remove"
    await hass.config_entries.options.async_configure(result["flow_id"], {"periods": ["2026-10-01"]})
    assert entry.options["calibration"]["7"] == [{"from": None, "scale": 0.93, "offset": 0.5}]


def test_calibration_translations_are_complete():
    import json
    import os

    with open(os.path.join(os.path.dirname(__file__), "..", "translations", "en.json")) as f:
        options = json.load(f)["options"]
    assert options["step"]["calibrate"]["data"]["apply_from"]
    assert options["step"]["menu"]["menu_options"]["calibrate"]
    assert options["step"]["menu"]["menu_options"]["remove"]
    assert options["step"]["remove"]["data"]["periods"]
    assert options["error"]["future_date"]


async def test_without_a_first_day_the_chosen_date_is_kept(hass):
    from custom_components.perific.coordinator import Device

    entry = _entry_with_devices(hass, [Device(id=7, name="Effektvakt", type="Phase",
                                              item_sub_type="CurrentSensor")])
    result = await _open_calibrate(hass, entry)
    await hass.config_entries.options.async_configure(
        result["flow_id"], {"apply_from": _today(), "scale": 1.1, "offset": 0.0})
    assert entry.options["calibration"]["7"] == [{"from": _today(), "scale": 1.1, "offset": 0.0}]


async def test_an_error_keeps_what_was_entered(hass):
    entry = _entry_with_devices(hass, [_effektvakt()])
    result = await _open_calibrate(hass, entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"apply_from": _today(2), "scale": 1.3, "offset": 0.4})
    defaults = {str(k): (k.description or {}).get("suggested_value") for k in result["data_schema"].schema}
    assert defaults["scale"] == 1.3 and defaults["offset"] == 0.4


def test_every_config_field_has_a_description():
    """quality scale config-flow: each field explains itself (data_description)."""
    import json
    import os

    with open(os.path.join(os.path.dirname(__file__), "..", "translations", "en.json")) as f:
        steps = json.load(f)["config"]["step"]
    for name, step in steps.items():
        for field in step.get("data", {}):
            assert step.get("data_description", {}).get(field), f"{name}.{field}"
