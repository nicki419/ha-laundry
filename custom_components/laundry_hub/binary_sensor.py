"""Binary sensor platform for Laundry Hub."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import LaundryHubCoordinator
from .entity import MachineEntity
from .provider import Machine, MachineState, Venue

MACHINE_BINARY_SENSORS: tuple[BinarySensorEntityDescription, ...] = (
    BinarySensorEntityDescription(
        key="in_use",
        translation_key="in_use",
        device_class=BinarySensorDeviceClass.RUNNING,
        icon="mdi:washing-machine",
    ),
    BinarySensorEntityDescription(
        key="available",
        translation_key="available",
        icon="mdi:check-circle-outline",
    ),
    BinarySensorEntityDescription(
        key="finished",
        translation_key="finished",
        device_class=BinarySensorDeviceClass.OCCUPANCY,
        icon="mdi:tumble-dryer-check",
    ),
    BinarySensorEntityDescription(
        key="needs_attention",
        translation_key="needs_attention",
        device_class=BinarySensorDeviceClass.PROBLEM,
    ),
)


def _is_true(description: str, machine: Machine) -> bool:
    """Evaluate one binary state."""
    if description == "in_use":
        return machine.state is MachineState.RUNNING
    if description == "available":
        return machine.state is MachineState.AVAILABLE
    if description == "finished":
        return machine.state is MachineState.FINISHED
    if description == "needs_attention":
        return machine.state in (MachineState.OUT_OF_ORDER, MachineState.OFFLINE)
    return False


class LaundryMachineBinarySensor(MachineEntity, BinarySensorEntity):
    """A binary sensor describing one machine."""

    entity_description: BinarySensorEntityDescription

    def __init__(
        self,
        coordinator: LaundryHubCoordinator,
        venue: Venue,
        machine_id: str,
        description: BinarySensorEntityDescription,
    ) -> None:
        """Bind the description to the machine."""
        super().__init__(coordinator, venue, machine_id)
        self.entity_description = description
        self._attr_unique_id = f"{self.entry_id}_{venue.id}_{machine_id}_{description.key}"

    @property
    def is_on(self) -> bool | None:
        """Return the described boolean."""
        machine = self.machine
        if machine is None:
            return None
        return _is_true(self.entity_description.key, machine)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose the state string for template users."""
        machine = self.machine
        return {
            "state": machine.state.value if machine else None,
            "raw_status": machine.raw_status if machine else None,
        }


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create binary sensors for the selected venues' machines."""
    runtime = entry.runtime_data
    coordinator = runtime.coordinator
    entities: list[BinarySensorEntity] = []
    for venue in coordinator.data.venues:
        if venue.id not in runtime.venues:
            continue
        for machine in coordinator.data.machines_for(venue.id):
            entities.extend(
                LaundryMachineBinarySensor(coordinator, venue, machine.id, description)
                for description in MACHINE_BINARY_SENSORS
            )
    async_add_entities(entities)
