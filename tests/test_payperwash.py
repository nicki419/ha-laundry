"""Offline PayPerWash portal and Home Assistant contract tests."""

import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from homeassistant import config_entries
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.laundry_hub.const import CONF_CREDENTIALS, CONF_PROVIDER, DOMAIN
from custom_components.laundry_hub.provider import (
    LaundryAuthError,
    LaundryBookingError,
    LaundryError,
    LaundryNotFoundError,
    MachineKind,
    create_provider,
)

BASE = "https://payperwash.example/PPW0160/"
CONFIG = {
    "base_url": BASE,
    "username": "fixture-user",
    "password": "fixture-password",
    "terminal": "AFD51 Bystævnevej 25-27",
    "timezone": "Europe/Copenhagen",
}
C = "ctl00$ContentPlaceHolder1$"
LOCAL = ZoneInfo("Europe/Copenhagen")
NOW = datetime(2026, 11, 30, 21, 55, tzinfo=UTC)
TERMINAL = f"{C}dgTerminaler$ctl13$ctl00"
VENUE = "afd51_bystaevnevej_25_27"


def fixture(name):
    return (Path(__file__).parent / "fixtures" / "payperwash" / f"{name}.html").read_text()


def form(page, extra=""):
    fields = "".join(
        f'<input type="hidden" name="{key}" value="{page}-{key}">'
        for key in ("__VIEWSTATE", "__VIEWSTATEGENERATOR", "__EVENTVALIDATION")
    )
    return f'<form id="form1">{fields}<input type="hidden" name="ctl00$MessageType" value="ERROR">{extra}</form>'


LOGIN = form("login", f'<input name="{C}tbUsername"><input name="{C}tbPassword">')
PORTAL = form("portal", '<a id="LinkMain"></a>')


class FakeSession:
    def __init__(self, *, login=None, bookings=None, balances=None):
        self.calls = []
        self.closed = False
        self.login = login or ("Booking/TerminalSelector.aspx", fixture("terminal_selector"))
        self.bookings = bookings or ("Booking/BookingMain.aspx", fixture("bookings"))
        self.balances = iter(balances) if balances is not None else None

    async def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        assert url == BASE + "Default.aspx"
        return self.response("Default.aspx", LOGIN)

    async def post(self, url, *, data, **kwargs):
        self.calls.append(("POST", url, data))
        target = data.get("__EVENTTARGET", "")
        if data.get(f"{C}btOK"):
            return self.response(*self.login)
        if target == TERMINAL:
            return self.response("Portal.aspx", PORTAL)
        if target == "ctl00$LinkMain":
            return self.response(*self.bookings)
        if target in ("ctl00$LinkBalance", f"{C}hlNext"):
            html = next(self.balances) if self.balances is not None else fixture("balance")
            return self.response("ELS_DEB/LoadBalance.aspx", html)
        if target == "ctl00$LinkBooking":
            return self.response("Booking/BookingCalendar.aspx", fixture("calendar"))
        raise AssertionError(f"Unexpected postback {target}")

    async def close(self):
        self.closed = True

    @staticmethod
    def response(path, body):
        async def text():
            return body

        return SimpleNamespace(status=200, url=BASE + path, text=text)


async def test_login_posts_credentials_then_selects_exact_terminal():
    transport = FakeSession()
    provider = create_provider("payperwash", CONFIG, session=transport)
    await provider.async_connect()
    get, login, choose = transport.calls
    assert get[:2] == ("GET", BASE + "Default.aspx")
    assert login[:2] == ("POST", BASE + "Default.aspx")
    for key in ("__VIEWSTATE", "__VIEWSTATEGENERATOR", "__EVENTVALIDATION"):
        assert login[2][key] == f"login-{key}"
        assert choose[2][key]
    assert login[2]["ctl00$MessageType"] == "ERROR"
    assert login[2][f"{C}tbUsername"] == CONFIG["username"]
    assert login[2][f"{C}tbPassword"] == CONFIG["password"]
    assert login[2][f"{C}btOK"] == "Log ind"
    assert choose[:2] == ("POST", BASE + "Booking/TerminalSelector.aspx")
    assert choose[2]["__EVENTTARGET"] == TERMINAL
    assert choose[2]["__EVENTARGUMENT"] == ""
    assert choose[2]["__VIEWSTATE"] == "fixture-terminal_selector-__viewstate"
    assert f"{C}tbPassword" not in choose[2]


async def test_login_redirect_uses_get_on_the_same_session_without_forwarding_credentials():
    class RedirectSession(FakeSession):
        async def get(self, url, **kwargs):
            if url == BASE + "Default.aspx":
                return await super().get(url, **kwargs)
            self.calls.append(("GET", url, kwargs))
            assert url == BASE + "Booking/TerminalSelector.aspx"
            return self.response("Booking/TerminalSelector.aspx", fixture("terminal_selector"))

        async def post(self, url, *, data, **kwargs):
            if data.get(f"{C}btOK"):
                self.calls.append(("POST", url, data))
                assert kwargs["allow_redirects"] is False
                return SimpleNamespace(
                    status=302,
                    headers={"Location": "Booking/TerminalSelector.aspx"},
                    release=lambda: None,
                )
            return await super().post(url, data=data, **kwargs)

    session = RedirectSession()
    provider = create_provider("payperwash", CONFIG, session=session)
    await provider.async_connect()
    assert [call[0] for call in session.calls] == ["GET", "POST", "GET", "POST"]
    assert "data" not in session.calls[2][2]
    assert session.calls[3][2]["__EVENTTARGET"] == TERMINAL


async def test_cross_origin_redirect_is_not_followed():
    class RedirectSession(FakeSession):
        async def post(self, url, *, data, **kwargs):
            self.calls.append(("POST", url, data))
            return SimpleNamespace(
                status=302,
                headers={"Location": "https://different.example/Booking/TerminalSelector.aspx"},
                release=lambda: None,
            )

    session = RedirectSession()
    provider = create_provider("payperwash", CONFIG, session=session)
    with pytest.raises(LaundryError, match=r"TerminalSelector\.aspx: redirect left"):
        await provider.async_connect()
    assert [call[0] for call in session.calls] == ["GET", "POST"]


async def test_login_failure_is_auth_but_changed_page_is_not():
    for response, error, message in (
        (("Default.aspx", LOGIN), LaundryAuthError, "login"),
        (
            ("Booking/TerminalSelector.aspx", "<html>changed</html>"),
            LaundryError,
            "TerminalSelector.aspx",
        ),
    ):
        provider = create_provider("payperwash", CONFIG, session=FakeSession(login=response))
        with pytest.raises(error, match=message) as raised:
            await provider.async_connect()
        assert type(raised.value) is error


def test_terminal_fixture_resolves_label_and_one_based_index():
    from custom_components.laundry_hub.providers.payperwash_portal import (
        parse_terminals,
        select_terminal,
    )

    terminals = parse_terminals(fixture("terminal_selector"))
    assert len(terminals) == 13
    assert select_terminal(terminals, CONFIG["terminal"]) == select_terminal(terminals, "12")
    assert terminals[11].target == TERMINAL


def test_bookings_fixture_keeps_local_day_group_and_times():
    from custom_components.laundry_hub.providers.payperwash_portal import parse_bookings

    (booking,) = parse_bookings(fixture("bookings"), VENUE, LOCAL, NOW)
    assert booking.venue_id == VENUE
    assert booking.start == datetime(2026, 12, 13, 7, tzinfo=LOCAL)
    assert booking.end == datetime(2026, 12, 13, 11, tzinfo=LOCAL)
    assert booking.machine_name == "VASK"
    assert booking.machine_id is None and booking.can_cancel
    assert booking.id == f"{VENUE}:VASK:2026-12-13T07:00"
    assert booking.id == parse_bookings(fixture("bookings"), VENUE, LOCAL, NOW)[0].id
    assert "__" not in booking.id


@pytest.mark.parametrize(
    "heading",
    ["Du har ikke bestilt noget.", "\n&nbsp;DU HAR&nbsp;IKKE BESTILT NOGET&nbsp;\n"],
)
def test_empty_bookings_fixture_parses_to_no_reservations(heading):
    from custom_components.laundry_hub.providers.payperwash_portal import parse_bookings

    html = fixture("bookings_empty").replace("Du har ikke bestilt noget.", heading)
    assert parse_bookings(html, VENUE, LOCAL, NOW) == ()


@pytest.mark.parametrize(
    ("heading", "error"),
    [
        ("Booking page changed", "unexpected booking count heading"),
        ("Dine nuværende bestillinger ( 2 )", "booking count does not match the listed rows"),
        ("Du har ikke bestilt noget.", "booking count does not match the listed rows"),
    ],
)
def test_bookings_fixture_rejects_unknown_heading_or_mismatched_count(heading, error):
    from custom_components.laundry_hub.providers.payperwash_portal import parse_bookings

    html = fixture("bookings").replace("Dine nuværende bestillinger ( 1 )", heading)
    with pytest.raises(LaundryError, match=rf"BookingMain\.aspx: {error}"):
        parse_bookings(html, VENUE, LOCAL, NOW)


def test_balance_fixture_has_decimal_statement_and_dryer_and_washer_labels():
    from custom_components.laundry_hub.providers.payperwash_portal import parse_balance

    page = parse_balance(fixture("balance"), VENUE, LOCAL)
    account, history = page.account, page.runs
    assert account.balance == Decimal("60.71")
    assert account.currency == "DKK"
    assert [(row.machine, row.price, row.kind) for row in history[:3]] == [
        ("TØR4", Decimal("12.50"), MachineKind.DRYER),
        ("VASK2", Decimal("12.31"), MachineKind.WASHER),
        ("VASK1", Decimal("12.31"), MachineKind.WASHER),
    ]
    assert history[0].started == datetime(2026, 11, 18, 13, 55, 53, tzinfo=LOCAL)
    assert history[0].finished is None


def balance_with_adjustments():
    adjustments = "".join(
        f"<tr><td>2026-11-18</td><td>17:30:00</td><td>{label}</td><td>{amount}</td></tr>"
        for label, amount in (
            ("Laddat saldo från administratör", "-100,00"),
            ("VASK1", "-12,31"),
            ("Vask saldo fra administrator", "50,00"),
        )
    )
    marker = "</tr>\n\n                            </table>"
    return fixture("balance").replace(marker, f"</tr>{adjustments}</table>", 1)


def test_balance_fixture_omits_adjustments_from_runs():
    from custom_components.laundry_hub.providers.payperwash_portal import parse_balance

    page = parse_balance(balance_with_adjustments(), VENUE, LOCAL)
    assert page.account.balance == Decimal("60.71")
    assert len(page.transaction_rows) == 8
    assert len(page.runs) == 5
    assert sum(row.price for row in page.runs if row.price is not None) == Decimal("61.74")


def test_calendar_fixture_retains_the_exact_week_pattern():
    from custom_components.laundry_hub.providers.payperwash_portal import parse_calendar

    group = parse_calendar(fixture("calendar"), VENUE, LOCAL, NOW)
    assert group.venue_id == VENUE
    assert group.name == "VASK"
    assert len(group.slots) == 28
    assert [
        "".join("1" if slot.free else "0" for slot in group.slots[i : i + 4])
        for i in range(0, 28, 4)
    ] == ["0000", "1011", "1110", "1111", "1101", "1111", "0011"]
    assert group.slots[0].start == datetime(2026, 11, 30, 7, tzinfo=LOCAL)
    assert group.slots[-1].end == datetime(2026, 12, 6, 22, tzinfo=LOCAL)


@pytest.mark.parametrize(
    ("parser", "page", "args"),
    [
        ("parse_terminals", "TerminalSelector.aspx", ()),
        ("parse_bookings", "BookingMain.aspx", (VENUE, LOCAL, NOW)),
        ("parse_balance", "LoadBalance.aspx", (VENUE, LOCAL)),
        ("parse_calendar", "BookingCalendar.aspx", (VENUE, LOCAL, NOW)),
    ],
)
def test_parsers_name_changed_pages(parser, page, args):
    from custom_components.laundry_hub.providers import payperwash_portal

    with pytest.raises(LaundryError, match=page):
        getattr(payperwash_portal, parser)("<html>changed</html>", *args)


async def test_portal_snapshot_reads_navigation_in_order_and_bounds_statement(monkeypatch):
    from custom_components.laundry_hub.providers import payperwash

    monkeypatch.setattr(payperwash, "_utcnow", lambda: NOW)
    balance = fixture("balance")
    final = balance.replace("2026-11-18", "2026-11-04").replace(
        'id="hlNext"', 'id="hlNext" aria-disabled="true"'
    )
    session = FakeSession(balances=[balance, final])
    provider = create_provider("payperwash", CONFIG, session=session)
    await provider.async_connect()
    snapshot = await provider.async_fetch_snapshot()
    assert snapshot.venues[0].id == VENUE
    assert snapshot.venues[0].name == CONFIG["terminal"]
    assert not snapshot.machines
    (rule,) = snapshot.reservation_rules
    assert (rule.id, rule.label, rule.scope.value) == ("vask", "VASK", "venue")
    assert rule.remaining is None and rule.limit is None and not rule.exhausted
    assert snapshot.reservations[0].machine_name == "VASK"
    assert snapshot.account.balance == Decimal("60.71")
    assert snapshot.history_prices and any(row.at.day == 4 for row in snapshot.history)
    assert len(snapshot.availability_for(VENUE)[0].slots) == 28
    assert [call[2]["__EVENTTARGET"] for call in session.calls[3:]] == [
        "ctl00$LinkMain",
        "ctl00$LinkBalance",
        f"{C}hlNext",
        "ctl00$LinkBooking",
    ]
    assert [call[1].removeprefix(BASE) for call in session.calls[3:]] == [
        "Portal.aspx",
        "Booking/BookingMain.aspx",
        "ELS_DEB/LoadBalance.aspx",
        "ELS_DEB/LoadBalance.aspx",
    ]


async def test_statement_pages_with_only_adjustments_do_not_block_older_runs(monkeypatch):
    from custom_components.laundry_hub.providers import payperwash

    monkeypatch.setattr(payperwash, "_utcnow", lambda: NOW)
    balance = fixture("balance")
    adjustments = balance.replace("VASK1", "Refund").replace(
        "VASK2", "Laddat saldo från administratör"
    )
    adjustments = adjustments.replace("TØR4", "Adjustment")
    second_page = adjustments.replace("2026-11-18", "2026-11-17")
    last_page = balance.replace('id="hlNext"', 'id="hlNext" aria-disabled="true"')
    session = FakeSession(balances=[adjustments, second_page, last_page])
    provider = create_provider("payperwash", CONFIG, session=session)
    await provider.async_connect()
    snapshot = await provider.async_fetch_snapshot()
    assert len(snapshot.history) == 5
    assert not snapshot.history_truncated


BOOK_PATH = "Booking/BookingMain.aspx"
CAL_PATH = "Booking/BookingCalendar.aspx"
BOOK_START = datetime(2026, 12, 1, 7, tzinfo=LOCAL)
TEST_ID = f"{VENUE}:VASK:2026-12-01T07:00"
CANCEL_FIELD = f"{C}DataGridBookings$ctl03$ctl00"


class ActionSession(FakeSession):
    def __init__(self, *, booking_reply="calendar_booked", add_booking=True, remove_booking=True):
        super().__init__()
        self.booking_reply = booking_reply
        self.add_booking = add_booking
        self.remove_booking = remove_booking

    async def post(self, url, *, data, **kwargs):
        target = data.get("__EVENTTARGET", "")
        if target.startswith("BookPass"):
            self.calls.append(("POST", url, data))
            if self.add_booking:
                self.bookings = (BOOK_PATH, fixture("bookings_two"))
            return self.response(CAL_PATH, fixture(self.booking_reply))
        if CANCEL_FIELD in data:
            self.calls.append(("POST", url, data))
            if self.remove_booking:
                self.bookings = (BOOK_PATH, fixture("bookings"))
            return self.response(*self.bookings)
        return await super().post(url, data=data, **kwargs)


async def test_booking_and_cancellation_round_trip_exact_webforms_controls(monkeypatch):
    from custom_components.laundry_hub.providers import payperwash

    monkeypatch.setattr(payperwash, "_utcnow", lambda: NOW)
    session = ActionSession()
    provider = create_provider("payperwash", CONFIG, session=session)
    await provider.async_connect()
    assert provider.capabilities.booking and provider.capabilities.cancellation
    booked = await provider.async_book("VASK", venue_id=VENUE, start=BOOK_START.astimezone(UTC))
    assert booked.id == TEST_ID
    assert booked.can_cancel and booked.start == BOOK_START
    assert session.calls[-2] == (
        "POST",
        BASE + CAL_PATH,
        {
            "__EVENTTARGET": "BookPass1,1,1,",
            "__EVENTARGUMENT": "1,1,1,",
            "__VIEWSTATE": "fixture-calendar-__viewstate",
            "__VIEWSTATEGENERATOR": "D7E5A4EE",
            "__EVENTVALIDATION": "fixture-calendar-__eventvalidation",
            "ctl00$MessageType": "ERROR",
        },
    )
    assert session.calls[-1][2]["__EVENTTARGET"] == "ctl00$LinkMain"
    await provider.async_cancel(booked.id, venue_id=VENUE)
    assert session.calls[-2] == (
        "POST",
        BASE + BOOK_PATH,
        {
            "__EVENTTARGET": "",
            "__EVENTARGUMENT": "",
            CANCEL_FIELD: "Afbestille",
            "__VIEWSTATE": "two-__VIEWSTATE",
            "__VIEWSTATEGENERATOR": "two-__VIEWSTATEGENERATOR",
            "__EVENTVALIDATION": "two-__EVENTVALIDATION",
            "ctl00$MessageType": "ERROR",
        },
    )
    assert session.calls[-1][2]["__EVENTTARGET"] == "ctl00$LinkMain"


async def test_booking_redirect_is_verified_with_fresh_account_and_calendar_reads(monkeypatch):
    from custom_components.laundry_hub.providers import payperwash

    monkeypatch.setattr(payperwash, "_utcnow", lambda: NOW)

    class RedirectActionSession(ActionSession):
        async def get(self, url, **kwargs):
            if url == BASE + BOOK_PATH:
                self.calls.append(("GET", url, kwargs))
                return self.response(*self.bookings)
            if url == BASE + "Booking/BookingResult.aspx":
                self.calls.append(("GET", url, kwargs))
                return self.response("Booking/BookingResult.aspx", "<p>Result page</p>")
            return await super().get(url, **kwargs)

        async def post(self, url, *, data, **kwargs):
            target = data.get("__EVENTTARGET", "")
            if target.startswith("BookPass"):
                self.calls.append(("POST", url, data))
                self.bookings = (BOOK_PATH, fixture("bookings_two"))
                return SimpleNamespace(
                    status=302, headers={"Location": "BookingResult.aspx"}, release=lambda: None
                )
            if target == "ctl00$LinkBooking" and self.bookings[1] == fixture("bookings_two"):
                self.calls.append(("POST", url, data))
                return self.response(CAL_PATH, fixture("calendar_booked"))
            return await super().post(url, data=data, **kwargs)

    session = RedirectActionSession()
    provider = create_provider("payperwash", CONFIG, session=session)
    await provider.async_connect()
    assert (await provider.async_book("VASK", venue_id=VENUE, start=BOOK_START)).id == TEST_ID
    assert [call[:2] for call in session.calls[-4:]] == [
        ("POST", BASE + CAL_PATH),
        ("GET", BASE + "Booking/BookingResult.aspx"),
        ("GET", BASE + BOOK_PATH),
        ("POST", BASE + BOOK_PATH),
    ]
    assert session.calls[-1][2]["__EVENTTARGET"] == "ctl00$LinkBooking"


@pytest.mark.parametrize(("delta", "direction"), [(-7, "Next"), (7, "Previous")])
async def test_booking_pages_to_the_requested_week_before_resolving_slot(
    monkeypatch, delta, direction
):
    from custom_components.laundry_hub.providers import payperwash

    monkeypatch.setattr(payperwash, "_utcnow", lambda: NOW)
    original = fixture("calendar")
    first_day = datetime(2026, 11, 30) + timedelta(days=delta)
    month = "Nov" if delta < 0 else "Dec"
    shifted = original.replace("fixture-calendar-", "fixture-shifted-")
    shifted = re.sub(
        r'(id="lbCalendarDag([0-6])"[^>]*>\w+<br>)\d+',
        lambda match: match[1] + str((first_day + timedelta(days=int(match[2]))).day),
        shifted.replace(">Nov</span>", f">{month}</span>"),
    )
    pager = f"{C}btCalendar{direction}"

    class PagingSession(ActionSession):
        async def post(self, url, *, data, **kwargs):
            target = data.get("__EVENTTARGET", "")
            if target == "ctl00$LinkBooking" or target == pager:
                self.calls.append(("POST", url, data))
                return self.response(
                    CAL_PATH, shifted if target == "ctl00$LinkBooking" else original
                )
            return await super().post(url, data=data, **kwargs)

    session = PagingSession()
    provider = create_provider("payperwash", CONFIG, session=session)
    await provider.async_connect()
    assert (await provider.async_book("VASK", venue_id=VENUE, start=BOOK_START)).id == TEST_ID
    assert session.calls[-3][1:] == (
        BASE + CAL_PATH,
        {
            "__EVENTTARGET": pager,
            "__EVENTARGUMENT": "",
            "__VIEWSTATE": "fixture-shifted-__viewstate",
            "__VIEWSTATEGENERATOR": "D7E5A4EE",
            "__EVENTVALIDATION": "fixture-shifted-__eventvalidation",
            "ctl00$MessageType": "ERROR",
        },
    )
    assert session.calls[-2][2]["__VIEWSTATE"] == "fixture-calendar-__viewstate"


async def test_slots_pages_forward_and_clips_requested_dates(monkeypatch):
    from custom_components.laundry_hub.providers import payperwash

    monkeypatch.setattr(payperwash, "_utcnow", lambda: NOW)
    next_week = re.sub(
        r'(id="lbCalendarDag([0-6])"[^>]*>\w+<br>)\d+',
        lambda match: match[1] + str(7 + int(match[2])),
        fixture("calendar").replace(">Nov</span>", ">Dec</span>"),
    ).replace('id="btCalendarNext"', 'id="btCalendarNext" disabled')
    pager = f"{C}btCalendarNext"

    class PagingSession(FakeSession):
        async def post(self, url, *, data, **kwargs):
            if data.get("__EVENTTARGET") == pager:
                self.calls.append(("POST", url, data))
                assert data["__VIEWSTATE"] == "fixture-calendar-__viewstate"
                return self.response(CAL_PATH, next_week)
            return await super().post(url, data=data, **kwargs)

    session = PagingSession()
    provider = create_provider("payperwash", CONFIG, session=session)
    await provider.async_connect()
    result = await provider.async_slots("vask", date(2026, 12, 6), 2, venue_id=VENUE)
    assert (result["from"], result["to"], result["has_next"]) == ("2026-11-30", "2026-12-13", False)
    assert [turn["start"][:10] for turn in result["slots"]] == ["2026-12-06"] * 4 + [
        "2026-12-07"
    ] * 4
    assert [call[2]["__EVENTTARGET"] for call in session.calls[3:]] == [
        "ctl00$LinkBooking",
        pager,
        "ctl00$LinkMain",
    ]
    with pytest.raises(LaundryNotFoundError, match="group not found"):
        await provider.async_slots("dryer", date(2026, 12, 6), venue_id=VENUE)


async def test_disabled_portal_slot_is_never_posted(monkeypatch):
    from custom_components.laundry_hub.providers import payperwash

    monkeypatch.setattr(payperwash, "_utcnow", lambda: NOW)
    session = ActionSession()
    provider = create_provider("payperwash", CONFIG, session=session)
    await provider.async_connect()
    with pytest.raises(LaundryBookingError, match="Kan ikke bestilles"):
        await provider.async_book("VASK", venue_id=VENUE, start=BOOK_START.replace(hour=11))
    assert not any(
        call[2].get("__EVENTTARGET", "").startswith("BookPass") for call in session.calls
    )


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        ("calendar_refused", "Du har allerede det maksimale antal bestillinger."),
        ("calendar_booked", "did not appear"),
    ],
)
async def test_booking_checks_portal_error_and_account_ownership(monkeypatch, reply, message):
    from custom_components.laundry_hub.providers import payperwash

    monkeypatch.setattr(payperwash, "_utcnow", lambda: NOW)
    session = ActionSession(booking_reply=reply, add_booking=False)
    provider = create_provider("payperwash", CONFIG, session=session)
    await provider.async_connect()
    with pytest.raises(LaundryBookingError, match=message):
        await provider.async_book("VASK", venue_id=VENUE, start=BOOK_START)


async def test_cancelling_last_booking_succeeds_and_refreshes_to_empty(hass, monkeypatch):
    from custom_components.laundry_hub.providers import payperwash

    monkeypatch.setattr(payperwash, "_utcnow", lambda: NOW)
    balance = fixture("balance").replace('id="hlNext"', 'id="hlNext" aria-disabled="true"')
    cancel_field = f"{C}DataGridBookings$ctl02$ctl00"

    class CancelSession(FakeSession):
        async def post(self, url, *, data, **kwargs):
            if cancel_field in data:
                self.calls.append(("POST", url, data))
                assert url == BASE + BOOK_PATH
                assert data[cancel_field] == "Afbestille"
                self.bookings = (BOOK_PATH, fixture("bookings_empty"))
                return self.response(*self.bookings)
            return await super().post(url, data=data, **kwargs)

    session = CancelSession(balances=[balance, balance])
    monkeypatch.setattr(
        "custom_components.laundry_hub.async_create_clientsession", lambda _hass: session
    )
    entry = MockConfigEntry(
        domain=DOMAIN, title="Odense", data={CONF_PROVIDER: "payperwash", CONF_CREDENTIALS: CONFIG}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    coordinator = entry.runtime_data.coordinator
    (booking,) = coordinator.data.reservations

    await hass.services.async_call(
        DOMAIN,
        "cancel",
        {"entry_id": entry.entry_id, "venue_id": VENUE, "reservation_id": booking.id},
        blocking=True,
    )
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done()

    assert coordinator.last_update_success
    assert coordinator.data.reservations == ()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_cancel_does_not_claim_success_when_the_row_remains(monkeypatch):
    from custom_components.laundry_hub.providers import payperwash

    monkeypatch.setattr(payperwash, "_utcnow", lambda: NOW)
    session = ActionSession(remove_booking=False)
    session.bookings = (BOOK_PATH, fixture("bookings_two"))
    provider = create_provider("payperwash", CONFIG, session=session)
    await provider.async_connect()
    with pytest.raises(LaundryBookingError, match="still listed"):
        await provider.async_cancel(TEST_ID, venue_id=VENUE)


async def test_group_services_refresh_availability_and_reservations(hass, monkeypatch):
    from custom_components.laundry_hub.providers import payperwash

    monkeypatch.setattr(payperwash, "_utcnow", lambda: NOW)

    class ServiceSession(ActionSession):
        async def post(self, url, *, data, **kwargs):
            target = data.get("__EVENTTARGET", "")
            if target == "ctl00$LinkBalance":
                balance = fixture("balance").replace(
                    'id="hlNext"', 'id="hlNext" aria-disabled="true"'
                )
                return self.response("ELS_DEB/LoadBalance.aspx", balance)
            if target == "ctl00$LinkBooking" and self.bookings[1] == fixture("bookings_two"):
                return self.response(CAL_PATH, fixture("calendar_booked"))
            return await super().post(url, data=data, **kwargs)

    session = ServiceSession()
    monkeypatch.setattr(
        "custom_components.laundry_hub.async_create_clientsession", lambda _hass: session
    )
    entry = MockConfigEntry(
        domain=DOMAIN, title="Odense", data={CONF_PROVIDER: "payperwash", CONF_CREDENTIALS: CONFIG}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    sensor = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_{VENUE}_next_booking"
    )
    assert hass.states.get(sensor).attributes["groups"][0]["slots"][4]["free"] is True

    async def slots(*, has_next=True):
        data = await hass.services.async_call(
            DOMAIN,
            "slots",
            {"machine_id": "vask", "venue_id": VENUE, "date": "2026-12-01"},
            blocking=True,
            return_response=True,
        )
        assert data["machine_id"] == "vask" and data["machine_name"] == "VASK"
        assert (data["from"], data["to"], data["has_next"]) == (
            "2026-11-30",
            "2026-12-06",
            has_next,
        )
        assert len(data["slots"]) == 4
        return data["slots"]

    free = {
        "start": BOOK_START.isoformat(),
        "end": "2026-12-01T11:00:00+01:00",
        "taken": False,
        "mine": False,
    }
    first, second, *_ = await slots()
    assert first == free
    assert second["taken"] and not second["mine"]
    response = await hass.services.async_call(
        DOMAIN,
        "book",
        {
            "machine_id": "vask",
            "venue_id": VENUE,
            "start": BOOK_START.isoformat(),
        },
        blocking=True,
        return_response=True,
    )
    assert response["reservation_id"] == TEST_ID
    attrs = hass.states.get(sensor).attributes
    assert attrs["groups"][0]["slots"][4]["free"] is False
    assert any(r["id"] == TEST_ID and r["can_cancel"] for r in attrs["bookings"])
    assert (await slots(has_next=False))[0] == {
        **free,
        "taken": True,
        "mine": True,
        "reservation_id": TEST_ID,
    }
    await hass.services.async_call(
        DOMAIN,
        "cancel",
        {
            "entry_id": entry.entry_id,
            "venue_id": VENUE,
            "reservation_id": response["reservation_id"],
        },
        blocking=True,
    )
    # Drain the refresh requested by cancel through HA's normal debouncer.
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
    await hass.async_block_till_done()
    attrs = hass.states.get(sensor).attributes
    assert attrs["groups"][0]["slots"][4]["free"] is True
    assert [r["id"] for r in attrs["bookings"]] == [f"{VENUE}:VASK:2026-12-13T07:00"]
    assert (await slots())[0] == free
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_registered_config_flow_and_group_entities(hass, monkeypatch):
    from custom_components.laundry_hub.providers import payperwash

    monkeypatch.setattr(payperwash, "_utcnow", lambda: NOW)
    balance = balance_with_adjustments().replace('id="hlNext"', 'id="hlNext" aria-disabled="true"')
    account_id = (
        "123456789"  # Simulate the legacy numeric account title without using real credentials.
    )
    credentials = {**CONFIG, "username": account_id, "terminal": "12"}
    monkeypatch.setattr(
        "custom_components.laundry_hub.async_create_clientsession",
        lambda _hass: FakeSession(balances=[balance]),
    )
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert any(
        option["value"] == "payperwash"
        for option in next(iter(flow["data_schema"].schema.values())).config["options"]
    )
    creds = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_PROVIDER: "payperwash"}
    )
    assert set(creds["data_schema"].schema) == set(CONFIG)

    flow_session = FakeSession(balances=[balance])
    monkeypatch.setattr(payperwash, "ClientSession", lambda: flow_session)
    venues = await hass.config_entries.flow.async_configure(flow["flow_id"], credentials)
    assert venues["step_id"] == "venues"
    assert flow_session.closed
    assert venues["data_schema"]({})["name"] == CONFIG["terminal"]

    entry = MockConfigEntry(
        domain=DOMAIN,
        title=account_id,
        data={CONF_PROVIDER: "payperwash", CONF_CREDENTIALS: credentials, "name": account_id},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert entry.title == CONFIG["terminal"]
    assert entry.data["name"] == CONFIG["terminal"]
    registry = er.async_get(hass)
    entities = er.async_entries_for_config_entry(registry, entry.entry_id)
    for entity in entities:
        state = hass.states.get(entity.entity_id)
        assert account_id not in entity.entity_id
        assert account_id not in repr(dict(state.attributes))
    assert {e.unique_id.removeprefix(f"{entry.entry_id}_{VENUE}_") for e in entities} == {
        "balance",
        "next_booking",
        "calendar",
        "refresh",
        "cancel_next_booking",
        "vask_reservations_left",
    }
    quota_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_{VENUE}_vask_reservations_left"
    )
    quota = hass.states.get(quota_id)
    assert quota.state == "unknown"
    assert quota.attributes["booking_group_id"] == "vask"
    assert quota.attributes["booking_timezone"] == "Europe/Copenhagen"
    next_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_{VENUE}_next_booking"
    )
    attrs = hass.states.get(next_id).attributes
    assert attrs["venue"] == CONFIG["terminal"]
    assert attrs["bookings"][0]["machine"] == "VASK"
    assert attrs["bookings"][0]["can_cancel"] is True
    assert attrs["booking_available"] is True
    assert len(attrs["history"]) == 5
    assert attrs["history"][0]["price"] == 12.5
    assert attrs["groups"][0]["name"] == "VASK"
    assert attrs["groups"][0]["slots"][4] == {
        "start": "2026-12-01T07:00:00+01:00",
        "end": "2026-12-01T11:00:00+01:00",
        "free": True,
    }
    last_good = entry.runtime_data.coordinator.data
    entry.runtime_data.provider.session.bookings = (
        "Booking/BookingMain.aspx",
        "<html>changed</html>",
    )
    await entry.runtime_data.coordinator.async_refresh()
    assert not entry.runtime_data.coordinator.last_update_success
    assert entry.runtime_data.coordinator.data is last_good
    assert await hass.config_entries.async_unload(entry.entry_id)
