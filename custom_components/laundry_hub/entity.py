"""Entity helpers for Laundry Hub."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import LaundryHubCoordinator
from .provider import Machine, Snapshot, Venue


class LaundryHubEntity(CoordinatorEntity[LaundryHubCoordinator]):
    """Base entity wired to the coordinator and the config entry."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: LaundryHubCoordinator) -> None:
        """Store the coordinator and entry id."""
        super().__init__(coordinator)
        self.entry_id = coordinator.entry.entry_id

    @property
    def snapshot(self) -> Snapshot:
        """Return the latest snapshot."""
        return self.coordinator.data

    @property
    def extra_state_attributes_common(self) -> dict[str, Any]:
        """Return attributes shared by every entity of this account."""
        return {
            "entry_id": self.entry_id,
            "provider": self.coordinator.provider.provider_id,
            "provider_name": self.coordinator.provider.display_name,
            "account": self.coordinator.entry.title,
        }


class VenueEntity(LaundryHubEntity):
    """Entity belonging to one laundry room."""

    def __init__(self, coordinator: LaundryHubCoordinator, venue: Venue) -> None:
        """Store the venue."""
        super().__init__(coordinator)
        self.venue = venue
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{self.entry_id}_{venue.id}")},
            name=venue.name,
            manufacturer=self.coordinator.provider.display_name,
            model="Laundry room",
            configuration_url=coordinator.provider.config.get("base_url") or None,
        )

    @property
    def venue_available(self) -> bool:
        """Return whether the venue is still present in the snapshot."""
        return self.snapshot.venue(self.venue.id) is not None

    def refresh_venue(self) -> None:
        """Pick up renamed venues after a reload."""
        updated = self.snapshot.venue(self.venue.id)
        if updated is not None:
            self.venue = updated


class MachineEntity(LaundryHubEntity):
    """Entity belonging to one machine."""

    def __init__(self, coordinator: LaundryHubCoordinator, venue: Venue, machine_id: str) -> None:
        """Store venue and machine id (state is read from the snapshot)."""
        super().__init__(coordinator)
        self.venue = venue
        self.machine_id = machine_id
        machine = self.machine
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{self.entry_id}_{venue.id}_{machine_id}")},
            name=machine.name if machine else machine_id,
            manufacturer=coordinator.provider.display_name,
            model=machine.kind.value if machine else "Machine",
            suggested_area=venue.name,
            configuration_url=coordinator.provider.config.get("base_url") or None,
        )

    @property
    def machine(self) -> Machine | None:
        """Return the latest state of this machine."""
        return self.snapshot.machine(self.machine_id)

    @property
    def available(self) -> bool:
        """Return False when the machine disappeared from the provider."""
        return super().available and self.machine is not None
