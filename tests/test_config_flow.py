"""Config flow and options flow tests."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from fake_provider import FakeProvider
from homeassistant import config_entries, data_entry_flow
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.laundry_hub.const import (
    CONF_CREDENTIALS,
    CONF_PROVIDER,
    CONF_VENUES,
    DOMAIN,
)
from custom_components.laundry_hub.provider import LaundryAuthError, LaundryConnectionError

FLOW_MODULE = "custom_components.laundry_hub.config_flow"
CREDENTIALS = {
    "base_url": "https://laundry.example.com",
    "username": "nick",
    "password": "secret",
}


async def _start(hass: HomeAssistant) -> str:
    """Start the user flow and return its id."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is data_entry_flow.FlowResultType.FORM
    assert result["step_id"] == "user"
    return result["flow_id"]


async def test_user_step_lists_providers(hass: HomeAssistant) -> None:
    """The first step offers the installed providers."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    schema = result["data_schema"].schema
    selector = next(iter(schema.values()))
    values = [option["value"] for option in selector.config["options"]]
    assert {"kombine_flex", "rco_vision"} <= set(values)


async def test_full_flow_creates_entry(hass: HomeAssistant) -> None:
    """Provider -> credentials -> venues creates a config entry."""
    flow_id = await _start(hass)

    result = await hass.config_entries.flow.async_configure(
        flow_id, user_input={CONF_PROVIDER: "rco_vision"}
    )
    assert result["step_id"] == "credentials"
    credential_keys = set(result["data_schema"].schema)
    assert {"base_url", "username", "password"} <= set(credential_keys)

    with patch(f"{FLOW_MODULE}._async_build_provider", return_value=FakeProvider(CREDENTIALS)):
        result = await hass.config_entries.flow.async_configure(flow_id, user_input=CREDENTIALS)
    assert result["step_id"] == "venues"
    assert result["data_schema"] is not None

    result = await hass.config_entries.flow.async_configure(
        flow_id,
        user_input={"name": "Home laundry", CONF_VENUES: ["nordre_alle_12"]},
    )
    assert result["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY
    assert result["title"] == "Home laundry"
    assert result["data"][CONF_PROVIDER] == "rco_vision"
    assert result["data"][CONF_CREDENTIALS]["username"] == "nick"
    assert result["options"][CONF_VENUES] == ["nordre_alle_12"]


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (LaundryAuthError("nope"), "invalid_auth"),
        (LaundryConnectionError("down"), "cannot_connect"),
    ],
)
async def test_credentials_errors_are_reported(
    hass: HomeAssistant, error: Exception, expected: str
) -> None:
    """Login and connection failures show the right error key."""
    flow_id = await _start(hass)
    await hass.config_entries.flow.async_configure(
        flow_id, user_input={CONF_PROVIDER: "rco_vision"}
    )

    failing = FakeProvider(CREDENTIALS)
    failing.fail_connect = error
    with patch(f"{FLOW_MODULE}._async_build_provider", side_effect=error):
        result = await hass.config_entries.flow.async_configure(flow_id, user_input=CREDENTIALS)
    assert result["step_id"] == "credentials"
    assert result["errors"] == {"base": expected}


async def test_snapshot_failure_is_cannot_connect(hass: HomeAssistant) -> None:
    """A provider that logs in but cannot read data is a connection problem."""
    flow_id = await _start(hass)
    await hass.config_entries.flow.async_configure(
        flow_id, user_input={CONF_PROVIDER: "rco_vision"}
    )
    broken = FakeProvider(CREDENTIALS)
    broken.fail_fetch = LaundryConnectionError("boom")
    with patch(f"{FLOW_MODULE}._async_build_provider", return_value=broken):
        result = await hass.config_entries.flow.async_configure(flow_id, user_input=CREDENTIALS)
    assert result["errors"] == {"base": "cannot_connect"}


async def test_duplicate_account_is_aborted(hass: HomeAssistant) -> None:
    """The same provider account cannot be added twice."""
    first = await _start(hass)
    await hass.config_entries.flow.async_configure(first, user_input={CONF_PROVIDER: "rco_vision"})
    with patch(f"{FLOW_MODULE}._async_build_provider", return_value=FakeProvider(CREDENTIALS)):
        await hass.config_entries.flow.async_configure(first, user_input=CREDENTIALS)
        await hass.config_entries.flow.async_configure(
            first, user_input={"name": "A", CONF_VENUES: ["nordre_alle_12"]}
        )

    second = await _start(hass)
    await hass.config_entries.flow.async_configure(second, user_input={CONF_PROVIDER: "rco_vision"})
    with patch(f"{FLOW_MODULE}._async_build_provider", return_value=FakeProvider(CREDENTIALS)):
        result = await hass.config_entries.flow.async_configure(second, user_input=CREDENTIALS)
    assert result["type"] is data_entry_flow.FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth_updates_credentials(hass: HomeAssistant) -> None:
    """Reauth replaces the stored credentials and reloads the entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Laundry",
        data={CONF_PROVIDER: "rco_vision", CONF_CREDENTIALS: CREDENTIALS},
        options={},
        unique_id="rco_vision_nick",
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_REAUTH,
            "entry_id": entry.entry_id,
            "title": entry.title,
        },
        data=entry.data,
    )
    assert result["step_id"] == "reauth_confirm"

    with (
        patch(f"{FLOW_MODULE}._async_build_provider", return_value=FakeProvider(CREDENTIALS)),
        patch.object(hass.config_entries, "async_reload") as reload_mock,
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input={"username": "nick", "password": "new"}
        )
    assert result["type"] is data_entry_flow.FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_CREDENTIALS]["password"] == "new"
    reload_mock.assert_awaited_once()
