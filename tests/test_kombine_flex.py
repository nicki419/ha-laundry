"""Tests for the Kombine Flex provider (Nortec e-vaskeri), v5 API.

The flow and payload shapes here come from a real e-vaskeri account: the service
enables the *v5* API, whose login is a three-step handshake and whose responses
are UI descriptions (sections → rows → units/cells) rather than domain objects.
Fixtures are the recorded responses with the venue and account texts replaced.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import parse_qs, quote_plus, urlsplit
from zoneinfo import ZoneInfo

import pytest
from freezegun import freeze_time
from support import FakeResponse, FakeSession, kombine_session, load_json

from custom_components.laundry_hub.provider import (
    LaundryAuthError,
    LaundryBookingError,
    LaundryConnectionError,
    LaundryNotFoundError,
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


@pytest.mark.parametrize("session_value", ['"newly-issued-token"', '["newly-issued-token"]'])
async def test_failed_action_is_not_replayed_or_logged_with_tokens(session_value: str) -> None:
    """An ambiguous response must not trigger a second booking attempt."""
    token = "action+token/1"
    encoded = quote_plus(token)
    body = f'{{"error": "Temporary failure: {encoded}", "Session": {session_value}}}'
    session = FakeSession(responses={"User/BookingMore4": body}, status=503)
    provider = KombineFlexProvider(CONFIG, session=session)
    with (
        patch("custom_components.laundry_hub.providers.kombine_flex.sleep") as delay,
        pytest.raises(LaundryConnectionError) as raised,
    ):
        await provider._get("User/BookingMore4", session=token, action_result=106)
    delay.assert_not_awaited()
    assert _operations(session) == ["BookingMore4"]
    message = str(raised.value)
    assert "User/BookingMore4 failed (HTTP 503); body=" in message
    assert "Temporary failure: [redacted]" in message
    assert token not in message and encoded not in message and "newly-issued-token" not in message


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


@pytest.mark.parametrize("confirmed", [True, False])
@freeze_time("2026-11-30")
async def test_booking_selects_the_machine_token_and_returns_the_vendor_turn(
    confirmed: bool,
) -> None:
    """A group turn selects one machine, not the whole category."""
    session = kombine_session(**{"Location/Calendar5": load_json("kombine/calendar5.json")})
    get = session.get

    async def route(url, **kwargs):
        query = parse_qs(urlsplit(url).query)
        if "/User/BookingMore4/" in url:
            token = query["session"][0]
            assert token in ("turn-token", "book-token-2")
            fixture = "booked" if token == "book-token-2" and confirmed else "choices"
            session.responses["User/BookingMore4"] = load_json(
                f"kombine/booking_more4_{fixture}.json"
            )
        if "/Location/Calendar5/" in url:
            assert query["date"] == ["2026-12-07"]
            assert query["days"] == ["1"]
            assert query["calendarid"] == ["1"]
        return await get(url, **kwargs)

    provider = KombineFlexProvider(CONFIG, session=session)
    session.get = route
    await provider.async_connect()
    pending = provider.async_book(
        "tok-wash-2", venue_id="testvej_1", start=_BOOKING_START, duration=timedelta(hours=3)
    )
    if not confirmed:
        with pytest.raises(LaundryBookingError, match="not confirmed"):
            await pending
        return
    reservation = await pending
    assert provider.capabilities.booking
    assert reservation.machine_id == "tok-wash-2"
    assert reservation.machine_name == "Vaskemaskine 2"
    assert reservation.venue_id == "testvej_1"
    assert reservation.start == _BOOKING_START
    assert reservation.end == _BOOKING_START + timedelta(hours=2)
    assert reservation.can_cancel
    assert provider.session_id == "user-session-1"


_BOOKING_START = datetime(2026, 12, 7, 6, tzinfo=UTC)
_RESERVATION_ID = "testvej_1:tok-wash-2:2026-12-07T06:00:00+00:00"


@freeze_time("2026-11-30")
async def test_single_unit_turn_reuses_calendar_path_with_action_token() -> None:
    booked = load_json("kombine/calendar5_booked.json")
    page = load_json("kombine/calendar5_booked.json")
    page["Return"] = 100
    calendar = page["Sections"][0]["Rows"][0]["Calendar"]
    calendar["CalendarId"] = 1
    calendar["Units"] = [{"UnitId": 2, "Text": "Vaskemaskine 2"}]
    turn = calendar["Days"][0]["Turns"][0]
    turn.update(Type=0, Occupied=[0], Session=["single-unit-token"], Pct=0)
    session = kombine_session(**{"Location/Calendar5": page})
    get = session.get

    async def route(url, **kwargs):
        if "/Location/Calendar5/" in url:
            query = parse_qs(urlsplit(url).query)
            if query["session"] == ["single-unit-token"]:
                assert query["date"] == ["2026-12-07"]
                assert query["calendarid"] == ["1"]
                session.responses["Location/Calendar5"] = booked
        return await get(url, **kwargs)

    session.get = route
    provider = KombineFlexProvider(CONFIG, session=session)
    await provider.async_connect()
    reservation = await provider.async_book("tok-wash-2", start=_BOOKING_START)
    assert reservation.id == _RESERVATION_ID
    assert _operations(session)[-2:] == ["Calendar5", "Calendar5"]


@freeze_time("2026-11-30")
async def test_closed_turn_does_not_send_an_action_request() -> None:
    calendar = load_json("kombine/calendar5.json")
    calendar["Sections"][0]["Rows"][0]["Calendar"]["Days"][0]["Turns"][0]["Type"] = 3
    session = kombine_session(**{"Location/Calendar5": calendar})
    provider = KombineFlexProvider(CONFIG, session=session)
    await provider.async_connect()
    with pytest.raises(LaundryBookingError, match="available"):
        await provider.async_book("tok-wash-2", start=_BOOKING_START)
    assert _operations(session)[-1] == "Calendar5"


@freeze_time("2026-11-30")
async def test_cancellation_resolves_a_fresh_account_action_token() -> None:
    session = kombine_session(
        **{
            "User/Bookings5": load_json("kombine/bookings5_with_reservation.json"),
            "User/Bookings4": load_json("kombine/bookings4_cancelled.json"),
        }
    )
    provider = KombineFlexProvider(CONFIG, session=session)
    await provider.async_connect()
    await provider.async_cancel(_RESERVATION_ID, venue_id="testvej_1")
    assert provider.capabilities.cancellation
    assert _operations(session)[-1] == "Bookings4"
    assert parse_qs(urlsplit(session.calls[-1]["url"]).query)["session"] == ["cancel-token"]
    assert provider.session_id == "user-session-1"
    with pytest.raises(LaundryNotFoundError):
        await provider.async_cancel(_RESERVATION_ID, venue_id="other_venue")
    assert _operations(session).count("Bookings4") == 1


@freeze_time("2026-11-30")
async def test_cancellation_recovers_when_the_account_read_has_an_empty_body(monkeypatch) -> None:
    async def no_sleep(_seconds):
        pass

    monkeypatch.setattr("custom_components.laundry_hub.providers.kombine_flex.sleep", no_sleep)
    session = kombine_session(
        **{
            "User/Bookings5": load_json("kombine/bookings5_with_reservation.json"),
            "User/Bookings4": load_json("kombine/bookings4_cancelled.json"),
        }
    )
    get = session.get
    empty = True

    async def route(url, **kwargs):
        nonlocal empty
        if "/User/Bookings5/" in url and empty:
            empty = False
            return FakeResponse("")
        return await get(url, **kwargs)

    session.get = route
    provider = KombineFlexProvider(CONFIG, session=session)
    await provider.async_connect()
    await provider.async_cancel(_RESERVATION_ID)
    assert _operations(session)[-2:] == ["Bookings5", "Bookings4"]


@freeze_time("2026-11-30")
async def test_snapshot_lists_own_bookings_without_exposing_action_tokens() -> None:
    session = kombine_session(
        **{
            "User/Bookings5": load_json("kombine/bookings5_with_reservation.json"),
        }
    )
    provider = KombineFlexProvider(CONFIG, session=session)
    await provider.async_connect()
    snapshot = await provider.async_fetch_snapshot()
    assert provider.capabilities.reservations_included_in_snapshot
    (reservation,) = snapshot.reservations
    assert reservation.id == _RESERVATION_ID
    assert reservation.start == _BOOKING_START
    assert reservation.end == _BOOKING_START + timedelta(hours=2)
    assert "cancel-token" not in repr(reservation)


@pytest.mark.parametrize("variant", ["tomorrow", "weekday", "no-label", "unknown-machine"])
@freeze_time("2026-11-30T19:00:00Z")
async def test_upcoming_date_is_independent_of_label_and_board_match(variant, caplog) -> None:
    bookings = load_json("kombine/bookings5_with_reservation.json")
    row = load_json("kombine/upcoming_reservation_variants.json")[variant]
    bookings["Sections"][0] = {
        "Name": None,
        "Title": "Dine kommende reservationer",
        "Rows": [row],
    }
    live = load_json("kombine/live5.json")
    live["Sections"][0]["Rows"][0]["Units"].append(
        {"SVG": "unit5/tok-wash-3", "Text": " Vaskemaskine 3 ", "Status": "Fri"}
    )
    session = kombine_session(**{"User/Bookings5": bookings, "Location/Live5": live})
    provider = KombineFlexProvider(CONFIG, session=session)
    await provider.async_connect()
    snapshot = await provider.async_fetch_snapshot()
    assert [(rule.label, rule.remaining) for rule in snapshot.reservation_rules] == [
        ("Vaskemaskine 2 - 6", 1),
        ("Vaskemaskine 7", 2),
    ]
    (reservation,) = snapshot.reservations
    expected_day = 2 if variant == "weekday" else 1
    tz = ZoneInfo("Europe/Copenhagen")
    assert reservation.start.astimezone(tz).isoformat() == f"2026-12-0{expected_day}T17:00:00+01:00"
    assert reservation.end.astimezone(tz).isoformat() == f"2026-12-0{expected_day}T19:00:00+01:00"
    assert reservation.venue_id == "testvej_1"
    assert reservation.can_cancel is True
    token = row["Book"]["Session"]
    assert reservation.extra["session"] == token
    assert token not in repr(reservation) and token not in caplog.text
    if variant == "unknown-machine":
        assert reservation.machine_name == "Vaskemaskine ukendt"
        assert reservation.machine_id is None
        assert "Vaskemaskine ukendt" in caplog.text
        machine_key = "Vaskemaskine ukendt"
    else:
        assert reservation.machine_name == "Vaskemaskine 3"
        assert reservation.machine_id == "tok-wash-3"
        machine_key = "tok-wash-3"
    assert reservation.id == f"testvej_1:{machine_key}:2026-12-0{expected_day}T16:00:00+00:00"


def _washer_6_session(*, second_venue=False):
    upcoming = load_json("kombine/upcoming_reservations.json")
    bookings = load_json("kombine/bookings5.json")
    bookings["Sections"].insert(0, upcoming)
    live = load_json("kombine/live5.json")
    live["Sections"][0]["Rows"][0]["Units"].append(
        {"SVG": "unit5/tok-wash-6", "Text": "Vaskemaskine 6", "Status": "Fri"}
    )
    if second_venue:
        live["Sections"].append({"Name": "LiveL43", "Title": "Testvej 2", "Rows": []})
    session = kombine_session(**{"User/Bookings5": bookings, "Location/Live5": live})
    return session, upcoming


@pytest.mark.parametrize(
    ("label", "day", "month", "first", "last", "expected"),
    [
        ("i dag", 30, "november", None, None, date(2026, 11, 30)),
        ("i aften", None, None, None, None, date(2026, 11, 30)),
        ("i morgen aften", None, "december", None, None, date(2026, 12, 1)),
        ("i overmorgen", 2, None, None, None, date(2026, 12, 2)),
        ("ukendt", 1, "december", None, None, date(2026, 12, 1)),
        ("i dag", 1, "december", None, None, date(2026, 12, 1)),
        ("onsdag den", 1, "december", None, date(2028, 1, 4), date(2027, 12, 1)),
        ("onsdag den", 1, "december", None, date(2026, 12, 31), date(2026, 12, 1)),
        (None, 1, "januar", None, None, date(2027, 1, 1)),
        (None, 1, "december", date(2027, 11, 30), date(2027, 12, 31), date(2027, 12, 1)),
        ("i morgen", 1, "december", None, date(2026, 11, 30), None),
        ("i morgen", 31, "november", None, None, None),
    ],
)
def test_reservation_date_resolution_uses_bounded_absolute_candidates(
    label, day, month, first, last, expected
) -> None:
    from custom_components.laundry_hub.providers.kombine_flex import _upcoming_date

    book = {"DayName": label, "Day": day, "Month": month}
    assert _upcoming_date(book, date(2026, 11, 30), first, last) == expected


@freeze_time("2026-11-30T00:00:00Z")
async def test_unresolvable_reservation_warns_with_row_details_but_not_token(caplog) -> None:
    session, upcoming = _washer_6_session()
    upcoming["Rows"][0]["Book"].update(DayName="ukendt", Day=32)
    provider = KombineFlexProvider(CONFIG, session=session)
    await provider.async_connect()
    snapshot = await provider.async_fetch_snapshot()
    assert not snapshot.reservations
    assert "Vaskemaskine 6" in caplog.text and "Day=32" in caplog.text
    assert "fixture-cancel-washer-6" not in caplog.text
    assert snapshot.reservation_rules[0].remaining == 2


@freeze_time("2026-11-30T00:00:00Z")
async def test_snapshot_bounds_reservation_to_the_matched_machines_calendar() -> None:
    session, upcoming = _washer_6_session()
    upcoming["Rows"][0]["Book"].update(DayName=None, Day=1)
    for calendar in session.responses["Location/Calendar4"]["Calendars"]:
        if calendar["CalendarId"] == 1:
            calendar.update(From="2027-11-30", To="2028-01-04")
    provider = KombineFlexProvider(CONFIG, session=session)
    await provider.async_connect()
    snapshot = await provider.async_fetch_snapshot()
    (reservation,) = snapshot.reservations
    assert reservation.start == datetime(2027, 12, 1, 12, tzinfo=UTC)
    assert snapshot.reservation_rules[0].remaining == 2


@freeze_time("2026-11-30")
async def test_upcoming_reservation_maps_machine_utc_times_and_keeps_quotas() -> None:
    session, _ = _washer_6_session()
    provider = KombineFlexProvider(CONFIG, session=session)
    await provider.async_connect()
    snapshot = await provider.async_fetch_snapshot()

    (reservation,) = snapshot.reservations
    assert reservation.machine_name == "Vaskemaskine 6"
    assert reservation.machine_id == "tok-wash-6"
    assert reservation.venue_id == "testvej_1"
    assert reservation.start == datetime(2026, 12, 2, 12, tzinfo=UTC)
    assert reservation.end == datetime(2026, 12, 2, 14, tzinfo=UTC)
    assert reservation.id == "testvej_1:tok-wash-6:2026-12-02T12:00:00+00:00"
    assert reservation.can_cancel
    assert reservation.extra["session"] == "fixture-cancel-washer-6"
    assert "fixture-cancel-washer-6" not in repr(reservation)
    assert [(rule.label, rule.remaining) for rule in snapshot.reservation_rules] == [
        ("Vaskemaskine 2 - 6", 2),
        ("Vaskemaskine 7", 0),
    ]


@freeze_time("2026-11-30")
async def test_cancel_uses_fresh_token_for_snapshot_id_without_venue_hint() -> None:
    session, upcoming = _washer_6_session(second_venue=True)
    upcoming.pop("Description")
    session.responses["User/Bookings4"] = load_json("kombine/bookings4_cancelled.json")
    provider = KombineFlexProvider(CONFIG, session=session)
    await provider.async_connect()
    (reservation,) = (await provider.async_fetch_snapshot()).reservations

    upcoming["Rows"][0]["Book"]["Session"] = ["fixture-fresh-washer-6"]
    await provider.async_cancel(reservation.id)
    assert _operations(session)[-1] == "Bookings4"
    assert parse_qs(urlsplit(session.calls[-1]["url"]).query)["session"] == [
        "fixture-fresh-washer-6"
    ]
    assert provider.session_id == "user-session-1"


@pytest.mark.parametrize("has_token", [True, False])
@freeze_time("2026-11-30")
async def test_upcoming_reservation_without_cancel_action_is_read_only(has_token: bool) -> None:
    session, upcoming = _washer_6_session()
    book = upcoming["Rows"][0]["Book"]
    book.update(Text="Reservation", CalendarId=None)
    if not has_token:
        book.pop("Session")
    book.pop("Occupied")
    provider = KombineFlexProvider(CONFIG, session=session)
    await provider.async_connect()
    (reservation,) = (await provider.async_fetch_snapshot()).reservations

    assert not reservation.can_cancel
    assert reservation.extra.get("session") == book.get("Session")
    with pytest.raises(LaundryNotFoundError):
        await provider.async_cancel(reservation.id)
    assert "Bookings4" not in _operations(session)


@freeze_time("2026-11-30")
async def test_cancel_unknown_reservation_id_does_not_call_vendor_action() -> None:
    session, _ = _washer_6_session()
    provider = KombineFlexProvider(CONFIG, session=session)
    await provider.async_connect()
    with pytest.raises(LaundryNotFoundError):
        await provider.async_cancel("unknown-id")
    assert "Bookings4" not in _operations(session)


async def test_summary_row_without_a_calendar_is_not_a_quota() -> None:
    """Bookings5 adds a "Ny reservation" row that carries no CalendarId."""
    provider = _provider()
    await provider.async_connect()
    snapshot = await provider.async_fetch_snapshot()
    labels = [rule.label for rule in snapshot.reservation_rules]
    assert labels == ["Vaskemaskine 2 - 6", "Vaskemaskine 7"], labels
    assert all(rule.extra.get("calendar_id") is not None for rule in snapshot.reservation_rules)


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


# -- history and schedule ----------------------------------------------
async def test_finished_runs_become_history() -> None:
    """User/Messages1 is the account's own run history, per machine."""
    provider = _provider()
    await provider.async_connect()
    snapshot = await provider.async_fetch_snapshot()

    machines = {m.name: m for m in snapshot.machines}
    assert machines["Vaskemaskine 1"].extra.get("history") in (None, []), (
        "a machine this account never used has no history"
    )

    # The fixture notifies about "Vaskemaskine 2" and "Tørretumbler 3 & 4".
    entries = machines["Vaskemaskine 2"].extra.get("history") or []
    assert entries, "the notification about Vaskemaskine 2 must land on it"
    assert entries[0]["kind"] == "finished"
    assert entries[0]["at"].startswith("2026-11-29T17:54"), "18:54 local is 17:54 UTC"


def test_notification_titles_parse_danish_dates() -> None:
    """The vendor writes "i går, 29.  november kl. 18:54" in local time."""
    from zoneinfo import ZoneInfo

    from custom_components.laundry_hub.providers.kombine_flex import _parse_danish_stamp

    tz = ZoneInfo("Europe/Copenhagen")
    parsed = _parse_danish_stamp("i går, 29.  november kl. 18:54", tz)
    assert parsed is not None and parsed.tzinfo is not None
    assert (parsed.year, parsed.month, parsed.day) == (2026, 11, 29)
    assert (parsed.hour, parsed.minute) == (17, 54), "18:54 CET is 17:54 UTC"
    assert _parse_danish_stamp("no time here", tz) is None


async def test_calendar_slots_say_booked_or_free() -> None:
    """Location/Calendar4 turns give the booked/free schedule per machine."""
    provider = _provider()
    await provider.async_connect()
    snapshot = await provider.async_fetch_snapshot()

    washers = {m.name: m for m in snapshot.machines}
    slots = washers["Vaskemaskine 2"].extra.get("slots") or []
    assert slots, "bookable washers get their schedule"
    # Opening is 07:00 local, turns are two hours; the first open turn is 09:00.
    assert slots[0]["start"] == "2026-12-05T08:00:00+00:00", "09:00 CET is 08:00 UTC"
    assert slots[0]["taken"] is False
    assert slots[1]["taken"] is True, "second turn is booked for washer 2"

    # Washer 2's third turn (11:00 CET) is booked too, so its taken flags read
    # false, true, true — the schedule is per unit, not per calendar.
    assert [slot["taken"] for slot in slots[:3]] == [False, True, True]

    dryers = {m.name: m for m in snapshot.machines if m.kind is MachineKind.DRYER}
    assert all(not (m.extra.get("slots") or []) for m in dryers.values()), (
        "dryers have no booking calendar, so no schedule is invented"
    )


async def test_slots_reads_only_requested_calendar_days_and_maps_marks() -> None:
    page = load_json("kombine/calendar5.json")
    calendar = page["Sections"][0]["Rows"][0]["Calendar"]
    day = calendar["Days"][0]
    day["Turns"].extend(
        [
            {"Type": 6, "Duration": 120, "Occupied": [8, 0]},
            {"Type": 7, "Duration": 120, "Occupied": [7, 0]},
        ]
    )
    calendar["Days"].append({**day, "Date": "2026-12-08"})
    calendar["Days"].append({**day, "Date": "2026-12-09"})
    session = kombine_session(**{"Location/Calendar5": page})
    provider = KombineFlexProvider(CONFIG, session=session)
    await provider.async_connect()
    result = await provider.async_slots("tok-wash-2", date(2026, 12, 7), 2)
    assert result == {
        "machine_id": "tok-wash-2",
        "machine_name": "Vaskemaskine 2",
        "from": "2026-11-30",
        "to": "2028-01-04",
        "slots": [
            {
                "start": f"2026-12-{d:02}T{h:02}:00:00+00:00",
                "end": f"2026-12-{d:02}T{h + 2:02}:00:00+00:00",
                "taken": taken,
                "mine": mine,
            }
            for d in (7, 8)
            for h, taken, mine in ((6, False, False), (8, True, False), (10, True, True))
        ],
    }
    assert parse_qs(urlsplit(session.calls[-1]["url"]).query)["days"] == ["2"]


async def test_slots_outside_window_are_empty_without_calendar_query() -> None:
    session = kombine_session()
    provider = KombineFlexProvider(CONFIG, session=session)
    await provider.async_connect()
    result = await provider.async_slots("tok-wash-2", date(2028, 1, 5), 14)
    assert (result["from"], result["to"], result["slots"]) == ("2026-11-30", "2028-01-04", [])
    assert "Calendar5" not in _operations(session)
