"""Data update coordinator for Laundry Hub."""

from __future__ import annotations

import logging
from dataclasses import fields
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .calendar_feed import CalendarFeed
from .const import (
    CONF_NOTIFY_ON_AVAILABLE,
    CONF_NOTIFY_ON_BOOKING,
    CONF_NOTIFY_ON_FINISH,
    CONF_NOTIFY_TARGET,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    EVENT_BOOKING_CANCELLED,
    EVENT_BOOKING_CREATED,
    EVENT_CYCLE_FINISHED,
    EVENT_MACHINE_FREE,
    EVENT_STATE_CHANGED,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)
from .notifications import async_send_notification
from .provider import (
    LaundryAuthError,
    LaundryBookingError,
    LaundryCapabilityError,
    LaundryConnectionError,
    LaundryError,
    LaundryNotFoundError,
    LaundryProvider,
    MachineState,
    Reservation,
    Snapshot,
)

_LOGGER = logging.getLogger(__name__)


def dataclass_flags(instance: Any) -> dict[str, bool]:
    """Return a slots/hash-safe dict of every bool field on a dataclass."""
    return {field.name: bool(getattr(instance, field.name)) for field in fields(instance)}


class LaundryHubCoordinator(DataUpdateCoordinator[Snapshot]):
    """Poll one provider and announce meaningful transitions."""

    config_entry: ConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, provider: LaundryProvider, feed: CalendarFeed
    ) -> None:
        """Create the coordinator for a config entry."""
        interval = int(entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
        interval = max(MIN_SCAN_INTERVAL, min(MAX_SCAN_INTERVAL, interval))
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}:{entry.title}",
            update_interval=timedelta(seconds=interval),
            config_entry=entry,
        )
        self.provider = provider
        self._calendar_feed = feed
        self.entry = entry
        self._previous_states: dict[str, MachineState] = {}
        self._announced_reservations: set[str] = set()

    # -- polling ---------------------------------------------------------
    async def async_config_entry_first_refresh(self) -> None:
        """Require a successful snapshot before setup can forward the entity platforms."""
        await super().async_config_entry_first_refresh()
        if not self.last_update_success or self.data is None:
            raise ConfigEntryNotReady(f"{self.entry.title}: no initial laundry snapshot")

    async def _async_update_data(self) -> Snapshot:
        """Raise update errors so HA retries setup or keeps the last good data."""
        try:
            snapshot = await self.provider.async_fetch_snapshot()
        except LaundryAuthError as err:
            # One transparent re-login, then surface a reauth flow.
            try:
                await self.provider.async_connect()
                snapshot = await self.provider.async_fetch_snapshot()
            except LaundryAuthError as retry_err:
                raise ConfigEntryAuthFailed(str(retry_err)) from retry_err
            except LaundryError as retry_err:
                raise UpdateFailed(f"{self.entry.title}: {retry_err}") from retry_err
            else:
                _LOGGER.debug(
                    "Session for %s refreshed after auth error: %s", self.entry.title, err
                )
        except LaundryConnectionError as err:
            raise UpdateFailed(f"{self.entry.title}: {err}") from err
        except LaundryError as err:
            raise UpdateFailed(f"{self.entry.title}: {err}") from err

        await self._calendar_feed.async_update(snapshot, dt_util.utcnow())
        self._process_transitions(snapshot)
        return snapshot

    # -- transitions + notifications -------------------------------------
    @callback
    def _process_transitions(self, snapshot: Snapshot) -> None:
        """Fire events and notifications for machine state changes."""
        for machine in snapshot.machines:
            previous = self._previous_states.get(machine.id)
            if previous is machine.state:
                continue
            self._previous_states[machine.id] = machine.state
            if previous is None:
                continue
            self.hass.bus.async_fire(
                EVENT_STATE_CHANGED,
                {
                    "entry_id": self.entry.entry_id,
                    "venue_id": machine.venue_id,
                    "machine_id": machine.id,
                    "machine": machine.name,
                    "previous": previous.value,
                    "state": machine.state.value,
                },
            )
            if previous is MachineState.RUNNING and machine.state is MachineState.FINISHED:
                self.hass.async_create_task(
                    self._notify(
                        EVENT_CYCLE_FINISHED,
                        f"{machine.name} has finished",
                        f"{machine.name} in {self._venue_name(snapshot, machine.venue_id)} is done. "
                        "Empty it so the next person can use it.",
                    )
                )
            elif machine.state is MachineState.AVAILABLE and previous in (
                MachineState.RUNNING,
                MachineState.FINISHED,
                MachineState.RESERVED,
            ):
                self.hass.async_create_task(
                    self._notify(
                        EVENT_MACHINE_FREE,
                        f"{machine.name} is free",
                        f"{machine.name} in {self._venue_name(snapshot, machine.venue_id)} "
                        "is available now.",
                    )
                )

        upcoming_cutoff = snapshot.fetched_at + timedelta(minutes=15)
        for reservation in snapshot.reservations:
            if reservation.id in self._announced_reservations:
                continue
            if not (snapshot.fetched_at <= reservation.start <= upcoming_cutoff):
                continue
            self._announced_reservations.add(reservation.id)
            self.hass.async_create_task(
                self._notify(
                    EVENT_MACHINE_FREE,
                    "Booking starting soon",
                    f"Your booking for {reservation.machine_name or 'a machine'} starts at "
                    f"{reservation.start.astimezone():%H:%M}.",
                )
            )

    @staticmethod
    def _venue_name(snapshot: Snapshot, venue_id: str) -> str:
        """Return the display name of a venue."""
        venue = snapshot.venue(venue_id)
        return venue.name if venue else venue_id

    async def _notify(self, event: str, title: str, message: str) -> None:
        """Deliver one notification if the user opted in."""
        options = self.entry.options
        enabled = {
            EVENT_CYCLE_FINISHED: options.get(CONF_NOTIFY_ON_FINISH, True),
            EVENT_MACHINE_FREE: options.get(CONF_NOTIFY_ON_AVAILABLE, False),
            EVENT_BOOKING_CREATED: options.get(CONF_NOTIFY_ON_BOOKING, True),
        }.get(event, True)
        if not enabled:
            return
        await async_send_notification(
            self.hass,
            title=title,
            message=message,
            target=options.get(CONF_NOTIFY_TARGET) or None,
            notification_id=f"{DOMAIN}_{event}_{abs(hash(message)) % 100000}",
        )

    # -- operations ------------------------------------------------------
    async def async_book(
        self,
        machine_id: str,
        *,
        venue_id: str | None = None,
        start: datetime | None = None,
        duration: timedelta | None = None,
    ) -> Reservation:
        """Book a machine and refresh immediately."""
        try:
            reservation = await self.provider.async_book(
                machine_id, venue_id=venue_id, start=start, duration=duration
            )
        except LaundryCapabilityError as err:
            raise HomeAssistantError(str(err)) from err
        except LaundryNotFoundError as err:
            raise HomeAssistantError(str(err)) from err
        except LaundryBookingError as err:
            raise HomeAssistantError(str(err)) from err
        except LaundryAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except LaundryConnectionError as err:
            raise HomeAssistantError(str(err)) from err

        self.hass.bus.async_fire(
            EVENT_BOOKING_CREATED,
            {
                "entry_id": self.entry.entry_id,
                "venue_id": reservation.venue_id,
                "machine_id": reservation.machine_id,
                "reservation_id": reservation.id,
                "start": reservation.start.isoformat(),
                "end": reservation.end.isoformat(),
            },
        )
        await self.async_request_refresh()
        return reservation

    async def async_cancel(self, reservation_id: str, *, venue_id: str | None = None) -> None:
        """Cancel a reservation and refresh immediately."""
        try:
            await self.provider.async_cancel(reservation_id, venue_id=venue_id)
        except LaundryCapabilityError as err:
            raise HomeAssistantError(str(err)) from err
        except (LaundryBookingError, LaundryNotFoundError) as err:
            raise HomeAssistantError(str(err)) from err
        except LaundryAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except LaundryConnectionError as err:
            raise HomeAssistantError(str(err)) from err

        self.hass.bus.async_fire(
            EVENT_BOOKING_CANCELLED,
            {
                "entry_id": self.entry.entry_id,
                "reservation_id": reservation_id,
                "venue_id": venue_id,
            },
        )
        await self.async_request_refresh()

    # -- convenience -----------------------------------------------------
    @property
    def capabilities(self) -> dict[str, bool]:
        """Return the provider capability flags as a plain dict."""
        return {
            **dataclass_flags(self.provider.capabilities),
            "history_prices": bool(self.data and self.data.history_prices),
        }

    def machine(self, machine_id: str):
        """Return a machine from the latest snapshot."""
        return self.data.machine(machine_id) if self.data else None

    def reservations(self) -> tuple[Reservation, ...]:
        """Return the latest reservations."""
        return self.data.reservations if self.data else ()
