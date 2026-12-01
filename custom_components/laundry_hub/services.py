"""Service handlers for Laundry Hub."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv

from .const import (
    ATTR_MACHINE_ID,
    ATTR_RESERVATION_ID,
    ATTR_VENUE_ID,
    DOMAIN,
    SERVICE_BOOK,
    SERVICE_CANCEL,
    SERVICE_REFRESH,
    SERVICE_SLOTS,
)
from .provider import LaundryCapabilityError, LaundryError
from .provider.base import slugify

_LOGGER = logging.getLogger(__name__)

SERVICE_BOOK_SCHEMA = vol.Schema(
    {
        vol.Optional("entry_id"): cv.string,
        vol.Required(ATTR_MACHINE_ID): cv.string,
        vol.Optional(ATTR_VENUE_ID): cv.string,
        vol.Optional("start"): cv.datetime,
        vol.Optional("duration", default=180): vol.All(vol.Coerce(int), vol.Range(min=1, max=1440)),
    }
)

SERVICE_SLOTS_SCHEMA = vol.Schema(
    {
        vol.Optional("entry_id"): cv.string,
        vol.Required(ATTR_MACHINE_ID): cv.string,
        vol.Optional(ATTR_VENUE_ID): cv.string,
        vol.Required("date"): cv.date,
        vol.Optional("days", default=1): vol.All(int, vol.Range(min=1, max=14)),
    }
)

SERVICE_CANCEL_SCHEMA = vol.Schema(
    {
        vol.Optional("entry_id"): cv.string,
        vol.Required(ATTR_RESERVATION_ID): cv.string,
        vol.Optional(ATTR_VENUE_ID): cv.string,
    }
)

SERVICE_REFRESH_SCHEMA = vol.Schema({vol.Optional("entry_id"): cv.string})


def _runtimes(hass: HomeAssistant) -> list[Any]:
    """Return the runtime data of every loaded config entry."""
    return [
        entry.runtime_data
        for entry in hass.config_entries.async_loaded_entries(DOMAIN)
        if getattr(entry, "runtime_data", None) is not None
    ]


def _find_runtime(
    hass: HomeAssistant,
    entry_id: str | None,
    *,
    machine_id: str | None = None,
    venue_id: str | None = None,
    allow_groups: bool = False,
):
    """Resolve an entry, machine, or uniquely scoped booking group."""
    runtimes = _runtimes(hass)
    if entry_id is not None:
        for entry in hass.config_entries.async_loaded_entries(DOMAIN):
            if entry.entry_id == entry_id:
                return entry.runtime_data
        raise HomeAssistantError(f"No loaded Laundry Hub entry with id {entry_id}")
    if machine_id is not None:
        for runtime in runtimes:
            snapshot = runtime.coordinator.data
            if snapshot and any(
                machine.id == machine_id and (venue_id is None or machine.venue_id == venue_id)
                for machine in snapshot.machines
            ):
                return runtime
        if allow_groups:
            matches = [
                runtime
                for runtime in runtimes
                if runtime.provider.capabilities.booking and (snapshot := runtime.coordinator.data)
                for group in snapshot.availability
                if machine_id.casefold() in (group.name.casefold(), slugify(group.name))
                and (venue_id is None or group.venue_id == venue_id)
            ]
            if len(matches) == 1:
                return matches[0]
            if matches:
                raise HomeAssistantError("Several booking groups match; pass venue_id and entry_id")
        raise HomeAssistantError(f"No loaded Laundry Hub entry knows machine {machine_id}")
    if len(runtimes) == 1:
        return runtimes[0]
    if not runtimes:
        raise HomeAssistantError("Laundry Hub is not set up")
    raise HomeAssistantError("Several Laundry Hub accounts are loaded; pass entry_id")


async def async_register_services(hass: HomeAssistant) -> None:
    """Register the actions exactly once."""

    async def _async_book(call: ServiceCall) -> ServiceResponse:
        machine_id = call.data[ATTR_MACHINE_ID]
        venue_id = call.data.get(ATTR_VENUE_ID)
        runtime = _find_runtime(
            hass,
            call.data.get("entry_id"),
            machine_id=machine_id,
            venue_id=venue_id,
            allow_groups=True,
        )
        start: datetime | None = call.data.get("start")
        duration = timedelta(minutes=call.data.get("duration", 180))
        try:
            reservation = await runtime.coordinator.async_book(
                machine_id, venue_id=venue_id, start=start, duration=duration
            )
        except LaundryCapabilityError as err:
            raise HomeAssistantError(str(err)) from err
        return {
            "reservation_id": reservation.id,
            "venue_id": reservation.venue_id,
            "machine_id": reservation.machine_id,
            "machine": reservation.machine_name,
            "start": reservation.start.isoformat(),
            "end": reservation.end.isoformat(),
            "can_cancel": reservation.can_cancel,
        }

    async def _async_slots(call: ServiceCall) -> ServiceResponse:
        machine_id = call.data[ATTR_MACHINE_ID]
        venue_id = call.data.get(ATTR_VENUE_ID)
        runtime = _find_runtime(
            hass,
            call.data.get("entry_id"),
            machine_id=machine_id,
            venue_id=venue_id,
            allow_groups=True,
        )
        try:
            return await runtime.provider.async_slots(
                machine_id, call.data["date"], call.data["days"], venue_id=venue_id
            )
        except LaundryError as err:
            raise HomeAssistantError(str(err)) from err

    async def _async_cancel(call: ServiceCall) -> None:
        reservation_id = str(call.data[ATTR_RESERVATION_ID])
        runtime = _find_runtime(hass, call.data.get("entry_id"))
        await runtime.coordinator.async_cancel(
            reservation_id, venue_id=call.data.get(ATTR_VENUE_ID)
        )

    async def _async_refresh(call: ServiceCall) -> None:
        entry_id = call.data.get("entry_id")
        runtimes = _runtimes(hass)
        if entry_id:
            await _find_runtime(hass, entry_id).coordinator.async_request_refresh()
            return
        for runtime in runtimes:
            await runtime.coordinator.async_request_refresh()

    if not hass.services.has_service(DOMAIN, SERVICE_BOOK):
        hass.services.async_register(
            DOMAIN,
            SERVICE_BOOK,
            _async_book,
            schema=SERVICE_BOOK_SCHEMA,
            supports_response=SupportsResponse.ONLY,
        )
    if not hass.services.has_service(DOMAIN, SERVICE_SLOTS):
        hass.services.async_register(
            DOMAIN,
            SERVICE_SLOTS,
            _async_slots,
            schema=SERVICE_SLOTS_SCHEMA,
            supports_response=SupportsResponse.ONLY,
        )
    if not hass.services.has_service(DOMAIN, SERVICE_CANCEL):
        hass.services.async_register(
            DOMAIN, SERVICE_CANCEL, _async_cancel, schema=SERVICE_CANCEL_SCHEMA
        )
    if not hass.services.has_service(DOMAIN, SERVICE_REFRESH):
        hass.services.async_register(
            DOMAIN, SERVICE_REFRESH, _async_refresh, schema=SERVICE_REFRESH_SCHEMA
        )


def async_unregister_services(hass: HomeAssistant) -> None:
    """Remove the services when the last entry is unloaded."""
    for service in (SERVICE_BOOK, SERVICE_CANCEL, SERVICE_REFRESH, SERVICE_SLOTS):
        if hass.services.has_service(DOMAIN, service):
            hass.services.async_remove(DOMAIN, service)
