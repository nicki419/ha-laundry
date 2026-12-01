"""Tests for the RCO VisionMobile provider (Electrolux Vision)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from support import load_text, rco_session

from custom_components.laundry_hub.provider import (
    LaundryAuthError,
    LaundryBookingError,
    LaundryConnectionError,
    MachineKind,
    MachineState,
)
from custom_components.laundry_hub.providers import rco_vision
from custom_components.laundry_hub.providers.rco_vision import (
    ENDPOINT_SUFFIX,
    SOAP_NAMESPACE,
    RcoVisionProvider,
)

BASE = {
    "base_url": "https://laundry.example.com",
    "username": "nick",
    "password": "secret",
    "timezone": "Europe/Copenhagen",
}
CPH = ZoneInfo("Europe/Copenhagen")
# The RCO fixtures are recorded wall-clock snapshots (system date 2026-11-30
# 09:15 Copenhagen). Tests that look at "time left" must pin now() to that
# moment, otherwise they start failing once the fixture times are in the past.
FIXTURE_NOW = datetime(2026, 11, 30, 9, 15, tzinfo=CPH).astimezone(UTC)


class _FixtureClock(datetime):
    """``datetime`` whose ``now()`` is pinned to the fixture's system date."""

    @classmethod
    def now(cls, tz=None):
        return FIXTURE_NOW if tz is None else FIXTURE_NOW.astimezone(tz)


def _provider(**overrides):
    config = {**BASE, **overrides}
    return RcoVisionProvider(config, session=rco_session())


# -- endpoint handling ----------------------------------------------------
@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("https://laundry.example.com", "https://laundry.example.com/api/mobile/VisionMobile.asmx"),
        (
            "https://laundry.example.com/",
            "https://laundry.example.com/api/mobile/VisionMobile.asmx",
        ),
        ("laundry.example.com", "https://laundry.example.com/api/mobile/VisionMobile.asmx"),
        (
            "https://laundry.example.com/api/mobile/VisionMobile.asmx",
            "https://laundry.example.com/api/mobile/VisionMobile.asmx",
        ),
        (
            "https://laundry.example.com/api/mobile/visionmobile.asmx",
            "https://laundry.example.com/api/mobile/visionmobile.asmx",
        ),
    ],
)
def test_endpoint_normalisation(given: str, expected: str) -> None:
    """The address is normalised exactly like the vendor client expects."""
    provider = RcoVisionProvider({**BASE, "base_url": given}, session=rco_session())
    assert provider.endpoint == expected
    assert provider.endpoint.lower().endswith(ENDPOINT_SUFFIX.lower())


def test_missing_base_url_is_rejected() -> None:
    """An empty server address fails fast."""
    with pytest.raises(LaundryAuthError):
        RcoVisionProvider({**BASE, "base_url": ""}, session=rco_session())


# -- SOAP envelope --------------------------------------------------------
def test_envelope_matches_vendor_client() -> None:
    """The envelope is byte-compatible with the decompiled SoapObject."""
    provider = _provider()
    envelope = provider._envelope(
        "Login", {"systemname": "System", "username": "nick", "Password": "p&ss"}
    )
    assert envelope.startswith('<?xml version="1.0" encoding="utf-8"?>')
    assert '<soap:Envelope xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"' in envelope
    assert f'<Login xmlns="{SOAP_NAMESPACE}" >' in envelope
    assert '<systemname xsi:type="xsd:string">System</systemname>' in envelope
    assert '<Password xsi:type="xsd:string">p&amp;ss</Password>' in envelope
    assert envelope.endswith("</soap:Body></soap:Envelope>")


def test_envelope_types_are_typed() -> None:
    """Integers and booleans are emitted with their xsd type."""
    envelope = _provider()._envelope(
        "ConnectToUnit", {"loginguid": "g", "unitindex": 2, "flag": True}
    )
    assert '<unitindex xsi:type="xsd:int">2</unitindex>' in envelope
    assert '<flag xsi:type="xsd:bool">true</flag>' in envelope


# -- login ---------------------------------------------------------------
async def test_connect_uses_system_name_and_login() -> None:
    """GetSystemName then Login produce the session guid."""
    session = rco_session()
    provider = RcoVisionProvider({**BASE}, session=session)
    await provider.async_connect()
    assert provider.loginguid == "7d1f2c9e-0a55-4c1b-9d2e-5f4b8a6c3e11"
    operations = [call["data"].split("<soap:Body><")[1].split(" ")[0] for call in session.calls]
    assert operations == ["GetSystemName", "Login"]
    assert "secret" in session.calls[1]["data"]
    assert session.calls[0]["headers"]["Content-Type"] == "text/xml; charset=utf-8"


async def test_connect_reuses_configured_system_name() -> None:
    """A configured system name skips GetSystemName."""
    session = rco_session()
    provider = RcoVisionProvider({**BASE, "system_name": "Nordre"}, session=session)
    await provider.async_connect()
    assert [call["data"].split("<soap:Body><")[1].split(" ")[0] for call in session.calls] == [
        "Login"
    ]


async def test_connect_rejects_bad_credentials() -> None:
    """A -2 answer from Login becomes LaundryAuthError."""
    session = rco_session(
        Login=load_text("rco/error_not_logged_in.xml").replace("GetMachineGroups", "Login")
    )
    provider = RcoVisionProvider({**BASE}, session=session)
    with pytest.raises(LaundryAuthError):
        await provider.async_connect()


async def test_missing_password_fails_early() -> None:
    """No password means no request at all."""
    session = rco_session()
    provider = RcoVisionProvider({**BASE, "password": ""}, session=session)
    with pytest.raises(LaundryAuthError):
        await provider.async_connect()
    assert session.calls == []


# -- snapshot ------------------------------------------------------------
async def test_snapshot_maps_machines_venues_and_balance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A full poll produces normalised venues, machines, balance and bookings."""
    monkeypatch.setattr(rco_vision, "datetime", _FixtureClock)
    provider = _provider()
    await provider.async_connect()
    snapshot = await provider.async_fetch_snapshot()

    assert [venue.id for venue in snapshot.venues] == ["nordre_alle_12", "sondre_alle_4"]
    assert snapshot.account.balance == Decimal("125.50")

    machines = snapshot.machines_for("nordre_alle_12")
    assert {m.name: m.state for m in machines} == {
        "Vask 1": MachineState.RUNNING,
        "Torktumlare 1": MachineState.AVAILABLE,
        "Mangel 1": MachineState.OUT_OF_ORDER,
    }
    vask = next(m for m in machines if m.name == "Vask 1")
    assert vask.kind is MachineKind.WASHER
    assert vask.remaining is not None
    assert vask.remaining == timedelta(minutes=75)
    # Vendor time is venue-local; the model stores UTC.
    expected = datetime(2026, 11, 30, 10, 30, tzinfo=CPH).astimezone(UTC)
    assert vask.available_at == expected
    assert vask.extra["group_index"] == 0
    assert next(m for m in machines if m.name == "Torktumlare 1").booked_by_me is True

    reservations = snapshot.reservations_for("nordre_alle_12")
    assert [r.id for r in reservations] == ["0"]
    booking = reservations[0]
    assert booking.machine_name == "Vask 2"
    assert booking.start == datetime(2026, 11, 30, 18, 0, tzinfo=CPH).astimezone(UTC)
    assert booking.end == datetime(2026, 11, 30, 21, 0, tzinfo=CPH).astimezone(UTC)
    assert booking.can_cancel is True

    assert snapshot.server_time == datetime(2026, 11, 30, 9, 15, tzinfo=CPH).astimezone(UTC)


async def test_snapshot_without_login_is_refused() -> None:
    """Fetching before login raises instead of sending an anonymous request."""
    provider = _provider()
    with pytest.raises(LaundryAuthError):
        await provider.async_fetch_snapshot()


async def test_offline_unit_is_skipped_not_fatal() -> None:
    """One offline unit does not break the whole poll."""
    session = rco_session(ConnectToUnit=load_text("rco/connect_to_unit.xml").replace(">0<", ">-7<"))
    provider = RcoVisionProvider({**BASE}, session=session)
    await provider.async_connect()
    snapshot = await provider.async_fetch_snapshot()
    assert snapshot.venues  # venues still reported
    assert snapshot.machines == ()


# -- booking ------------------------------------------------------------
async def test_book_sends_group_index_and_returns_reservation() -> None:
    """Bookings go through SetBookMachineGroup with the vendor index."""
    session = rco_session()
    provider = RcoVisionProvider({**BASE}, session=session)
    await provider.async_connect()
    reservation = await provider.async_book("vask_1", venue_id="nordre_alle_12")

    book_call = session.calls[-1]
    assert "<SetBookMachineGroup " in book_call["data"]
    assert '<machinegroupindex xsi:type="xsd:int">0</machinegroupindex>' in book_call["data"]
    assert reservation.machine_name == "Vask 1"
    assert reservation.start == datetime(2026, 12, 1, 7, 0, tzinfo=CPH).astimezone(UTC)
    assert reservation.end == datetime(2026, 12, 1, 10, 0, tzinfo=CPH).astimezone(UTC)


async def test_book_unknown_machine_raises() -> None:
    """Booking a machine that is not in the snapshot is a clear error."""
    from custom_components.laundry_hub.provider import LaundryNotFoundError

    provider = _provider()
    await provider.async_connect()
    with pytest.raises(LaundryNotFoundError):
        await provider.async_book("nonexistent")


async def test_book_refused_by_server() -> None:
    """A -4 answer surfaces as LaundryBookingError with the code."""
    session = rco_session(SetBookMachineGroup=load_text("rco/error_already_booked.xml"))
    provider = RcoVisionProvider({**BASE}, session=session)
    await provider.async_connect()
    with pytest.raises(LaundryBookingError) as err:
        await provider.async_book("vask_1")
    assert err.value.code == -4


async def test_cancel_uses_book_index() -> None:
    """Cancelling sends DelBookUserBookings with the vendor index."""
    session = rco_session()
    provider = RcoVisionProvider({**BASE}, session=session)
    await provider.async_connect()
    await provider.async_cancel("2")
    assert "<DelBookUserBookings " in session.calls[-1]["data"]
    assert '<bookindex xsi:type="xsd:int">2</bookindex>' in session.calls[-1]["data"]


async def test_cancel_with_garbage_id() -> None:
    """A non-numeric reservation id is rejected before hitting the network."""
    from custom_components.laundry_hub.provider import LaundryNotFoundError

    provider = _provider()
    await provider.async_connect()
    calls = len(provider.session.calls)
    with pytest.raises(LaundryNotFoundError):
        await provider.async_cancel("nope/abc")
    assert len(provider.session.calls) == calls


# -- slot ("pass") bookings ---------------------------------------------
async def test_book_with_start_uses_the_calendar_pass_flow() -> None:
    """A requested start time books the matching calendar pass, not a group."""
    session = rco_session()
    provider = RcoVisionProvider({**BASE}, session=session)
    await provider.async_connect()

    start = datetime(2026, 12, 1, 7, 0, tzinfo=CPH)
    reservation = await provider.async_book("vask_1", start=start)

    operations = [call["data"].split("<soap:Body><")[1].split(" ")[0] for call in session.calls]
    assert "GetBookingCalendarDays" in operations
    assert "SetBookPass" in operations
    assert "SetBookMachineGroup" not in operations

    book_call = next(call for call in session.calls if "<SetBookPass " in call["data"])
    assert '<passindex xsi:type="xsd:int">0</passindex>' in book_call["data"]
    assert '<SystemDate xsi:type="xsd:string">2026-12-01T07:00:00</SystemDate>' in book_call["data"]

    assert reservation.start == datetime(2026, 12, 1, 7, 0, tzinfo=CPH).astimezone(UTC)
    assert reservation.end == datetime(2026, 12, 1, 10, 0, tzinfo=CPH).astimezone(UTC)
    assert reservation.machine_name == "Vask 1"
    assert reservation.extra["pass_index"] == 0


async def test_book_refuses_a_taken_slot() -> None:
    """A slot that is free=no is never booked; the call fails cleanly."""
    session = rco_session()
    provider = RcoVisionProvider({**BASE}, session=session)
    await provider.async_connect()

    start = datetime(2026, 12, 1, 10, 0, tzinfo=CPH)  # pass 1 is taken
    with pytest.raises(LaundryBookingError) as err:
        await provider.async_book("vask_1", start=start)
    assert err.value.code == -3
    assert not any("<SetBookPass " in call["data"] for call in session.calls)


async def test_book_refuses_a_not_bookable_slot() -> None:
    """IsBookable=false is respected even when the slot looks free."""
    provider = _provider()
    await provider.async_connect()
    start = datetime(2026, 12, 1, 13, 7, tzinfo=CPH)  # pass 2: free but not bookable
    with pytest.raises(LaundryBookingError):
        await provider.async_book("vask_1", start=start)


async def test_book_matches_slot_with_requested_duration() -> None:
    """A duration hint narrows the candidate list before matching."""
    provider = _provider()
    await provider.async_connect()
    start = datetime(2026, 12, 1, 7, 0, tzinfo=CPH)
    reservation = await provider.async_book("vask_1", start=start, duration=timedelta(hours=3))
    assert reservation.end - reservation.start == timedelta(hours=3)


# -- transport failures --------------------------------------------------
async def test_http_error_becomes_connection_error() -> None:
    """A non-2xx answer is a connection error, never a silent empty snapshot."""
    provider = _provider()
    await provider.async_connect()
    provider.session.status = 500
    with pytest.raises(LaundryConnectionError):
        await provider.async_fetch_snapshot()
