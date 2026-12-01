"""Sensor platform for Laundry Hub."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .calendar_feed import calendar_url
from .coordinator import LaundryHubCoordinator
from .entity import MachineEntity, VenueEntity
from .provider import MachineState, ReservationRule, Venue

HISTORY_LIMIT = 30


@dataclass(frozen=True, kw_only=True)
class LaundryMachineSensor(SensorEntityDescription):
    """Description of a per-machine sensor."""

    value_fn: Callable[[Any], Any]


MACHINE_SENSORS: tuple[LaundryMachineSensor, ...] = (
    LaundryMachineSensor(
        key="status",
        translation_key="machine_status",
        device_class=SensorDeviceClass.ENUM,
        options=[state.value for state in MachineState],
        value_fn=lambda machine: machine.state.value,
    ),
    LaundryMachineSensor(
        key="remaining_time",
        translation_key="remaining_time",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda machine: (
            round(machine.remaining.total_seconds() / 60) if machine.remaining else 0
        ),
    ),
    LaundryMachineSensor(
        key="finish_time",
        translation_key="finish_time",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda machine: machine.available_at,
    ),
    LaundryMachineSensor(
        key="program",
        translation_key="program",
        icon="mdi:washing-machine",
        value_fn=lambda machine: machine.program,
    ),
)


class LaundryMachineSensorEntity(MachineEntity, SensorEntity):
    """A sensor describing one machine."""

    entity_description: LaundryMachineSensor

    def __init__(
        self,
        coordinator: LaundryHubCoordinator,
        venue: Venue,
        machine_id: str,
        description: LaundryMachineSensor,
    ) -> None:
        """Bind the description to the machine."""
        super().__init__(coordinator, venue, machine_id)
        self.entity_description = description
        self._attr_unique_id = f"{self.entry_id}_{venue.id}_{machine_id}_{description.key}"

    @property
    def native_value(self) -> Any:
        """Return the described value for this machine."""
        machine = self.machine
        if machine is None:
            return None
        return self.entity_description.value_fn(machine)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return provider detail for the machine."""
        machine = self.machine
        return {
            **self.extra_state_attributes_common,
            "venue_id": self.venue.id,
            "venue": self.venue.name,
            "machine_id": self.machine_id,
            "machine_name": machine.name if machine else None,
            "kind": machine.kind.value if machine else None,
            "raw_status": machine.raw_status if machine else None,
            "booked_by_me": machine.booked_by_me if machine else None,
            "booking_available": bool(self.coordinator.capabilities.get("booking")),
            # Everything the card needs for the machine detail panel: when this
            # machine was last used by this account and when it is booked/free.
            "history": list((machine.extra.get("history") if machine else None) or [])[:8],
            "slots": list((machine.extra.get("slots") if machine else None) or [])[:12],
            "available_at": machine.available_at.isoformat()
            if machine and machine.available_at
            else None,
        }


@dataclass(frozen=True, kw_only=True)
class LaundryVenueSensor(SensorEntityDescription):
    """Description of a per-venue sensor."""

    value_fn: Callable[[LaundryHubCoordinator, Venue], Any]


VENUE_SENSORS: tuple[LaundryVenueSensor, ...] = (
    LaundryVenueSensor(
        key="balance",
        translation_key="balance",
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        value_fn=lambda coordinator, venue: _balance(coordinator),
    ),
    LaundryVenueSensor(
        key="available_machines",
        translation_key="available_machines",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:washing-machine",
        value_fn=lambda coordinator, venue: len(
            [
                m
                for m in coordinator.data.machines_for(venue.id)
                if m.state is MachineState.AVAILABLE
            ]
        ),
    ),
    LaundryVenueSensor(
        key="next_booking",
        translation_key="next_booking",
        device_class=SensorDeviceClass.TIMESTAMP,
        icon="mdi:calendar-clock",
        value_fn=lambda coordinator, venue: _next_booking(coordinator, venue),
    ),
)


def _balance(coordinator: LaundryHubCoordinator) -> Any:
    """Return the account balance as a float (Home Assistant wants numbers)."""
    balance = coordinator.data.account.balance
    return None if balance is None else float(balance)


def _next_booking(coordinator: LaundryHubCoordinator, venue: Venue) -> datetime | None:
    """Return the start of the next not-yet-finished booking."""
    upcoming = [
        r
        for r in coordinator.data.reservations_for(venue.id)
        if not r.is_past(coordinator.data.fetched_at)
    ]
    return upcoming[0].start if upcoming else None


class LaundryVenueSensorEntity(VenueEntity, SensorEntity):
    """A sensor describing one laundry room or the account."""

    _unrecorded_attributes = frozenset({"calendar_url", "groups"})
    entity_description: LaundryVenueSensor

    def __init__(
        self,
        coordinator: LaundryHubCoordinator,
        venue: Venue,
        description: LaundryVenueSensor,
    ) -> None:
        """Bind the description to the venue."""
        super().__init__(coordinator, venue)
        self.entity_description = description
        self._attr_unique_id = f"{self.entry_id}_{venue.id}_{description.key}"

    @property
    def native_value(self) -> Any:
        """Return the described value for this venue."""
        return self.entity_description.value_fn(self.coordinator, self.venue)

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Return the currency reported by the provider for the balance."""
        return self.snapshot.account.currency if self.entity_description.key == "balance" else None

    @property
    def available(self) -> bool:
        """Return False when the venue vanished from the provider."""
        return super().available and self.venue_available

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return venue and account detail."""
        snapshot = self.coordinator.data
        account = snapshot.account
        bookings = snapshot.reservations_for(self.venue.id)
        history: dict[str, Any] = {}
        if self.entity_description.key == "next_booking":
            runs = [run for run in snapshot.history if run.venue_id == self.venue.id]
            visible = runs[:HISTORY_LIMIT]
            days = {run.at.date().isoformat() for run in visible}
            history = {
                "calendar_url": calendar_url(self.hass, self.coordinator.entry),
                "history_prices": any(run.price is not None for run in visible),
                "history_truncated": snapshot.history_truncated or len(runs) > HISTORY_LIMIT,
                "history": [
                    {
                        "machine": run.machine,
                        "machine_id": run.machine_id,
                        "kind": run.kind.value,
                        "started": run.started.isoformat() if run.started else None,
                        "finished": run.finished.isoformat() if run.finished else None,
                        "duration_min": run.duration_min,
                        "price": float(run.price) if run.price is not None else None,
                        "currency": run.currency,
                        "programme": run.programme,
                    }
                    for run in visible
                ],
                "history_periods": [
                    {
                        "period_label": period.label,
                        "period_total": float(period.total),
                        "currency": period.currency,
                    }
                    for period in snapshot.history_periods
                    if period.venue_id == self.venue.id and period.label in days
                ][:HISTORY_LIMIT],
            }
            if groups := snapshot.availability_for(self.venue.id):
                history["booking_available"] = self.coordinator.capabilities["booking"]
                history["groups"] = [
                    {
                        "name": group.name,
                        "slots": [
                            {
                                "start": slot.start.isoformat(),
                                "end": slot.end.isoformat(),
                                "free": slot.free,
                            }
                            for slot in group.slots
                        ],
                    }
                    for group in groups
                ]
        return {
            **self.extra_state_attributes_common,
            **history,
            "venue_id": self.venue.id,
            "venue": self.venue.name,
            "balance": str(account.balance) if account.balance is not None else None,
            "balance_display": account.balance_display(),
            "bookings": [
                {
                    "id": reservation.id,
                    "machine": reservation.machine_name,
                    "start": reservation.start.isoformat(),
                    "end": reservation.end.isoformat(),
                    "can_cancel": reservation.can_cancel,
                }
                for reservation in bookings
            ],
        }


class LaundryReservationQuotaSensor(VenueEntity, SensorEntity):
    """One reservation quota, as reported by the provider.

    e-vaskeri meters reservations per category ("Vaskemaskine 2 - 6": two left),
    other laundries meter them for the room or the account. Keeping one entity per
    rule means the quota is visible and automatable without the integration
    pretending all providers share a single limit.
    """

    _attr_icon = "mdi:calendar-clock"
    _attr_should_poll = False

    def __init__(
        self,
        coordinator: LaundryHubCoordinator,
        venue: Venue,
        rule_id: str,
    ) -> None:
        """Bind the sensor to one quota rule."""
        super().__init__(coordinator, venue)
        self.rule_id = rule_id
        self._attr_unique_id = f"{self.entry_id}_{venue.id}_{rule_id}_reservations_left"

    @property
    def _rule(self) -> ReservationRule | None:
        """Return the current state of the quota, if it still exists."""
        return next(
            (rule for rule in self.coordinator.data.reservation_rules if rule.id == self.rule_id),
            None,
        )

    @property
    def name(self) -> str:
        """Return a name that says which category the quota belongs to."""
        rule = self._rule
        return f"{rule.label if rule else self.rule_id} reservations left"

    @property
    def native_value(self) -> int | None:
        """Return how many reservations are still allowed."""
        rule = self._rule
        return rule.remaining if rule else None

    @property
    def available(self) -> bool:
        """Return False when the provider stopped reporting the category."""
        return super().available and self._rule is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the scope, the limit (if stated) and the covered machines."""
        rule = self._rule
        if rule is None:
            return {}
        booking_window = {"from": rule.extra.get("window_from"), "to": rule.extra.get("window_to")}
        return {
            **self.extra_state_attributes_common,
            "venue_id": rule.venue_id,
            "category": rule.label,
            "scope": rule.scope.value,
            "limit": rule.limit,
            "enabled": rule.enabled,
            "exhausted": rule.exhausted,
            "machine_ids": list(rule.machine_ids),
            **(
                {"booking_group_id": group_id}
                if (group_id := rule.extra.get("booking_group_id"))
                else {}
            ),
            "calendar_id": rule.extra.get("calendar_id"),
            "location_id": rule.extra.get("location_id"),
            **({"booking_window": booking_window} if all(booking_window.values()) else {}),
            "booking_timezone": rule.extra.get("booking_timezone"),
        }


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create the sensors for every selected venue and every machine."""
    runtime = entry.runtime_data
    coordinator = runtime.coordinator
    snapshot = coordinator.data
    capabilities = coordinator.capabilities

    entities: list[SensorEntity] = []
    for venue in snapshot.venues:
        if venue.id not in runtime.venues:
            continue
        entities.extend(
            LaundryVenueSensorEntity(coordinator, venue, description)
            for description in VENUE_SENSORS
            if (description.key != "balance" or capabilities.get("balance"))
            and (description.key != "available_machines" or capabilities.get("live_status"))
        )
        for machine in snapshot.machines_for(venue.id):
            for description in MACHINE_SENSORS:
                if description.key == "program" and not capabilities.get("machine_programs"):
                    continue
                entities.append(
                    LaundryMachineSensorEntity(coordinator, venue, machine.id, description)
                )
        entities.extend(
            LaundryReservationQuotaSensor(coordinator, venue, rule.id)
            for rule in snapshot.reservation_rules_for(venue.id)
        )
    async_add_entities(entities)
