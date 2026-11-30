"""Tests for the Kombine Flex provider (Nortec e-vaskeri), v5 API.

The flow and payload shapes here come from a real e-vaskeri account: the service
enables the *v5* API, whose login is a three-step handshake and whose responses
are UI descriptions (sections → rows → units/cells) rather than domain objects.
Fixtures are the recorded responses with the venue and account texts replaced.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from support import FakeSession, kombine_session, load_json

from custom_components.laundry_hub.provider import (
    LaundryAuthError,
    LaundryCapabilityError,
    Machine,
    MachineKind,
    MachineState,
    ReservationScope,
)
from custom_components.laundry_hub.providers.kombine_flex import (
    DEFAULT_BASE_URL,
    KombineFlexProvider,
)

CONFIG = {
    "base_url": DEFAULT_BASE_URL,
    "username": "nick@example.invalid",
    "password": "secret",
    "language": "da",
    "domain": "e-vaskeri.dk",
}


def _provider(**overrides) -> KombineFlexProvider:
    return KombineFlexProvider({**CONFIG, **overrides}, session=kombine_session())


def _operations(session: FakeSession) -> list[str]:
    return [call["url"].split("?")[0].rstrip("/").rsplit("/", 1)[-1] for call in session.calls]


# -- URL construction ----------------------------------------------------
def test_url_shape_matches_the_live_bundle() -> None:
    """Requests look like the web app's: App, session, domain, tick, &.json."""
    url = _provider().build_url("User/Login4", session="abc", username="u", password="p w")
    assert url.startswith(f"{DEFAULT_BASE_URL}/User/Login4/?App=TUK&session=abc&")
    assert "domain=e-vaskeri.dk" in url
    assert "username=u" in url
    assert "password=p+w" in url
    assert url.endswith("&.json")


def test_domain_is_sent_once_and_overridable() -> None:
    """A white-label tenant can pass its own domain; it is not duplicated."""
    provider = _provider(domain="other-tenant.dk")
    url = provider.build_url("Location/Live5", session="abc")
    assert url.count("domain=") == 1
    assert "domain=other-tenant.dk" in url


# -- login --------------------------------------------------------------
async def test_login_follows_the_three_step_handshake() -> None:
    """App3 -> Localization3 -> Login4, each carrying the previous session."""
    session = kombine_session()
    provider = KombineFlexProvider(CONFIG, session=session)
    await provider.async_connect()

    assert _operations(session) == ["App3", "Localization3", "Login4"]
    assert provider.session_id == "user-session-1"

    app_call, loc_call, login_call = session.calls
    assert "session=&" in app_call["url"], "App3 is anonymous"
    assert "session=anon-session-1" in loc_call["url"], "Localization3 reuses the app session"
    assert "session=anon-session-2" in login_call["url"], "Login4 uses the bound session"
    assert "password=secret" in login_call["url"]
    assert "domain=e-vaskeri.dk" in login_call["url"]


async def test_login_rejection_is_an_auth_error() -> None:
    """A Return code in the 2xx range means bad credentials, not a retry."""
    session = kombine_session(
        **{"User/Login4": {"Return": 244, "Session": "", "ServerId": 1, "ReturnTime": 0}}
    )
    provider = KombineFlexProvider(CONFIG, session=session)
    with pytest.raises(LaundryAuthError):
        await provider.async_connect()


async def test_missing_credentials_fail_before_any_request() -> None:
    """No username/password means no traffic at all."""
    session = kombine_session()
    provider = KombineFlexProvider({**CONFIG, "password": ""}, session=session)
    with pytest.raises(LaundryAuthError):
        await provider.async_connect()
    assert session.calls == []


async def test_supplied_session_skips_login() -> None:
    """A pasted session id is validated with a cheap call instead of a login."""
    session = kombine_session()
    provider = KombineFlexProvider({**CONFIG, "session": "user-session-1"}, session=session)
    await provider.async_connect()
    assert _operations(session) == ["Home3"]


# -- snapshot -----------------------------------------------------------
async def test_snapshot_reads_the_board_and_the_balance() -> None:
    """Live5 units and the Home3 "Saldo" section become machines and a balance."""
    provider = _provider()
    await provider.async_connect()
    snapshot = await provider.async_fetch_snapshot()

    assert [venue.id for venue in snapshot.venues] == ["testvej_1"]
    assert snapshot.venues[0].name == "Testvej 1"
    assert snapshot.venues[0].extra["location_id"] == 42

    machines = {machine.name: machine for machine in snapshot.machines}
    assert set(machines) == {
        "Vaskemaskine 1",
        "Vaskemaskine 2",
        "Tørretumbler 3",
        "Tørretumbler 4",
        "Mangel 5",
    }

    free = machines["Vaskemaskine 1"]
    assert free.state is MachineState.AVAILABLE
    assert free.kind is MachineKind.WASHER
    assert free.id == "tok-wash-1", "the id comes from the unit's SVG token"

    busy = machines["Vaskemaskine 2"]
    assert busy.state is MachineState.RUNNING
    assert busy.remaining == timedelta(minutes=36)
    assert busy.raw_status == "Optaget"
    assert busy.available_at is not None and busy.available_at > datetime.now(UTC)

    dryer = machines["Tørretumbler 3"]
    assert dryer.kind is MachineKind.DRYER
    assert dryer.remaining == timedelta(hours=1, minutes=5)

    assert machines["Mangel 5"].state is MachineState.OFFLINE
    assert machines["Mangel 5"].kind is MachineKind.IRONER

    assert snapshot.account.balance == Decimal("-12.00")
    assert snapshot.account.currency == "DKK"
    assert snapshot.account.name == "Testvej 1"


async def test_snapshot_before_login_is_refused() -> None:
    """No session, no request."""
    provider = _provider()
    with pytest.raises(LaundryAuthError):
        await provider.async_fetch_snapshot()


async def test_booking_is_declared_unsupported() -> None:
    """The calendar booking flow is not exercised yet and says so."""
    provider = _provider()
    await provider.async_connect()
    assert provider.capabilities.booking is False
    with pytest.raises(LaundryCapabilityError):
        await provider.async_book("tok-wash-1")


async def test_reservation_quotas_are_per_category() -> None:
    """Bookings5 lists one quota per machine category, not one per account."""
    provider = _provider()
    await provider.async_connect()
    snapshot = await provider.async_fetch_snapshot()

    rules = snapshot.reservation_rules_for("testvej_1")
    assert [rule.label for rule in rules] == ["Vaskemaskine 2 - 6", "Vaskemaskine 7"]

    range_rule, single_rule = rules
    assert range_rule.scope is ReservationScope.CATEGORY
    assert range_rule.remaining == 2, "the row says how many are left"
    assert range_rule.limit is None, "no maximum is stated, so none is invented"
    assert range_rule.exhausted is False
    assert set(range_rule.machine_ids) == {"tok-wash-2"}, "washers 2-6, not the dryers"

    assert single_rule.remaining == 0
    assert single_rule.exhausted is True
    assert single_rule.machine_ids == (), "no machine called 7 in the fixture"


async def test_reservation_quotas_belong_to_the_right_venue() -> None:
    """A rule for another location must not leak into this venue."""
    provider = _provider()
    await provider.async_connect()
    snapshot = await provider.async_fetch_snapshot()
    assert snapshot.reservation_rules_for("some_other_venue") == ()


def test_category_labels_cover_machines_by_number() -> None:
    """Ranges and single numbers select machines by their number, not by text."""
    from custom_components.laundry_hub.providers.kombine_flex import _label_covers

    assert _label_covers("Vaskemaskine 2 - 6", "Vaskemaskine 5")
    assert not _label_covers("Vaskemaskine 2 - 6", "Vaskemaskine 7")
    assert _label_covers("Vaskemaskine 7", "Vaskemaskine 7")
    assert not _label_covers("Vaskemaskine 7", "Tørretumbler 7")


# -- parsing helpers -----------------------------------------------------
@pytest.mark.parametrize(
    ("raw", "remaining", "expected"),
    [
        ("Fri", None, MachineState.AVAILABLE),
        ("Optaget", timedelta(minutes=36), MachineState.RUNNING),
        ("Ledig", None, MachineState.AVAILABLE),
        ("Ude af drift", None, MachineState.OFFLINE),
        ("I stykker", None, MachineState.OUT_OF_ORDER),
        ("Færdig", None, MachineState.FINISHED),
        ("færdig", None, MachineState.FINISHED),
        ("Something new", timedelta(minutes=5), MachineState.RUNNING),
        ("Something new", None, MachineState.UNKNOWN),
    ],
)
def test_state_mapping(raw: str, remaining: timedelta | None, expected: MachineState) -> None:
    """Danish status words map directly; unknown words fall back to the timer."""
    assert KombineFlexProvider._map_state(raw, remaining) is expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Resttid 36 minutter", timedelta(minutes=36)),
        ("Resttid 1 time 5 minutter", timedelta(hours=1, minutes=5)),
        ("Resttid 2 timer", timedelta(hours=2)),
        ("Remaining 12 minutes", timedelta(minutes=12)),
        ("12:30", timedelta(minutes=12, seconds=30)),
        ("", None),
        ("ingen tid", None),
    ],
)
def test_remaining_parsing(text: str, expected: timedelta | None) -> None:
    """The vendor phrases remaining time in Danish and English."""
    assert KombineFlexProvider._parse_remaining(text) == expected


def test_balance_parsing_handles_danish_decimals_and_negative_values() -> None:
    """The live payload says "-12,00 kr." and must not become 1200."""
    provider = _provider()
    home = load_json("kombine/home3.json")
    home["Sections"][0]["Rows"][0]["Columns2"]["Cells"] = ["Nuværende saldo:", "-1.234,50 kr."]
    account = provider._parse_account_summary(home)
    assert account.balance == Decimal("-1234.50")
    assert account.currency == "DKK"


# -- programme / my-runs ------------------------------------------------
@pytest.mark.parametrize(
    ("process", "program", "temperature"),
    [
        ("Resttid 36 minutter", None, None),
        ("Resttid 1 time 5 minutter", None, None),
        ("Kulørt 60° · Resttid 12 minutter", "Kulørt 60°", 60),
        ("Finvask 30 grader, Resttid 8 minutter", "Finvask 30 grader", 30),
        ("Strygeprogram", "Strygeprogram", None),
        ("60°", None, 60),
        ("", None, None),
    ],
)
def test_programme_is_read_from_the_process_field(
    process: str, program: str | None, temperature: int | None
) -> None:
    """Only what the field actually contains is reported."""
    assert KombineFlexProvider._parse_program(process) == (program, temperature)


def test_my_run_needs_a_reservation_that_covers_now() -> None:
    """A machine is only marked as mine while one of my reservations covers now."""
    from dataclasses import replace

    from custom_components.laundry_hub.provider import Reservation
    from custom_components.laundry_hub.providers.kombine_flex import _mark_my_runs

    snapshot_machines = (
        Machine(
            id="tok-wash-1",
            name="Vaskemaskine 1",
            venue_id="testvej_1",
            kind=MachineKind.WASHER,
            state=MachineState.RUNNING,
        ),
    )
    now = datetime.now(UTC)
    active = Reservation(
        id="r1",
        venue_id="testvej_1",
        start=now - timedelta(minutes=10),
        end=now + timedelta(minutes=50),
        machine_id="tok-wash-1",
    )
    past = replace(active, id="r2", start=now - timedelta(hours=3), end=now - timedelta(hours=1))

    assert _mark_my_runs(snapshot_machines, ())[0].booked_by_me is False
    assert _mark_my_runs(snapshot_machines, (active,))[0].booked_by_me is True
    assert _mark_my_runs(snapshot_machines, (past,))[0].booked_by_me is False


def test_programme_capability_is_advertised() -> None:
    """The sensor platform only creates programme sensors when this is True."""
    assert _provider().capabilities.machine_programs is True
