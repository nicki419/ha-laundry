"""Tests for the pure-Python provider contract."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from custom_components.laundry_hub.provider import (
    Account,
    LaundryCapabilityError,
    LaundryProvider,
    Machine,
    MachineKind,
    MachineState,
    ProviderCapabilities,
    Reservation,
    Snapshot,
    Venue,
    parse_decimal,
)

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)


def _snapshot() -> Snapshot:
    venue = Venue(id="nordre", name="Nordre Alle 12", provider_id="test")
    machines = (
        Machine(
            id="vask_1",
            name="Vask 1",
            venue_id="nordre",
            state=MachineState.RUNNING,
            available_at=NOW + timedelta(minutes=30),
            kind=MachineKind.WASHER,
        ),
        Machine(id="vask_2", name="Vask 2", venue_id="nordre", state=MachineState.AVAILABLE),
        Machine(id="dry_1", name="Tumbler", venue_id="other", state=MachineState.AVAILABLE),
    )
    reservations = (
        Reservation(
            id="1",
            venue_id="nordre",
            start=NOW + timedelta(hours=3),
            end=NOW + timedelta(hours=6),
            machine_name="Vask 2",
        ),
        Reservation(
            id="2",
            venue_id="nordre",
            start=NOW - timedelta(hours=5),
            end=NOW - timedelta(hours=2),
            machine_name="Vask 1",
        ),
        Reservation(
            id="3",
            venue_id="nordre",
            start=NOW + timedelta(hours=1),
            end=NOW + timedelta(hours=2),
            machine_name="Vask 1",
        ),
    )
    return Snapshot(
        provider_id="test",
        fetched_at=NOW,
        account=Account(name="Nick", balance=Decimal("125.50")),
        venues=(venue,),
        machines=machines,
        reservations=reservations,
    )


def test_snapshot_queries_by_venue() -> None:
    """Machines and reservations are filtered and sorted per venue."""
    snapshot = _snapshot()
    assert [m.id for m in snapshot.machines_for("nordre")] == ["vask_1", "vask_2"]
    upcoming = snapshot.reservations_for("nordre")
    assert [r.id for r in upcoming] == ["2", "3", "1"]  # sorted by start


def test_snapshot_next_reservation_skips_finished() -> None:
    """The next reservation is the soonest one that has not ended."""
    assert _snapshot().next_reservation().id == "3"


def test_snapshot_lookups() -> None:
    """Machine and venue lookups return the right object or None."""
    snapshot = _snapshot()
    assert snapshot.machine("vask_2").name == "Vask 2"
    assert snapshot.machine("nope") is None
    assert snapshot.venue("nordre").name == "Nordre Alle 12"
    assert snapshot.venue("nope") is None


def test_machine_flags() -> None:
    """Convenience flags follow the normalised state."""
    snapshot = _snapshot()
    assert snapshot.machine("vask_1").is_running
    assert snapshot.machine("vask_2").is_available
    assert not snapshot.machine("vask_2").is_running


def test_balance_display() -> None:
    """Balance formatting is stable and handles missing values."""
    assert Account(balance=Decimal("125.5"), currency="DKK").balance_display() == "125.50 DKK"
    assert Account().balance_display() is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("125,50", Decimal("125.50")),
        ("125.50", Decimal("125.50")),
        ("1 234,50", Decimal("1234.50")),
        ("1.234,50", Decimal("1234.50")),
        ("1,234.50", Decimal("1234.50")),
        ("125,50 kr", Decimal("125.50")),
        ("0", Decimal("0")),
        (12.5, Decimal("12.5")),
        (Decimal("-3.25"), Decimal("-3.25")),
        (None, None),
        ("", None),
        ("n/a", None),
    ],
)
def test_parse_decimal(raw, expected) -> None:
    """Vendor amounts in every separator style parse to the same value."""
    assert parse_decimal(raw) == expected


def test_capabilities_flags() -> None:
    """Capability flags are queryable by name."""
    assert ProviderCapabilities(booking=True).booking is True
    assert ProviderCapabilities().booking is False


async def test_abstract_provider_cannot_book_by_default() -> None:
    """A provider that does not implement booking refuses it clearly."""

    class Minimal(LaundryProvider):
        provider_id = "minimal"
        display_name = "Minimal"

        async def async_connect(self) -> None:
            return None

        async def async_fetch_snapshot(self) -> Snapshot:
            return Snapshot(provider_id="minimal", fetched_at=NOW)

    provider = Minimal({})
    with pytest.raises(LaundryCapabilityError):
        await provider.async_book("x")
