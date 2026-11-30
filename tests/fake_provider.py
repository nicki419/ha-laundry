"""Shared fake provider for the Home Assistant level tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from custom_components.laundry_hub.provider import (
    Account,
    LaundryProvider,
    Machine,
    MachineKind,
    MachineState,
    ProviderCapabilities,
    Reservation,
    Snapshot,
    Venue,
)

NOW = datetime.now(UTC).replace(microsecond=0)


def make_snapshot(*, running: bool = True) -> Snapshot:
    """Return a realistic snapshot with two machines and one booking."""
    venue = Venue(
        id="nordre_alle_12",
        name="Nordre Alle 12",
        provider_id="fake",
        address="Nordre Alle 12",
        bookable=True,
    )
    machines = (
        Machine(
            id="vask_1",
            name="Vask 1",
            venue_id=venue.id,
            kind=MachineKind.WASHER,
            state=MachineState.RUNNING if running else MachineState.FINISHED,
            started_at=NOW - timedelta(minutes=30),
            available_at=NOW + timedelta(minutes=30) if running else NOW - timedelta(minutes=1),
            remaining=timedelta(minutes=30) if running else None,
            bookable=True,
        ),
        Machine(
            id="tumbler_1",
            name="Tumbler 1",
            venue_id=venue.id,
            kind=MachineKind.DRYER,
            state=MachineState.AVAILABLE,
            bookable=True,
        ),
    )
    reservation = Reservation(
        id="b-1",
        venue_id=venue.id,
        machine_id="vask_1",
        machine_name="Vask 1",
        start=NOW - timedelta(minutes=30),
        end=NOW + timedelta(minutes=30),
        can_cancel=True,
        active=True,
    )
    return Snapshot(
        provider_id="fake",
        fetched_at=NOW,
        account=Account(name="Nick", balance=Decimal("125.50"), currency="DKK"),
        venues=(venue,),
        machines=machines,
        reservations=(reservation,),
        server_time=NOW,
    )


class FakeProvider(LaundryProvider):
    """In-memory provider used by the config-flow and setup tests."""

    provider_id = "fake"
    display_name = "Fake laundry"
    capabilities = ProviderCapabilities(
        live_status=True,
        balance=True,
        booking=True,
        cancellation=True,
        reservations_included_in_snapshot=True,
    )

    def __init__(self, config: dict[str, Any], *, session: Any = None, options: Any = None) -> None:
        """Record calls and prepare canned data."""
        super().__init__(config, session=session, options=options)
        self.snapshot = make_snapshot()
        self.connected = 0
        self.closed = 0
        self.booked: list[tuple[str, dict[str, Any]]] = []
        self.cancelled: list[str] = []
        self.fail_connect: Exception | None = None
        self.fail_fetch: Exception | None = None

    async def async_connect(self) -> None:
        """Pretend to log in."""
        if self.fail_connect:
            raise self.fail_connect
        self.connected += 1

    async def async_fetch_snapshot(self) -> Snapshot:
        """Return the canned snapshot, refreshed timestamps each poll."""
        if self.fail_fetch:
            raise self.fail_fetch
        return self.snapshot

    async def async_book(self, machine_id: str, **kwargs: Any) -> Reservation:
        """Record a booking and return it."""
        self.booked.append((machine_id, kwargs))
        self.snapshot = make_snapshot()
        return Reservation(
            id="b-new",
            venue_id="nordre_alle_12",
            machine_id=machine_id,
            machine_name=machine_id,
            start=NOW + timedelta(hours=2),
            end=NOW + timedelta(hours=5),
        )

    async def async_cancel(self, reservation_id: str, **kwargs: Any) -> None:
        """Record a cancellation."""
        self.cancelled.append(reservation_id)

    async def async_close(self) -> None:
        """Count shutdowns."""
        self.closed += 1
