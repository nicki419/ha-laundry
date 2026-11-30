"""Calendar platform for Laundry Hub reservations."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import LaundryHubCoordinator
from .entity import VenueEntity
from .provider import Venue


class LaundryVenueCalendar(VenueEntity, CalendarEntity):
    """Show the user's reservations for one laundry room."""

    _attr_translation_key = "bookings"
    _attr_icon = "mdi:calendar-clock"

    def __init__(self, coordinator: LaundryHubCoordinator, venue: Venue) -> None:
        """Bind the calendar to a venue."""
        super().__init__(coordinator, venue)
        self._attr_unique_id = f"{self.entry_id}_{venue.id}_calendar"

    @property
    def event(self) -> CalendarEvent | None:
        """Return the event happening now, if any."""
        now = self.coordinator.data.fetched_at
        for reservation in self.coordinator.data.reservations_for(self.venue.id):
            if reservation.start <= now < reservation.end:
                return self._to_event(reservation)
        return None

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        """Return reservations overlapping the requested window."""
        events: list[CalendarEvent] = []
        for reservation in self.coordinator.data.reservations_for(self.venue.id):
            if reservation.end < start_date or reservation.start > end_date:
                continue
            events.append(self._to_event(reservation))
        return events

    def _to_event(self, reservation) -> CalendarEvent:
        """Convert one reservation into a Home Assistant calendar event."""
        return CalendarEvent(
            summary=f"{reservation.machine_name or 'Laundry'} — {self.venue.name}",
            start=reservation.start,
            end=reservation.end,
            description=(
                f"Booked via {self.coordinator.provider.display_name}. "
                f"Reservation id: {reservation.id}"
            ),
            uid=f"{DOMAIN}-{self.entry_id}-{reservation.id}",
            location=self.venue.address or self.venue.name,
        )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create one calendar per selected venue."""
    runtime = entry.runtime_data
    coordinator = runtime.coordinator
    if not coordinator.capabilities.get("reservations_included_in_snapshot"):
        return
    async_add_entities(
        LaundryVenueCalendar(coordinator, venue)
        for venue in coordinator.data.venues
        if venue.id in runtime.venues
    )
