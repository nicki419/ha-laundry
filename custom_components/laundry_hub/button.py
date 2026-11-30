"""Button platform for Laundry Hub."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import LaundryHubCoordinator
from .entity import MachineEntity, VenueEntity
from .provider import Venue

BOOK_BUTTON = ButtonEntityDescription(
    key="book",
    translation_key="book",
    icon="mdi:calendar-plus",
)


class LaundryBookButton(MachineEntity, ButtonEntity):
    """Book the next available slot on this machine."""

    entity_description = BOOK_BUTTON

    def __init__(self, coordinator: LaundryHubCoordinator, venue: Venue, machine_id: str) -> None:
        """Bind the button to a machine."""
        super().__init__(coordinator, venue, machine_id)
        self._attr_unique_id = f"{self.entry_id}_{venue.id}_{machine_id}_book"

    async def async_press(self) -> None:
        """Create the booking."""
        await self.coordinator.async_book(self.machine_id, venue_id=self.venue.id)


class LaundryRefreshButton(VenueEntity, ButtonEntity):
    """Force an immediate poll of the provider."""

    _attr_translation_key = "refresh"
    _attr_icon = "mdi:refresh"

    def __init__(self, coordinator: LaundryHubCoordinator, venue: Venue) -> None:
        """Bind the button to a venue."""
        super().__init__(coordinator, venue)
        self._attr_unique_id = f"{self.entry_id}_{venue.id}_refresh"

    async def async_press(self) -> None:
        """Request a refresh."""
        await self.coordinator.async_request_refresh()


class LaundryCancelButton(VenueEntity, ButtonEntity):
    """Cancel the next (or currently active) reservation."""

    _attr_translation_key = "cancel_next_booking"
    _attr_icon = "mdi:calendar-remove"

    def __init__(self, coordinator: LaundryHubCoordinator, venue: Venue) -> None:
        """Bind the button to a venue."""
        super().__init__(coordinator, venue)
        self._attr_unique_id = f"{self.entry_id}_{venue.id}_cancel_next_booking"

    @property
    def available(self) -> bool:
        """Only usable when there is a cancellable booking."""
        reservation = self._target()
        return super().available and reservation is not None and reservation.can_cancel

    def _target(self):
        """Return the reservation this button would cancel."""
        now = self.coordinator.data.fetched_at
        candidates = [
            r
            for r in self.coordinator.data.reservations_for(self.venue.id)
            if r.can_cancel and not r.is_past(now)
        ]
        return min(candidates, key=lambda r: r.start) if candidates else None

    async def async_press(self) -> None:
        """Cancel the reservation."""
        reservation = self._target()
        if reservation is None:
            raise HomeAssistantError("No cancellable booking for this laundry room")
        await self.coordinator.async_cancel(reservation.id, venue_id=self.venue.id)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create buttons based on the provider's capabilities."""
    runtime = entry.runtime_data
    coordinator = runtime.coordinator
    capabilities = coordinator.capabilities
    entities: list[ButtonEntity] = []
    for venue in coordinator.data.venues:
        if venue.id not in runtime.venues:
            continue
        entities.append(LaundryRefreshButton(coordinator, venue))
        if capabilities.get("cancellation"):
            entities.append(LaundryCancelButton(coordinator, venue))
        if capabilities.get("booking"):
            entities.extend(
                LaundryBookButton(coordinator, venue, machine.id)
                for machine in coordinator.data.machines_for(venue.id)
                if machine.bookable
            )
    async_add_entities(entities)
