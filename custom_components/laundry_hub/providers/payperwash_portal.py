"""Electrolux Vision Web postbacks and Danish HTML parsers."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, tzinfo
from decimal import Decimal
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from aiohttp import ClientError

from ..provider.base import (
    Account,
    AvailabilityGroup,
    AvailabilitySlot,
    HistoryItem,
    LaundryAuthError,
    LaundryBookingError,
    LaundryConnectionError,
    LaundryError,
    LaundryNotFoundError,
    Reservation,
    slugify,
)
from ..transport import HttpTransport, TransportSettings, settings_from
from ._statement import run_charge_kind

LOGIN = "Default.aspx"
SELECTOR = "TerminalSelector.aspx"
PORTAL = "Portal.aspx"
BOOKINGS = "BookingMain.aspx"
BALANCE = "LoadBalance.aspx"
CALENDAR = "BookingCalendar.aspx"
CONTENT = "ctl00$ContentPlaceHolder1$"
STATE_KEYS = ("__VIEWSTATE", "__VIEWSTATEGENERATOR", "__EVENTVALIDATION")
_FORM_FIELDS = frozenset(
    (
        *STATE_KEYS,
        "__EVENTTARGET",
        "__EVENTARGUMENT",
        "__LASTFOCUS",
        "ctl00$MessageType",
        f"{CONTENT}ShowExpand",
    )
)
_TERMINAL_TARGET = re.compile(re.escape(CONTENT) + r"dgTerminaler\$ctl\d+\$ctl00")
_POSTBACK = re.compile(r"javascript:__doPostBack\('([^']+)',''\);?")
_WD = ["man", "tir", "ons", "tor", "fre", "lør", "søn"]
_MONTHS = {
    m: i
    for i, m in enumerate(
        ["jan", "feb", "mar", "apr", "maj", "jun", "jul", "aug", "sep", "okt", "nov", "dec"], 1
    )
}
_VOID = frozenset(
    [
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    ]
)
_NAV = {BOOKINGS: "ctl00$LinkMain", BALANCE: "ctl00$LinkBalance", CALENDAR: "ctl00$LinkBooking"}
_NEXT = f"{CONTENT}hlNext"
_CANCEL_FIELD = re.compile(re.escape(CONTENT) + r"DataGridBookings\$ctl\d+\$ctl00")
_SLOT_POSTBACK = re.compile(r"(?:javascript:)?__doPostBack\('([^']+)',\s*'([^']+)'\);?")
_MAX_WEEK_STEPS = 8


def _shape(page: str, reason: str) -> LaundryError:
    return LaundryError(f"PayPerWash {page}: {reason}")


@dataclass(slots=True)
class _Element:
    tag: str
    attrs: dict[str, str | None] = field(default_factory=dict)
    contents: list[_Element | str] = field(default_factory=list)

    def walk(self, tag: str | None = None):
        for child in self.contents:
            if isinstance(child, _Element):
                if tag is None or child.tag == tag:
                    yield child
                yield from child.walk(tag)

    def by_id(self, identifier: str) -> _Element | None:
        return next(
            (element for element in self.walk() if element.attrs.get("id") == identifier), None
        )

    def _text(self):
        for child in self.contents:
            if isinstance(child, str):
                yield child
            elif child.tag == "br":
                yield " "
            elif child.tag not in ("script", "style"):
                yield from child._text()

    @property
    def text(self) -> str:
        return " ".join("".join(self._text()).split())


class _HTML(HTMLParser):
    def __init__(self, html: str) -> None:
        super().__init__()
        self.root = _Element("")
        self.stack = [self.root]
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        element = _Element(tag, dict(attrs))
        self.stack[-1].contents.append(element)
        if tag not in _VOID:
            self.stack.append(element)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].contents.append(_Element(tag, dict(attrs)))

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        self.stack[-1].contents.append(data)


def _root(html: str | _Element) -> _Element:
    return _HTML(html).root if isinstance(html, str) else html


def _text(root: _Element, identifier: str, page: str) -> str:
    element = root.by_id(identifier)
    if element is None or not element.text:
        raise _shape(page, f"missing {identifier} text")
    return element.text


def _target(element: _Element) -> str | None:
    match = _POSTBACK.fullmatch(element.attrs.get("href") or "")
    return match[1] if match else None


@dataclass(frozen=True, slots=True)
class Terminal:
    label: str
    target: str


def parse_terminals(html: str | _Element) -> tuple[Terminal, ...]:
    table = _root(html).by_id("dgTerminaler")
    if table is None:
        raise _shape(SELECTOR, "missing terminal list")
    terminals = tuple(
        Terminal(link.text, target)
        for link in table.walk("a")
        if (target := _target(link)) and _TERMINAL_TARGET.fullmatch(target) and link.text
    )
    if not terminals:
        raise _shape(SELECTOR, "missing terminal postbacks")
    return terminals


def select_terminal(terminals: tuple[Terminal, ...], selection: str) -> Terminal:
    """Use a case-insensitive exact label or one-based position in the portal list."""
    matched = [
        terminal for terminal in terminals if terminal.label.casefold() == selection.casefold()
    ]
    if len(matched) == 1:
        return matched[0]
    if re.fullmatch(r"[1-9][0-9]{0,5}", selection) and (index := int(selection)) <= len(terminals):
        return terminals[index - 1]
    raise LaundryNotFoundError(f"PayPerWash {SELECTOR}: configured terminal not found or ambiguous")


def _local_date(day: str, month: str, weekday: str, reference: date) -> date:
    number = _MONTHS[month.casefold()[:3]]
    candidates = []
    for year in range(reference.year - 1, reference.year + 2):
        try:
            candidate = date(year, number, int(day))
        except ValueError:
            continue
        if _WD[candidate.weekday()] == weekday.casefold()[:3]:
            candidates.append(candidate)
    if not candidates:
        raise ValueError("Invalid portal date")
    return min(candidates, key=lambda value: abs(value - reference))


def _timed(day: date, clock: str, zone: tzinfo) -> datetime:
    if not re.fullmatch(r"\d\d:\d\d(?::\d\d)?", clock):
        raise ValueError("Invalid portal time")
    return datetime.combine(day, time.fromisoformat(clock), zone)


def _row_cells(table: _Element):
    for row in table.walk("tr"):
        yield [
            cell for cell in row.contents if isinstance(cell, _Element) and cell.tag in ("td", "th")
        ]


def _rows(table: _Element):
    for cells in _row_cells(table):
        yield [cell.text for cell in cells]


def reservation_id(venue_id: str, group: str, start: datetime) -> str:
    """Use a normalized group key and local slot time, never a postback token."""
    return f"{venue_id}:{slugify(group).upper()}:{start:%Y-%m-%dT%H:%M}"


def _booking_rows(
    html: str | _Element, venue_id: str, zone: tzinfo, now: datetime
) -> tuple[tuple[Reservation, str | None], ...]:
    root = _root(html)
    heading = _text(root, "lbBokningarRubrik", BOOKINGS)
    count = re.fullmatch(r"Dine nuværende bestillinger\s*\(\s*(\d{1,5})\s*\)", heading)
    if count:
        expected_count = int(count[1])
    elif heading.casefold().removesuffix(".") == "du har ikke bestilt noget":
        expected_count = 0
    else:
        raise _shape(BOOKINGS, "unexpected booking count heading")
    table = root.by_id("DataGridBookings")
    rows = list(_row_cells(table)) if table is not None else []
    if len(rows) != expected_count:
        raise _shape(BOOKINGS, "booking count does not match the listed rows")
    reservations = []
    for cells in rows:
        try:
            label, group, starts, separator, ends, *_ = [cell.text for cell in cells]
            weekday, day, month = label.split()
            if not group or separator != "-":
                raise ValueError
            day = _local_date(day, month, weekday, now.astimezone(zone).date())
            start, end = _timed(day, starts, zone), _timed(day, ends, zone)
            if end <= start:
                raise ValueError
        except (ValueError, KeyError):
            raise _shape(BOOKINGS, "invalid booking row") from None
        fields = [
            name
            for cell in cells[5:]
            for control in cell.walk("input")
            if control.attrs.get("type") == "submit"
            and "disabled" not in control.attrs
            and control.attrs.get("value") == "Afbestille"
            and (name := control.attrs.get("name"))
            and _CANCEL_FIELD.fullmatch(name)
        ]
        cancel = fields[0] if len(fields) == 1 else None
        reservation = Reservation(
            id=reservation_id(venue_id, group, start),
            venue_id=venue_id,
            start=start,
            end=end,
            machine_name=group,
            can_cancel=cancel is not None,
            active=start <= now < end,
        )
        reservations.append((reservation, cancel))
    ids = {booking.id for booking, _ in reservations}
    controls = [cancel for _, cancel in reservations if cancel is not None]
    if len(ids) != len(reservations) or len(controls) != len(set(controls)):
        raise _shape(BOOKINGS, "ambiguous booking rows")
    return tuple(sorted(reservations, key=lambda row: row[0].start))


def parse_bookings(
    html: str | _Element, venue_id: str, zone: tzinfo, now: datetime
) -> tuple[Reservation, ...]:
    return tuple(booking for booking, _ in _booking_rows(html, venue_id, zone, now))


def _amount(text: str) -> Decimal:
    if not re.fullmatch(r"[-−]?(?:\d+|\d{1,3}(?:[. ]\d{3})+)(?:,\d{2})?", text):
        raise ValueError("Invalid Danish amount")
    return Decimal(text.replace(".", "").replace(" ", "").replace(",", ".").replace("−", "-"))


@dataclass(frozen=True, slots=True, repr=False)
class BalancePage:
    account: Account
    runs: tuple[HistoryItem, ...]
    transaction_rows: tuple[tuple[str, ...], ...]  # Including adjustments, for pager identity.


def parse_balance(html: str | _Element, venue_id: str, zone: tzinfo) -> BalancePage:
    root = _root(html)
    balance = _text(root, "lbCurrentBalance", BALANCE).removeprefix("Aktuel saldo:").strip()
    heading = _text(root, "lbLastTransactions", BALANCE)
    if heading != "Seneste transaktioner":
        raise _shape(BALANCE, "unexpected transactions heading")
    expected_header = ["Dato", "Tid", "Objekt", "Beløb"]
    for table in root.walk("table"):
        rows = list(_rows(table))
        if rows and rows[0] == expected_header:
            break
    else:
        raise _shape(BALANCE, "missing transactions table")
    try:
        account = Account(balance=_amount(balance), currency="DKK")
        history = []
        for date_text, clock, label, amount in rows[1:]:
            if not re.fullmatch(r"\d{4}-\d\d-\d\d", date_text):
                raise ValueError
            started = _timed(date.fromisoformat(date_text), clock, zone)
            price = _amount(amount)
            if (kind := run_charge_kind(label, price)) is None:
                continue
            history.append(
                HistoryItem(
                    machine=label,
                    venue_id=venue_id,
                    kind=kind,
                    started=started,
                    price=price,
                    currency="DKK",
                )
            )
    except ValueError:
        raise _shape(BALANCE, "invalid balance or transaction row") from None
    return BalancePage(account, tuple(history), tuple(tuple(row) for row in rows[1:]))


def _calendar(
    html: str | _Element, venue_id: str, zone: tzinfo, now: datetime
) -> tuple[AvailabilityGroup, dict[datetime, _Element]]:
    root = _root(html)
    caption = _text(root, "lbCalendarCaption", CALENDAR)
    name, separator, _ = caption.partition(" (")
    if not separator or not name:
        raise _shape(CALENDAR, "missing group in calendar caption")
    month = _text(root, "lbCalendarDatum", CALENDAR)
    labels = [_text(root, f"lbCalendarDag{index}", CALENDAR) for index in range(7)]
    slots = {}
    controls = {}
    groups = set()
    try:
        weekday, day = labels[0].split()
        first = _local_date(day, month, weekday, now.astimezone(zone).date())
        days = [first + timedelta(days=index) for index in range(7)]
        if any(
            f"{_WD[day.weekday()]} {day.day}" != label.casefold()
            for day, label in zip(days, labels, strict=True)
        ):
            raise ValueError
        for control in root.walk("input"):
            identifier = control.attrs.get("id") or ""
            key = re.fullmatch(r"(?:BookPass)?([0-6]),([1-4]),(\d+),?", identifier)
            if not key:
                continue
            title = control.attrs.get("title") or ""
            period = re.fullmatch(
                r"(\d\d:\d\d)\s*-\s*(\d\d:\d\d)\s*\((Ledigt|Kan ikke bestilles)\)", title
            )
            day_index, slot_index, group = map(int, key.groups())
            key_pair = (day_index, slot_index)
            if not period or key_pair in slots:
                raise ValueError
            day = days[day_index]
            start, end = _timed(day, period[1], zone), _timed(day, period[2], zone)
            if end <= start or start in controls:
                raise ValueError
            slots[key_pair] = AvailabilitySlot(
                start, end, period[3] == "Ledigt" and "disabled" not in control.attrs
            )
            controls[start] = control
            groups.add(group)
    except (ValueError, KeyError):
        raise _shape(CALENDAR, "invalid calendar date or slot") from None
    if len(slots) != 28 or len(groups) != 1:
        raise _shape(CALENDAR, "expected one group and a seven-day, four-slot grid")
    return AvailabilityGroup(venue_id, name, tuple(slots[key] for key in sorted(slots))), controls


def parse_calendar(
    html: str | _Element, venue_id: str, zone: tzinfo, now: datetime
) -> AvailabilityGroup:
    return _calendar(html, venue_id, zone, now)[0]


@dataclass(slots=True, repr=False)
class _Page:
    url: str
    root: _Element

    def state(self) -> dict[str, str]:
        form = self.root.by_id("form1")
        fields = {
            name: element.attrs.get("value") or ""
            for element in (form.walk("input") if form else ())
            if element.attrs.get("type") == "hidden"
            and (name := element.attrs.get("name")) in _FORM_FIELDS
        }
        if not all(fields.get(key) for key in STATE_KEYS):
            raise _shape(urlsplit(self.url).path.rsplit("/", 1)[-1], "missing WebForms state")
        return fields


class PortalClient:
    """Use page-local WebForms state, never public IDs as postback controls."""

    def __init__(
        self,
        session,
        base_url: str,
        *,
        settings: TransportSettings | None = None,
    ):
        self.session = session
        try:
            base = urlsplit(base_url)
            valid = (
                base.scheme == "https"
                and base.hostname
                and not base.username
                and not base.password
                and not base.query
                and not base.fragment
            )
        except ValueError:
            valid = False
        if not valid:
            raise LaundryError(
                "PayPerWash requires an HTTPS portal base URL without credentials or a query"
            )
        self.base_url = base_url.rstrip("/") + "/"
        self.page: _Page | None = None
        # Every page fetch and postback draws from the same per-host bucket as
        # the JSON providers, so a WebForms navigation cannot outrun the budget.
        # 403 here means "session expired", not a WAF block, so the portal maps
        # it to LaundryAuthError itself.
        self.transport = HttpTransport(
            session,
            key=urlsplit(self.base_url).netloc.lower() or "payperwash",
            settings=settings or settings_from(None),
            blocked_statuses=frozenset(),
        )

    def _in_tenant(self, url: str) -> bool:
        candidate, base = urlsplit(url), urlsplit(self.base_url)
        return (
            candidate.scheme == base.scheme
            and candidate.netloc == base.netloc
            and candidate.path.startswith(base.path)
            and not candidate.fragment
        )

    async def _request(
        self,
        url: str,
        expected: str,
        data: dict[str, str] | None = None,
        *,
        allow_result_page: bool = False,
    ) -> _Page:
        try:
            for _ in range(6):
                if not self._in_tenant(url):
                    raise _shape(expected, "redirect left the configured portal")
                response = await self.transport.async_request(
                    "GET" if data is None else "POST",
                    url,
                    data=data,
                    allow_redirects=False,
                )
                if response.status in (301, 302, 303):
                    location = response.headers.get("location")
                    if not location:
                        raise _shape(expected, "redirect without destination")
                    url, data = urljoin(url, location), None
                    continue
                if response.status in (401, 403):
                    raise LaundryAuthError("PayPerWash login rejected or session expired")
                if response.status != 200:
                    raise LaundryConnectionError(f"PayPerWash {expected}: HTTP {response.status}")
                html = response.text
                final_url = response.url or url
                break
            else:
                raise _shape(expected, "too many redirects")
        except (ClientError, TimeoutError, UnicodeError, ValueError):
            raise LaundryConnectionError(
                f"PayPerWash {expected}: could not read response"
            ) from None
        if not self._in_tenant(final_url):
            raise _shape(expected, "response left the configured portal")
        final_name = urlsplit(final_url).path.rsplit("/", 1)[-1]
        root = _root(html)
        if expected != LOGIN and (final_name == LOGIN or root.by_id("tbPassword") is not None):
            self.page = None
            raise LaundryAuthError("PayPerWash login rejected or session expired")
        page = _Page(final_url, root)
        if final_name != expected:
            if allow_result_page:
                # Result pages are not used as a source of further postbacks.
                return page
            raise _shape(expected, "unexpected response page")
        # Do not replace the input to the next postback with an unusable page.
        page.state()
        return page

    async def connect(self, username: str, password: str, selection: str) -> Terminal:
        self.page = None
        if (jar := getattr(self.session, "cookie_jar", None)) is not None:
            jar.clear(lambda cookie: cookie.key == "RCARDM5WebBoka")
        initial = await self._request(urljoin(self.base_url, LOGIN), LOGIN)
        inputs = {element.attrs.get("name") for element in initial.root.walk("input")}
        if not {f"{CONTENT}tbUsername", f"{CONTENT}tbPassword"} <= inputs:
            raise _shape(LOGIN, "missing login inputs")
        selector = await self._request(
            initial.url,
            SELECTOR,
            {
                **initial.state(),
                f"{CONTENT}tbUsername": username,
                f"{CONTENT}tbPassword": password,
                f"{CONTENT}btOK": "Log ind",
            },
        )
        terminal = select_terminal(parse_terminals(selector.root), selection)
        self.page = await self._postback(selector, terminal.target, PORTAL)
        return terminal

    async def _postback(self, source: _Page, target: str, expected: str) -> _Page:
        return await self._request(
            source.url,
            expected,
            {
                **source.state(),
                "__EVENTTARGET": target,
                "__EVENTARGUMENT": "",
            },
        )

    async def open(self, expected: str) -> _Element:
        if self.page is None:
            raise LaundryAuthError("PayPerWash login required")
        self.page = await self._postback(self.page, _NAV[expected], expected)
        return self.page.root

    async def _calendar_for(
        self, venue_id: str, start: datetime, now: datetime
    ) -> tuple[AvailabilityGroup, dict[datetime, _Element]]:
        zone = start.tzinfo
        assert zone is not None
        root = await self.open(CALENDAR)
        seen = set()
        for step in range(_MAX_WEEK_STEPS + 1):
            group, controls = _calendar(root, venue_id, zone, now)
            first, last = min(controls).date(), max(controls).date()
            if first <= start.date() <= last:
                return group, controls
            if first in seen or step == _MAX_WEEK_STEPS:
                break
            seen.add(first)
            target = self._calendar_pager(root, forward=start.date() > last)
            if target is None:
                break
            root = await self._page_calendar(target)
        raise LaundryBookingError("The requested date is not in the PayPerWash calendar.")

    @staticmethod
    def _calendar_pager(root: _Element, *, forward: bool) -> str | None:
        button_id = "btCalendarNext" if forward else "btCalendarPrevious"
        button = root.by_id(button_id)
        target = f"{CONTENT}{button_id}"
        if (
            button is not None
            and "disabled" not in button.attrs
            and (button.attrs.get("name") == target or _target(button) == target)
        ):
            return target
        return None

    async def _page_calendar(self, target: str) -> _Element:
        assert self.page is not None
        self.page = await self._postback(self.page, target, CALENDAR)
        return self.page.root

    async def calendar_slots(
        self, venue_id: str, group_id: str, start: date, days: int, zone: tzinfo, now: datetime
    ) -> tuple[str, date, date, bool, list[AvailabilitySlot]]:
        """Follow read-only week controls; return only turns in the requested dates."""
        root = await self.open(CALENDAR)
        group = parse_calendar(root, venue_id, zone, now)
        name = group.name
        if slugify(name) != group_id:
            raise LaundryNotFoundError("PayPerWash booking group not found.")
        initial_first = earliest = group.slots[0].start.date()
        latest = group.slots[-1].start.date()
        has_next = self._calendar_pager(root, forward=True) is not None
        slots: dict[datetime, AvailabilitySlot] = {}

        def collect(page: AvailabilityGroup) -> None:
            slots.update(
                (slot.start, slot)
                for slot in page.slots
                if 0 <= (slot.start.date() - start).days < days
            )

        collect(group)
        for forward in (False, True):
            if (forward and (latest - start).days >= days - 1) or (
                not forward and start >= earliest
            ):
                continue
            if forward and start < initial_first:
                # A range can cross the initial page even after paging backwards.
                root = await self.open(CALENDAR)
            for _ in range(_MAX_WEEK_STEPS):
                target = self._calendar_pager(root, forward=forward)
                if target is None:
                    break
                root = await self._page_calendar(target)
                page = parse_calendar(root, venue_id, zone, now)
                if page.name != name:
                    raise _shape(CALENDAR, "booking group changed when paging")
                first, last = page.slots[0].start.date(), page.slots[-1].start.date()
                if forward:
                    if last <= latest:
                        has_next = False  # Some portals repeat the last page.
                        break
                    latest = last
                    has_next = self._calendar_pager(root, forward=True) is not None
                else:
                    if first >= earliest:
                        break
                    earliest = first
                collect(page)
                if (forward and (latest - start).days >= days - 1) or (
                    not forward and start >= earliest
                ):
                    break
            else:
                if forward:
                    has_next = False
        return name, earliest, latest, has_next, sorted(slots.values(), key=lambda s: s.start)

    @staticmethod
    def _action_message(page: _Page) -> str:
        message = page.root.by_id("MessageText")
        kind = page.root.by_id("MessageType")
        text = message.text if message else ""
        if text and kind and (kind.attrs.get("value") or "").upper() == "ERROR":
            raise LaundryBookingError(text)
        return text

    async def book(
        self, venue_id: str, group_name: str, start: datetime, now: datetime
    ) -> Reservation:
        group, controls = await self._calendar_for(venue_id, start, now)
        if group_name.casefold() not in (group.name.casefold(), slugify(group.name)):
            raise LaundryNotFoundError("PayPerWash booking group not found.")
        slot = next((slot for slot in group.slots if slot.start == start), None)
        if slot is None:
            raise LaundryBookingError("The requested start is not a PayPerWash slot.")
        if not slot.free:
            raise LaundryBookingError("Kan ikke bestilles")
        control = controls[start]
        key = (control.attrs.get("id") or "").removeprefix("BookPass")
        action = _SLOT_POSTBACK.fullmatch(control.attrs.get("onclick") or "")
        if (
            not re.fullmatch(r"[0-6],[1-4],\d+,", key)
            or control.attrs.get("name") != f"{CONTENT}{key}"
            or control.attrs.get("type") != "submit"
            or not action
            or action.groups() != (f"BookPass{key}", key)
        ):
            raise LaundryBookingError(
                "PayPerWash did not supply a valid booking control for this slot."
            )

        zone = start.tzinfo
        assert self.page is not None and zone is not None
        source = self.page
        result = await self._request(
            source.url,
            CALENDAR,
            {**source.state(), "__EVENTTARGET": action[1], "__EVENTARGUMENT": action[2]},
            allow_result_page=True,
        )
        message = self._action_message(result)
        calendar_reply = urlsplit(result.url).path.rsplit("/", 1)[-1] == CALENDAR
        if calendar_reply:
            self.page = result
            bookings_root = await self.open(BOOKINGS)
        else:
            # Some tenants redirect to a result page on success. Its content
            # is not confirmation: re-open Min side using the same session.
            self.page = await self._request(urljoin(self.base_url, f"Booking/{BOOKINGS}"), BOOKINGS)
            bookings_root = self.page.root
        bookings = parse_bookings(bookings_root, venue_id, zone, now)
        expected_id = reservation_id(venue_id, group.name, start)
        confirmed = next((booking for booking in bookings if booking.id == expected_id), None)
        if confirmed is None or confirmed.end != slot.end:
            raise LaundryBookingError(
                message or "The reservation did not appear on PayPerWash Min side."
            )

        if calendar_reply and result.root.by_id("lbCalendarCaption") is not None:
            confirmed_group, confirmed_controls = _calendar(result.root, venue_id, zone, now)
        else:
            confirmed_group, confirmed_controls = await self._calendar_for(venue_id, start, now)
        if start not in confirmed_controls and calendar_reply:
            # An action may have reset the displayed week.
            confirmed_group, confirmed_controls = await self._calendar_for(venue_id, start, now)
        booked_cell = confirmed_controls.get(start)
        if (
            confirmed_group.name != group.name
            or booked_cell is None
            or "disabled" not in booked_cell.attrs
            or not (booked_cell.attrs.get("title") or "").endswith("(Kan ikke bestilles)")
        ):
            raise LaundryBookingError(
                message
                or "PayPerWash Min side lists the reservation, but the calendar did not confirm it."
            )
        return confirmed

    async def cancel(self, venue_id: str, reservation: str, zone: tzinfo, now: datetime) -> None:
        rows = _booking_rows(await self.open(BOOKINGS), venue_id, zone, now)
        fields = {booking.id: name for booking, name in rows}
        if reservation not in fields:
            raise LaundryNotFoundError("PayPerWash reservation not found.")
        name = fields[reservation]
        if name is None:
            raise LaundryBookingError(
                "PayPerWash does not offer cancellation for this reservation."
            )
        assert self.page is not None
        self.page = await self._request(
            self.page.url,
            BOOKINGS,
            {**self.page.state(), "__EVENTTARGET": "", "__EVENTARGUMENT": "", name: "Afbestille"},
        )
        message = self._action_message(self.page)
        booked = parse_bookings(await self.open(BOOKINGS), venue_id, zone, now)
        if any(booking.id == reservation for booking in booked):
            raise LaundryBookingError(
                message or "The reservation is still listed on PayPerWash Min side."
            )

    def has_next_transactions(self) -> bool:
        if not self.page or urlsplit(self.page.url).path.rsplit("/", 1)[-1] != BALANCE:
            raise _shape(BALANCE, "transaction pager used outside the balance page")
        link = self.page.root.by_id("hlNext")
        if link is None or not link.attrs.get("href") or link.attrs.get("aria-disabled") == "true":
            return False
        if _target(link) != _NEXT:
            raise _shape(BALANCE, "unexpected next transactions control")
        return True

    async def next_transactions(self) -> _Element:
        if not self.has_next_transactions() or self.page is None:
            raise _shape(BALANCE, "no next transactions page")
        self.page = await self._postback(self.page, _NEXT, BALANCE)
        return self.page.root
