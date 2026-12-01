"""Config and options flows for Laundry Hub.

The credential step is generated from each provider's ``config_fields``
declaration, so a third-party provider plugin gets a working UI without touching
this file.
"""

from __future__ import annotations

import logging
from asyncio import CancelledError
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    CONF_CREDENTIALS,
    CONF_CURRENCY,
    CONF_NAME,
    CONF_NOTIFY_ON_AVAILABLE,
    CONF_NOTIFY_ON_BOOKING,
    CONF_NOTIFY_ON_FINISH,
    CONF_NOTIFY_TARGET,
    CONF_PROVIDER,
    CONF_REQUEST_BUDGET,
    CONF_REQUEST_TIMEOUT,
    CONF_SCAN_INTERVAL,
    CONF_VENUES,
    DEFAULT_CURRENCY,
    DEFAULT_REQUEST_BUDGET,
    DEFAULT_REQUEST_TIMEOUT,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_REQUEST_BUDGET,
    MAX_REQUEST_TIMEOUT,
    MAX_SCAN_INTERVAL,
    MIN_REQUEST_BUDGET,
    MIN_REQUEST_TIMEOUT,
    MIN_SCAN_INTERVAL,
)
from .provider import (
    LaundryAuthError,
    LaundryConnectionError,
    LaundryError,
    LaundryProvider,
    Snapshot,
    get_provider_class,
    provider_choices,
)

_LOGGER = logging.getLogger(__name__)

STEP_USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PROVIDER): selector.SelectSelector(
            selector.SelectSelectorConfig(options=[], mode=selector.SelectSelectorMode.DROPDOWN)
        )
    }
)


async def _async_build_provider(
    hass: Any, provider_id: str, credentials: dict[str, Any], options: dict[str, Any] | None = None
) -> LaundryProvider:
    """Create and connect a provider for validation."""
    cls = get_provider_class(provider_id)
    provider = cls(
        credentials,
        session=None if cls.requires_private_http_session else async_get_clientsession(hass),
        options=options or {},
    )
    try:
        await provider.async_connect()
    except (Exception, CancelledError):
        await provider.async_close()
        raise
    return provider


def _schema_for_provider(provider_id: str, defaults: dict[str, Any] | None = None) -> vol.Schema:
    """Build a voluptuous schema from a provider's declared config fields."""
    defaults = defaults or {}
    cls = get_provider_class(provider_id)
    fields: dict[Any, Any] = {}
    for field in cls.config_fields:
        key = field["key"]
        required = bool(field.get("required", True))
        kind = field.get("type", "text")
        key_field = vol.Required(key) if required else vol.Optional(key)
        if key in defaults:
            key_field = (
                vol.Required(key, default=defaults[key])
                if required
                else vol.Optional(key, default=defaults[key])
            )
        elif not required and "default" in field:
            key_field = vol.Optional(key, default=field["default"])

        if kind == "select":
            options = [str(value) for value, _label in field.get("options", [])]
            fields[key_field] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=options, mode=selector.SelectSelectorMode.DROPDOWN
                )
            )
        elif kind == "password":
            fields[key_field] = selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
            )
        elif kind == "url":
            fields[key_field] = selector.TextSelector(
                selector.TextSelectorConfig(type=selector.TextSelectorType.URL)
            )
        elif kind == "integer":
            fields[key_field] = selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=field.get("min"), max=field.get("max"), mode=selector.NumberSelectorMode.BOX
                )
            )
        elif kind == "boolean":
            fields[key_field] = selector.BooleanSelector()
        else:
            fields[key_field] = selector.TextSelector()
    return vol.Schema(fields)


class LaundryHubConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle adding a laundry provider."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialise the flow state."""
        self._provider_id: str | None = None
        self._credentials: dict[str, Any] = {}
        self._snapshot: Snapshot | None = None

    # -- step 1: provider -------------------------------------------------
    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask which provider to set up."""
        choices = provider_choices()
        if not choices:
            return self.async_abort(reason="no_providers")
        if user_input is not None:
            self._provider_id = user_input[CONF_PROVIDER]
            return await self.async_step_credentials()

        schema = vol.Schema(
            {
                vol.Required(CONF_PROVIDER): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            selector.SelectOptionDict(value=pid, label=label)
                            for pid, label in choices
                        ],
                        mode=selector.SelectSelectorMode.LIST,
                    )
                )
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema)

    # -- step 2: credentials ---------------------------------------------
    async def async_step_credentials(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Collect provider credentials and verify them by logging in."""
        assert self._provider_id is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            provider: LaundryProvider | None = None
            try:
                provider = await _async_build_provider(self.hass, self._provider_id, user_input)
                self._snapshot = await provider.async_fetch_snapshot()
            except LaundryAuthError:
                errors["base"] = "invalid_auth"
            except LaundryConnectionError:
                errors["base"] = "cannot_connect"
            except LaundryError as err:
                _LOGGER.debug("Provider error during setup: %s", err)
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected error setting up %s", self._provider_id)
                errors["base"] = "unknown"
            else:
                self._credentials = dict(user_input)
                account = self._snapshot.account.name or user_input.get("username") or "account"
                await self.async_set_unique_id(f"{self._provider_id}_{account}")
                self._async_abort_entries_match({CONF_PROVIDER: self._provider_id})
                return await self.async_step_venues()
            finally:
                if provider is not None:
                    await provider.async_close()

        return self.async_show_form(
            step_id="credentials",
            data_schema=_schema_for_provider(self._provider_id, user_input),
            errors=errors,
            description_placeholders={
                "provider": get_provider_class(self._provider_id).display_name
            },
        )

    # -- step 3: venues ---------------------------------------------------
    async def async_step_venues(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose which laundry rooms to add."""
        assert self._snapshot is not None
        venues = self._snapshot.venues
        if not venues:
            return self.async_abort(reason="no_venues")
        if user_input is not None:
            selected = user_input.get(CONF_VENUES) or [venue.id for venue in venues]
            name = user_input.get(CONF_NAME)
            if not name or name == self._credentials.get("username"):
                name = next(
                    (venue.name for venue in venues if venue.id in selected), venues[0].name
                )
            return self.async_create_entry(
                title=str(name),
                data={
                    CONF_PROVIDER: self._provider_id,
                    CONF_NAME: name,
                    CONF_CREDENTIALS: self._credentials,
                },
                options={
                    CONF_VENUES: list(selected),
                    CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL,
                    CONF_REQUEST_BUDGET: DEFAULT_REQUEST_BUDGET,
                    CONF_REQUEST_TIMEOUT: DEFAULT_REQUEST_TIMEOUT,
                    CONF_CURRENCY: self._credentials.get("currency") or DEFAULT_CURRENCY,
                },
            )

        schema = vol.Schema(
            {
                vol.Optional(CONF_NAME, default=venues[0].name if len(venues) == 1 else ""): str,
                vol.Optional(
                    CONF_VENUES, default=[venue.id for venue in venues]
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            selector.SelectOptionDict(value=venue.id, label=venue.name)
                            for venue in venues
                        ],
                        multiple=True,
                        mode=selector.SelectSelectorMode.LIST,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="venues", data_schema=schema)

    # -- reauth -----------------------------------------------------------
    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        """Start a reauthentication flow."""
        self._provider_id = entry_data.get(CONF_PROVIDER)
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for fresh credentials after the provider rejected the old ones."""
        assert self._provider_id is not None
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        assert entry is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            credentials = {**entry.data.get(CONF_CREDENTIALS, {}), **user_input}
            provider: LaundryProvider | None = None
            try:
                provider = await _async_build_provider(self.hass, self._provider_id, credentials)
            except LaundryAuthError:
                errors["base"] = "invalid_auth"
            except LaundryError:
                errors["base"] = "cannot_connect"
            else:
                self.hass.config_entries.async_update_entry(
                    entry, data={**entry.data, CONF_CREDENTIALS: credentials}
                )
                await self.hass.config_entries.async_reload(entry.entry_id)
                return self.async_abort(reason="reauth_successful")
            finally:
                if provider is not None:
                    await provider.async_close()

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=_schema_for_provider(
                self._provider_id, entry.data.get(CONF_CREDENTIALS, {})
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> LaundryHubOptionsFlow:
        """Return the options flow for this entry."""
        return LaundryHubOptionsFlow()


class LaundryHubOptionsFlow(OptionsFlow):
    """Tune polling and notifications without re-authenticating."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show and save the options form."""
        entry = self.config_entry
        data = entry.runtime_data
        available = [venue.id for venue in data.coordinator.data.venues] if data else []
        current = entry.options

        if user_input is not None:
            return self.async_create_entry(title="", data={**current, **user_input})

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_VENUES, default=list(current.get(CONF_VENUES) or available)
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[selector.SelectOptionDict(value=v, label=v) for v in available]
                        or [
                            selector.SelectOptionDict(value=v, label=v)
                            for v in current.get(CONF_VENUES, [])
                        ],
                        multiple=True,
                        mode=selector.SelectSelectorMode.LIST,
                    )
                ),
                vol.Optional(
                    CONF_SCAN_INTERVAL,
                    default=current.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=MIN_SCAN_INTERVAL,
                        max=MAX_SCAN_INTERVAL,
                        step=5,
                        unit_of_measurement="s",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(
                    CONF_REQUEST_BUDGET,
                    default=current.get(CONF_REQUEST_BUDGET, DEFAULT_REQUEST_BUDGET),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=MIN_REQUEST_BUDGET,
                        max=MAX_REQUEST_BUDGET,
                        step=1,
                        unit_of_measurement="req/min",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(
                    CONF_REQUEST_TIMEOUT,
                    default=current.get(CONF_REQUEST_TIMEOUT, DEFAULT_REQUEST_TIMEOUT),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=MIN_REQUEST_TIMEOUT,
                        max=MAX_REQUEST_TIMEOUT,
                        step=1,
                        unit_of_measurement="s",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(
                    CONF_CURRENCY, default=current.get(CONF_CURRENCY, DEFAULT_CURRENCY)
                ): str,
                vol.Optional(
                    CONF_NOTIFY_TARGET, default=current.get(CONF_NOTIFY_TARGET, "")
                ): selector.TextSelector(),
                vol.Optional(
                    CONF_NOTIFY_ON_FINISH, default=current.get(CONF_NOTIFY_ON_FINISH, True)
                ): selector.BooleanSelector(),
                vol.Optional(
                    CONF_NOTIFY_ON_AVAILABLE, default=current.get(CONF_NOTIFY_ON_AVAILABLE, False)
                ): selector.BooleanSelector(),
                vol.Optional(
                    CONF_NOTIFY_ON_BOOKING, default=current.get(CONF_NOTIFY_ON_BOOKING, True)
                ): selector.BooleanSelector(),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
