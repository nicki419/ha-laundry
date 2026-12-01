"""Set up the Laundry Hub integration."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_create_clientsession, async_get_clientsession

from .calendar_feed import async_remove_calendar, async_setup_calendar, async_unload_calendar
from .const import (
    CONF_CALENDAR_TOKEN,
    CONF_CREDENTIALS,
    CONF_NAME,
    CONF_PROVIDER,
    CONF_VENUES,
    DOMAIN,
    PLATFORMS,
)
from .coordinator import LaundryHubCoordinator
from .frontend import async_register_frontend
from .provider import (
    LaundryAuthError,
    LaundryConnectionError,
    LaundryError,
    LaundryProvider,
    create_provider,
    get_provider_class,
)
from .services import async_register_services, async_unregister_services

_LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class LaundryHubRuntime:
    """Objects kept for the lifetime of a config entry."""

    provider: LaundryProvider
    coordinator: LaundryHubCoordinator
    venues: tuple[str, ...]


type LaundryHubConfigEntry = ConfigEntry[LaundryHubRuntime]


async def async_setup_entry(hass: HomeAssistant, entry: LaundryHubConfigEntry) -> bool:
    """Set up one provider account from a config entry."""
    feed = await async_setup_calendar(hass, entry)
    provider_id = entry.data[CONF_PROVIDER]
    credentials = dict(entry.data.get(CONF_CREDENTIALS, {}))

    try:
        provider_class = get_provider_class(provider_id)
    except LaundryError as err:
        raise ConfigEntryNotReady(f"Provider {provider_id} unavailable: {err}") from err

    provider = create_provider(
        provider_id,
        credentials,
        session=(
            async_create_clientsession(hass)
            if provider_class.requires_private_http_session
            else async_get_clientsession(hass)
        ),
        options={key: value for key, value in entry.options.items() if key != CONF_CALENDAR_TOKEN},
        package=__package__ or "custom_components.laundry_hub",
    )

    try:
        await provider.async_connect()
    except LaundryAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except LaundryConnectionError as err:
        raise ConfigEntryNotReady(str(err)) from err
    except LaundryError as err:
        raise ConfigEntryNotReady(str(err)) from err

    coordinator = LaundryHubCoordinator(hass, entry, provider, feed)
    try:
        await coordinator.async_config_entry_first_refresh()
    except (ConfigEntryAuthFailed, ConfigEntryNotReady):
        raise
    except Exception as err:
        raise ConfigEntryNotReady(f"{entry.title}: {err}") from err

    if CONF_VENUES in entry.options:
        venues = tuple(entry.options[CONF_VENUES])
    else:
        venues = tuple(venue.id for venue in coordinator.data.venues)
    # Older flows used the login as the default visible title. Keep custom titles.
    if (
        (username := credentials.get("username"))
        and entry.title == username
        and (
            venue := next((venue for venue in coordinator.data.venues if venue.id in venues), None)
        )
    ):
        data = dict(entry.data)
        if data.get(CONF_NAME) == username:
            data[CONF_NAME] = venue.name
        hass.config_entries.async_update_entry(entry, title=venue.name, data=data)
    entry.runtime_data = LaundryHubRuntime(
        provider=provider, coordinator=coordinator, venues=venues
    )

    await hass.config_entries.async_forward_entry_setups(
        entry, [Platform(platform) for platform in PLATFORMS]
    )
    await async_register_frontend(hass)
    await async_register_services(hass)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: LaundryHubConfigEntry) -> bool:
    """Unload a config entry and release the provider."""
    unloaded = await hass.config_entries.async_unload_platforms(
        entry, [Platform(platform) for platform in PLATFORMS]
    )
    if unloaded:
        async_unload_calendar(hass, entry)
        runtime: LaundryHubRuntime | None = getattr(entry, "runtime_data", None)
        if runtime is not None:
            await runtime.provider.async_close()
        if not hass.config_entries.async_loaded_entries(DOMAIN):
            async_unregister_services(hass)
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: LaundryHubConfigEntry) -> None:
    """Remove the saved calendar when the config entry is deleted."""
    await async_remove_calendar(hass, entry)


async def async_reload_entry(hass: HomeAssistant, entry: LaundryHubConfigEntry) -> None:
    """Reload a config entry after an options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def _async_update_listener(hass: HomeAssistant, entry: LaundryHubConfigEntry) -> None:
    """Reload the entry when its options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate older config entries to the current schema."""
    if entry.version > 1:
        _LOGGER.error("Cannot migrate %s from version %s", entry.title, entry.version)
        return False
    return True
