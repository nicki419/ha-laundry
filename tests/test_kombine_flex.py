"""Tests for the Kombine Flex provider (Nortec e-vaskeri)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from support import FakeSession, load_json

from custom_components.laundry_hub.provider import (
    LaundryAuthError,
    LaundryCapabilityError,
    LaundryConnectionError,
    MachineKind,
    MachineState,
)
from custom_components.laundry_hub.providers.kombine_flex import (
    DEFAULT_BASE_URL,
    KombineFlexProvider,
)

CONFIG = {
    "base_url": "https://back-nortec.datpro2.dk",
    "username": "nick",
    "password": "secret",
    "language": "da-DK",
}


def _session() -> FakeSession:
    return FakeSession(
        responses={
            "User/Login3": load_json("kombine/login.json"),
            "Location/Live4": load_json("kombine/live4.json"),
            "User/Bookings3": load_json("kombine/bookings3.json"),
        }
    )


def _provider(**overrides) -> KombineFlexProvider:
    return KombineFlexProvider({**CONFIG, **overrides}, session=_session())


# -- URL construction ----------------------------------------------------
def test_url_shape_matches_vendor_bundle() -> None:
    """Requests look exactly like the ones the shipped web bundle builds."""
    provider = _provider()
    url = provider.build_url("User/Login3", session="abc", username="nick", password="p w")
    assert url.startswith(f"{DEFAULT_BASE_URL}/User/Login3/?App=TUK&session=abc&")
    assert "username=nick" in url
    assert "password=p+w" in url
    assert "&native=0" in url
    assert url.endswith("&.json")


def test_url_includes_tick_cache_buster() -> None:
    """``tick`` is a millisecond timestamp, as the web app sends."""
    provider = _provider()
    url = provider.build_url("Location/Live4", session="abc")
    tick = int(url.split("tick=")[1].split("&")[0])
    assert tick > 1_700_000_000_000


def test_custom_base_url_is_normalised() -> None:
    """A tenant-specific API host is accepted with or without a scheme."""
    provider = _provider(base_url="back-other.datpro2.dk/")
    assert provider.base_url == "https://back-other.datpro2.dk"


# -- login ---------------------------------------------------------------
async def test_login_stores_session() -> None:
    """Login3 returns the session id used by every later call."""
    session = _session()
    provider = KombineFlexProvider(CONFIG, session=session)
    await provider.async_connect()
    assert provider.session_id == "sess-123"
    assert session.calls[0]["method"] == "GET"
    assert "/User/Login3/" in session.calls[0]["url"]
    assert "password=secret" in session.calls[0]["url"]


async def test_supplied_session_skips_login() -> None:
    """A pasted session id is validated cheaply instead of logging in."""
    session = _session()
    provider = KombineFlexProvider({**CONFIG, "session": "sess-123"}, session=session)
    await provider.async_connect()
    assert [call["url"].split("/?")[0].rsplit("/", 1)[-1] for call in session.calls] == [
        "Bookings3"
    ]


async def test_missing_credentials_rejected() -> None:
    """No credentials means no request."""
    session = _session()
    provider = KombineFlexProvider({**CONFIG, "username": "", "password": ""}, session=session)
    with pytest.raises(LaundryAuthError):
        await provider.async_connect()
    assert session.calls == []


async def test_expired_session_raises_auth_error() -> None:
    """Return 207 is a session expiry, not a generic failure."""
    session = FakeSession(
        responses={
            "User/Login3": load_json("kombine/session_expired.json"),
            "Location/Live4": load_json("kombine/live4.json"),
            "User/Bookings3": load_json("kombine/bookings3.json"),
        }
    )
    provider = KombineFlexProvider(CONFIG, session=session)
    with pytest.raises(LaundryAuthError):
        await provider.async_connect()


async def test_http_failure_is_connection_error() -> None:
    """Thanks to the envelope check, an HTML error page is not parsed as JSON."""
    session = _session()
    provider = KombineFlexProvider({**CONFIG, "session": "sess-123"}, session=session)
    session.status = 503
    with pytest.raises(LaundryConnectionError):
        await provider.async_connect()


# -- snapshot ------------------------------------------------------------
async def test_snapshot_normalises_everything() -> None:
    """Machines, states, venue, balance and bookings all come out normalised."""
    provider = _provider()
    await provider.async_connect()
    snapshot = await provider.async_fetch_snapshot()

    assert [venue.id for venue in snapshot.venues] == ["nordre_alle_12"]
    assert snapshot.venues[0].address == "Nordre Alle 12, 2100 København"

    states = {machine.name: machine.state for machine in snapshot.machines}
    assert states == {
        "Vask 1": MachineState.RUNNING,
        "Vask 2": MachineState.AVAILABLE,
        "Tørretumbler 1": MachineState.AVAILABLE,
        "Tørretumbler 2": MachineState.FINISHED,
        "Mangel 1": MachineState.OUT_OF_ORDER,
    }
    vask1 = next(m for m in snapshot.machines if m.name == "Vask 1")
    assert vask1.kind is MachineKind.WASHER
    assert vask1.program == "Kogevask 60"
    assert vask1.temperature == 60
    assert vask1.available_at == datetime(2026, 11, 30, 10, 30, tzinfo=UTC)
    assert next(m for m in snapshot.machines if m.name == "Tørretumbler 1").remaining == timedelta(
        minutes=12, seconds=30
    )
    assert next(m for m in snapshot.machines if m.name == "Mangel 1").kind is MachineKind.IRONER

    assert snapshot.account.balance == Decimal("125.50")
    assert snapshot.account.currency == "DKK"

    reservations = snapshot.reservations_for("nordre_alle_12")
    assert [r.id for r in reservations] == ["b-1", "b-2"]
    first, second = reservations
    assert first.machine_name == "Vask 2"
    assert first.start == datetime(2026, 11, 30, 18, 0, tzinfo=UTC)
    assert first.can_cancel is True
    # Second booking uses separate date + time fields.
    assert second.start == datetime(2026, 12, 2, 7, 0, tzinfo=UTC)
    assert second.can_cancel is False


async def test_snapshot_before_login_is_refused() -> None:
    """No session, no request."""
    provider = _provider()
    with pytest.raises(LaundryAuthError):
        await provider.async_fetch_snapshot()


async def test_booking_is_declared_unsupported() -> None:
    """Booking is not mapped for this vendor yet and says so."""
    provider = _provider()
    await provider.async_connect()
    assert provider.capabilities.booking is False
    with pytest.raises(LaundryCapabilityError):
        await provider.async_book("vask_2")


# -- parsing helpers -----------------------------------------------------
@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (1764490500, datetime.fromtimestamp(1764490500, UTC)),
        (1764490500000, datetime.fromtimestamp(1764490500, UTC)),
        ("2026-11-30T09:35:00", datetime(2026, 11, 30, 9, 35, tzinfo=UTC)),
        ("2026-11-30T09:35:00Z", datetime(2026, 11, 30, 9, 35, tzinfo=UTC)),
        ("30-11-2026 09:35", datetime(2026, 11, 30, 9, 35, tzinfo=UTC)),
        ("", None),
        (None, None),
    ],
)
def test_parse_time_variants(value, expected) -> None:
    """Vendor timestamps appear in several encodings."""
    assert _provider()._parse_time(value) == expected


@pytest.mark.parametrize(
    ("raw", "ready", "started", "expected"),
    [
        ("Free", None, None, MachineState.AVAILABLE),
        ("Running", None, None, MachineState.RUNNING),
        ("in_use", None, None, MachineState.RUNNING),
        ("Finished", None, None, MachineState.FINISHED),
        ("OutOfOrder", None, None, MachineState.OUT_OF_ORDER),
        ("SomethingElse", datetime(2030, 1, 1, tzinfo=UTC), None, MachineState.RUNNING),
        ("SomethingElse", datetime(2020, 1, 1, tzinfo=UTC), None, MachineState.FINISHED),
    ],
)
def test_state_mapping(raw, ready, started, expected) -> None:
    """Unknown vendor words fall back to the timestamps."""
    assert KombineFlexProvider._map_state(raw, ready, started) is expected
