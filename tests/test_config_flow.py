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

    class Coordinator:
        devices = []
        data = []
        last_update_success = True

    entry.runtime_data = Coordinator()
    result = await async_get_config_entry_diagnostics(hass, entry)
    text = str(result)
    assert "secret" not in text and "me@example.se" not in text
    assert result["entry"]["data"][CONF_PASSWORD] == "**REDACTED**"
