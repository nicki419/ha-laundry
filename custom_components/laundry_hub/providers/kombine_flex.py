"""Kombine Flex provider (Nortec e-vaskeri, ``dk.nortec.elaundry``).

The vendor app is a .NET MAUI shell around the mobile web app at
``https://e-vaskeri.dk``; the native code only orchestrates push notifications
and a scanner, and hands the web session back to the shell. The transport itself
is a signed-URL REST-ish API documented in the web bundle that ships with the
app. Every call looks like::

    GET https://back-nortec.datpro2.dk/Location/Calendar5/?App=TUK&session=…
        &date=2026-12-07&days=1&calendarid=1&domain=e-vaskeri.dk
        &tick=1750000000000&native=0&.json

The shared JSON envelope carries a ``Return`` code; ``100`` is an ordinary
successful read, ``106`` is a booking confirmation, and ``104`` is a cancellation
confirmation. The web app sends action tokens in the same query parameter as the
account session. See ``docs/reverse-engineering/kombine-flex.md`` for the login,
UI-tree payloads, and both confirmed booking flows.
"""

from __future__ import annotations

import json
import logging
import re
import time
from asyncio import sleep
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from html import escape
from typing import Any, ClassVar
from urllib.parse import quote, quote_plus, urlencode, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..provider.base import (
    Account,
    HistoryItem,
    HistoryPeriod,
    LaundryAuthError,
    LaundryBookingError,
    LaundryConnectionError,
    LaundryHTTPResponseError,
    LaundryNotFoundError,
    LaundryProvider,
    Machine,
    MachineKind,
    MachineState,
    ProviderCapabilities,
    Reservation,
    ReservationRule,
    ReservationScope,
    Snapshot,
    Venue,
    as_utc,
    coerce_iterable,
    parse_decimal,
    slugify,
)
from ._statement import run_charge_kind

_LOGGER = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://back-nortec.datpro2.dk"
DEFAULT_APP = "TUK"

RETURN_OK = 100
RETURN_OK_MORE = 101
RETURN_OK_NO_DATA = 103
RETURN_CANCELLED = 104
RETURN_BOOKED = 106
RETURN_MAP: dict[int, str] = {
    100: "ok",
    101: "ok (more data)",
    102: "user deleted",
    103: "ok (no data)",
    104: "cancelled",
    200: "illegal value",
    201: "not a password",
    202: "user not found",
    203: "unknown app",
    207: "session expired",
    208: "session error",
    209: "location invalid",
    210: "location not found",
    219: "authentication error",
    222: "access denied",
    224: "app denied",
    240: "order not found",
    244: "wrong password",
    246: "user exists",
    247: "not a username",
}

_NAME_KEYS = ("Name", "MachineName", "Title", "Label", "UnitName", "ObjectName")
_STATUS_KEYS = ("State", "Status", "StateText", "StatusText", "MachineState", "Mode")
_ID_KEYS = ("Id", "ID", "UnitId", "LocationId", "MachineId", "ObjectId", "Key")
_BALANCE_KEYS = ("Balance", "Saldo", "Credit", "AccountBalance", "Amount")
_TIME_KEYS = ("EndTime", "ReadyTime", "FinishTime", "Done", "DoneTime", "StopTime")
_START_KEYS = ("StartTime", "Started", "StartedAt", "Start")
_REMAINING_KEYS = ("Remaining", "RemainingTime", "MinutesLeft", "TimeLeft", "SecondsLeft")

_STATE_WORDS: dict[str, MachineState] = {
    "free": MachineState.AVAILABLE,
    "fri": MachineState.AVAILABLE,
    "ledig": MachineState.AVAILABLE,
    "available": MachineState.AVAILABLE,
    "ready": MachineState.AVAILABLE,
    "klar": MachineState.AVAILABLE,
    "idle": MachineState.AVAILABLE,
    "busy": MachineState.RUNNING,
    "running": MachineState.RUNNING,
    "inuse": MachineState.RUNNING,
    "in_use": MachineState.RUNNING,
    "i drift": MachineState.RUNNING,
    "optaget": MachineState.RUNNING,
    "washing": MachineState.RUNNING,
    "drying": MachineState.RUNNING,
    "done": MachineState.FINISHED,
    "finished": MachineState.FINISHED,
    "ended": MachineState.FINISHED,
    "afsluttet": MachineState.FINISHED,
    "færdig": MachineState.FINISHED,
    "faerdig": MachineState.FINISHED,
    "vasket": MachineState.FINISHED,
    "booked": MachineState.RESERVED,
    "reserved": MachineState.RESERVED,
    "reserveret": MachineState.RESERVED,
    "error": MachineState.OUT_OF_ORDER,
    "fejl": MachineState.OUT_OF_ORDER,
    "outoforder": MachineState.OUT_OF_ORDER,
    "out_of_order": MachineState.OUT_OF_ORDER,
    "offline": MachineState.OFFLINE,
    "ude af drift": MachineState.OFFLINE,
    "i stykker": MachineState.OUT_OF_ORDER,
    "closed": MachineState.OFFLINE,
}

_KIND_WORDS: tuple[tuple[tuple[str, ...], MachineKind], ...] = (
    (("tumbler", "dryer", "tørretumbler", "tørre", "torretumbler"), MachineKind.DRYER),
    (("tørreskab", "torreskab", "drying", "skab", "cabinet"), MachineKind.DRYING_CABINET),
    (("mangel", "ironer", "rulle"), MachineKind.IRONER),
    (("vask", "washer", "wash", "maskine"), MachineKind.WASHER),
)


def _first_key(payload: Mapping[str, Any], keys: Sequence[str]) -> Any:
    """Return the first present, non-empty value for ``keys``."""
    for key in keys:
        if key in payload and payload[key] not in (None, "", []):
            return payload[key]
    lowered = {str(k).lower(): v for k, v in payload.items()}
    for key in keys:
        value = lowered.get(key.lower())
        if value not in (None, "", []):
            return value
    return None


def _extract_number(value: Any) -> float | None:
    """Return a number from an int, float or numeric string."""
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        match = re.search(r"-?\d+(?:[.,]\d+)?", value)
        if match:
            return float(match.group(0).replace(",", "."))
    return None


class KombineFlexProvider(LaundryProvider):
    """Nortec e-vaskeri / Kombine Flex client.

    Authentication is a session string: obtained from ``User/Login3`` when a
    username and password are configured, or supplied directly (``session``
    option) by someone who copied it from the web app.
    """

    provider_id: ClassVar[str] = "kombine_flex"
    display_name: ClassVar[str] = "Nortec e-vaskeri (Kombine Flex)"
    version: ClassVar[str] = "0.1.0"
    capabilities: ClassVar[ProviderCapabilities] = ProviderCapabilities(
        live_status=True,
        balance=True,
        booking=True,
        cancellation=True,
        reservations_included_in_snapshot=True,
        statement=True,
        machine_programs=True,
    )
    config_fields: ClassVar[Sequence[Mapping[str, Any]]] = (
        {
            "key": "base_url",
            "type": "url",
            "required": False,
            "label": "API base URL",
            "default": DEFAULT_BASE_URL,
            "help": "Only change this for a white-label install (e.g. back-<tenant>-dev.datpro2.dk).",
        },
        {"key": "username", "type": "text", "required": True, "label": "Username", "default": ""},
        {"key": "password", "type": "password", "required": True, "label": "Password"},
        {
            "key": "session",
            "type": "password",
            "required": False,
            "label": "Session id (optional)",
            "help": "Skip login and reuse a session id copied from the web app.",
        },
        {
            "key": "language",
            "type": "text",
            "required": False,
            "label": "Language",
            "default": "da",
        },
        {
            "key": "timezone",
            "type": "text",
            "required": False,
            "label": "Time zone",
            "default": "Europe/Copenhagen",
            "help": "The laundry's local time; the vendor reports times without one.",
        },
        {
            "key": "domain",
            "type": "text",
            "required": False,
            "label": "Tenant domain",
            "default": "e-vaskeri.dk",
            "help": "The web domain of the laundry service; the API binds a session to it.",
        },
    )

    def __init__(
        self,
        config: Mapping[str, Any],
        *,
        session: Any = None,
        options: Mapping[str, Any] | None = None,
    ) -> None:
        """Store credentials and normalise the base URL."""
        super().__init__(config, session=session, options=options)
        base = str(config.get("base_url") or DEFAULT_BASE_URL).strip().rstrip("/")
        if not base.startswith(("http://", "https://")):
            base = f"https://{base}"
        self._base_url = base
        self._username = str(config.get("username", "") or "").strip()
        self._password = str(config.get("password", "") or "")
        self._language = str(config.get("language") or "da")
        self._domain = str(config.get("domain") or "e-vaskeri.dk").strip()
        try:
            self._tz = ZoneInfo(str(config.get("timezone") or "Europe/Copenhagen"))
        except ZoneInfoNotFoundError:
            self._tz = ZoneInfo("UTC")
        self._app = str(config.get("app") or DEFAULT_APP)
        self._session_id = str(config.get("session") or "").strip()
        # Empty by default: the live service rejects a placeholder device id with
        # Return 207 on login, so only send one when it is a real registration.
        self._device_id = str(config.get("guid") or "").strip()
        self._server_name: str | None = None
        self._last_payload: dict[str, Any] = {}

    # -- public helpers ---------------------------------------------------
    @property
    def base_url(self) -> str:
        """Return the API base URL in use."""
        return self._base_url

    @property
    def session_id(self) -> str:
        """Return the current session id (empty before login)."""
        return self._session_id

    # -- URL + transport --------------------------------------------------
    def build_url(self, endpoint: str, *, session: str | None = None, **params: Any) -> str:
        """Build a vendor request URL for ``endpoint`` (e.g. ``User/Login3``)."""
        query: list[tuple[str, str]] = [
            ("App", self._app),
            ("session", session if session is not None else self._session_id),
        ]
        if self._domain and "domain" not in params:
            params = {**params, "domain": self._domain}
        for key, value in params.items():
            if value is None:
                continue
            query.append((key, str(value)))
        query.append(("tick", str(int(time.time() * 1000))))
        query.append(("native", "0"))
        path = f"/{endpoint.strip('/')}/"
        return f"{self._base_url}{path}?{urlencode(query)}&.json"

    async def _get(
        self,
        endpoint: str,
        *,
        session: str | None = None,
        action_result: int | None = None,
        **params: Any,
    ) -> dict[str, Any]:
        """GET an API envelope, optionally requiring a specific mutation result."""
        if self.session is None:
            raise LaundryConnectionError("No HTTP session available")
        headers = {
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            # Reused connections produced empty HTTP 200 replies in live testing.
            "Connection": "close",
            "User-Agent": "LaundryHub/0.1 (+Home Assistant)",
        }
        # Only replay account reads. Explicit session overrides can be single-use
        # booking/cancellation tokens, even though the vendor uses GET for them.
        backoffs = (0.5, 1.5) if session is None and action_result is None else ()
        payload: Any = None
        for delay in (*backoffs, None):
            url = self.build_url(endpoint, session=session, **params)
            try:
                response = await self.session.get(url, headers=headers)
                status = getattr(response, "status", 200)
                try:
                    text = await response.text()
                except UnicodeError:
                    text = ""
            except Exception as err:
                # Client exceptions can include the URL, which contains credentials.
                raise LaundryConnectionError(
                    f"{endpoint}: cannot reach {urlparse(url).netloc} ({type(err).__name__})"
                ) from None

            try:
                payload = json.loads(text)
            except json.JSONDecodeError:
                invalid_json = True
            else:
                invalid_json = False
            if delay is not None and (500 <= status < 600 or invalid_json):
                await sleep(delay)
                continue
            if status >= 400:
                reason = "failed"
            elif invalid_json:
                reason = "returned invalid JSON"
            elif not isinstance(payload, dict):
                reason = "returned an unexpected payload"
            else:
                break
            safe_body = _redact_response_body(
                text, self._session_id, session, params.get("password"), params.get("username")
            )
            raise LaundryHTTPResponseError(endpoint, reason, status, safe_body=safe_body)
        if action_result is not None:
            code = str(payload.get("Return", payload.get("return", "")))
            if code == str(action_result):
                return payload
            # A generic OK also comes back if a token only opened a page.
            self._check_return(payload, endpoint)
            raise LaundryBookingError(f"{endpoint}: the reservation change was not confirmed")
        self._check_return(payload, endpoint)
        return payload

    @staticmethod
    def _check_return(payload: Mapping[str, Any], endpoint: str) -> None:
        """Raise the right exception for a non-OK ``Return`` code."""
        raw = payload.get("Return", payload.get("return"))
        code = (
            int(raw)
            if isinstance(raw, (int, float, str)) and str(raw).lstrip("-").isdigit()
            else None
        )
        if code is None or code in (RETURN_OK, RETURN_OK_MORE, RETURN_OK_NO_DATA):
            return
        message = f"{endpoint}: {RETURN_MAP.get(code, 'server error')} ({code})"
        if code in (207, 208, 219, 201, 202, 244, 247):
            raise LaundryAuthError(message)
        if code in (209, 210, 240):
            raise LaundryNotFoundError(message)
        if code in (104, 240):
            raise LaundryBookingError(message, code=code)
        raise LaundryConnectionError(message)

    # -- lifecycle --------------------------------------------------------
    async def async_connect(self) -> None:
        """Log in (or validate a supplied session) and load the account.

        The live service wants three steps, in this order:

        1. ``System/App3`` issues an anonymous session and the function list;
        2. ``System/Localization3`` with the tenant ``domain`` binds that session
           to the tenant (the session id changes);
        3. ``User/Login4`` with ``domain``, the credentials and the bound session
           returns the user session.

        Calling ``User/Login3`` (the older API) on a v5 tenant answers
        ``Return 224`` even for a bogus username, which is how this was found: the
        endpoint is simply not enabled for the app.
        """
        if self._session_id:
            await self._get("User/Home3")
            return
        if not self._username or not self._password:
            raise LaundryAuthError("Username and password are required")

        app = await self._get("System/App3", session="")
        anonymous = str(app.get("Session") or "")
        if not anonymous:
            raise LaundryConnectionError("The server issued no anonymous session")

        localized = await self._get("System/Localization3", session=anonymous, domain=self._domain)
        anonymous = str(localized.get("Session") or anonymous)
        if localized.get("AppName"):
            self._server_name = str(localized["AppName"])

        payload = await self._get(
            "User/Login4",
            session=anonymous,
            username=self._username,
            password=self._password,
            language=self._language,
            guid=self._device_id,
            domain=self._domain,
        )
        session = payload.get("Session") or payload.get("session")
        if not session:
            raise LaundryAuthError("Login succeeded but no session id was returned")
        self._session_id = str(session)
        _LOGGER.debug("Logged in to %s (%s)", self._base_url, self._domain)

    async def async_fetch_snapshot(self) -> Snapshot:
        """Read the user overview and the live board.

        ``User/Home3`` carries the account and the balance (a "Saldo" section
        whose rows are label/value pairs), ``Location/Live5`` the rooms and their
        machines. The payloads are UI descriptions — sections, rows, cells — so
        the parsers below walk the tree by section name rather than by a schema.
        """
        if not self._session_id:
            raise LaundryAuthError("Not logged in")
        now = datetime.now(UTC)

        home = await self._get("User/Home3")
        live = await self._get("Location/Live5")
        bookings = await self._get("User/Bookings5")
        messages = await self._get("User/Messages1")
        calendar = await self._get("Location/Calendar4")
        try:
            statement = await self._get("User/Statement5")
        except (LaundryAuthError, LaundryConnectionError, LaundryNotFoundError) as err:
            _LOGGER.debug("History statement unavailable: %s", err)
            statement = {}

        account = self._parse_account_summary(home)
        venues, machines = self._parse_live_board(live)
        events = self._parse_messages(messages)
        history, periods = self._parse_history(statement, events, venues, machines)
        rules = self._parse_booking_rules(bookings, venues, machines, calendar=calendar)
        machines = _with_history(machines, events, self._parse_calendar_slots(calendar))
        machines = _mark_from_slots(machines)
        reservations = tuple(self._own_bookings(bookings, venues, machines, rules, now))
        bookable_venues = {rule.venue_id for rule in rules if rule.enabled and rule.machine_ids}
        bookable_machines = {
            (rule.venue_id, machine_id)
            for rule in rules
            if rule.enabled
            for machine_id in rule.machine_ids
        }
        venues = [replace(venue, bookable=venue.id in bookable_venues) for venue in venues]
        machines = [
            replace(machine, bookable=(machine.venue_id, machine.id) in bookable_machines)
            for machine in machines
        ]
        machines = _mark_my_runs(machines, reservations)

        if not venues:
            venues = [
                Venue(
                    id=slugify(self._server_name or "laundry"),
                    name=self._server_name or "Laundry",
                    provider_id=self.provider_id,
                )
            ]

        return Snapshot(
            provider_id=self.provider_id,
            fetched_at=now,
            account=account,
            venues=tuple(venues),
            machines=tuple(machines),
            reservations=reservations,
            reservation_rules=tuple(rules),
            history=history,
            history_periods=periods,
            server_time=None,
        )

    # -- operations -------------------------------------------------------
    async def _booking_context(
        self, machine_id: str, venue_id: str | None
    ) -> tuple[Machine, Venue, ReservationRule]:
        """Resolve the public machine ID to its unique vendor calendar."""
        venues, machines = self._parse_live_board(await self._get("Location/Live5"))
        candidates = [
            machine
            for machine in machines
            if machine.id == machine_id and (venue_id is None or machine.venue_id == venue_id)
        ]
        if len(candidates) != 1:
            raise LaundryNotFoundError("No unique e-vaskeri machine matches the request")
        machine = candidates[0]
        (venue,) = [venue for venue in venues if venue.id == machine.venue_id]
        bookings = await self._get("User/Bookings5")
        rules = [
            rule
            for rule in self._parse_booking_rules(bookings, venues, machines)
            if rule.venue_id == machine.venue_id and machine.id in rule.machine_ids
        ]
        if len(rules) != 1 or rules[0].extra.get("calendar_id") is None:
            raise LaundryBookingError("No unique booking calendar is available for this machine")
        return machine, venue, rules[0]

    async def async_slots(
        self,
        machine_id: str,
        start_date: date,
        days: int = 1,
        *,
        venue_id: str | None = None,
    ) -> dict[str, Any]:
        """Read one machine's turns in the requested calendar date range."""
        if not self._session_id:
            raise LaundryAuthError("Not logged in")
        if type(days) is not int or not 1 <= days <= 14:
            raise LaundryBookingError("days must be an integer from 1 to 14")
        machine, venue, rule = await self._booking_context(machine_id, venue_id)
        first = _calendar_date(rule.extra.get("window_from"))
        last = _calendar_date(rule.extra.get("window_to"))
        slots: list[dict[str, Any]] = []
        query_start = max(start_date, first) if first else start_date
        query_days = days - (query_start - start_date).days
        if last:
            query_days = min(query_days, (last - query_start).days + 1)
        if query_days > 0:
            calendar_id = rule.extra["calendar_id"]
            page = await self._get(
                "Location/Calendar5",
                date=query_start.isoformat(),
                days=query_days,
                calendarid=calendar_id,
            )
            for section, calendar in _ui_rows(page, "Calendar"):
                if str(calendar.get("CalendarId")) != str(calendar_id) or (
                    section.get("Title") and section["Title"] != venue.name
                ):
                    continue
                positions = [
                    i
                    for i, unit in enumerate(_ui_objects(calendar.get("Units")))
                    if unit.get("Text") == machine.name
                ]
                if len(positions) != 1:
                    continue
                position = positions[0]
                first = _calendar_date(calendar.get("From")) or first
                last = _calendar_date(calendar.get("To")) or last
                for day in _ui_objects(calendar.get("Days")):
                    actual = _calendar_date(day.get("Date"))
                    if (
                        actual is None
                        or not 0 <= (actual - query_start).days < query_days
                        or (first and actual < first)
                        or (last and actual > last)
                    ):
                        # The API can substitute today for an invalid request.
                        continue
                    for turn, begin, end in self._calendar_turns(calendar, day, actual):
                        occupied = list(coerce_iterable(turn.get("Occupied")))
                        if turn.get("Type") in (3, 4) or position >= len(occupied):
                            continue
                        code = _int_or_none(occupied[position])
                        if code is None:
                            continue
                        slots.append(
                            {
                                "start": begin.isoformat(),
                                "end": end.isoformat(),
                                "taken": code != 0,
                                "mine": code == 7,
                            }
                        )
        return {
            "machine_id": machine.id,
            "machine_name": machine.name,
            "from": first.isoformat() if first else None,
            "to": last.isoformat() if last else None,
            "slots": sorted(slots, key=lambda slot: slot["start"]),
        }

    async def async_book(
        self,
        machine_id: str,
        *,
        venue_id: str | None = None,
        start: datetime | None = None,
        duration: timedelta | None = None,
    ) -> Reservation:
        """Book an exact calendar turn (or the next free one within seven days).

        The vendor sets the turn length; the generic service's duration does not
        change it. Action sessions never replace the regular account session.
        """
        if not self._session_id:
            raise LaundryAuthError("Not logged in")
        now = datetime.now(UTC)
        requested = as_utc(start)
        if requested is not None and requested < now:
            raise LaundryBookingError("The requested turn has already started")
        machine, venue, rule = await self._booking_context(machine_id, venue_id)
        if not rule.enabled or rule.exhausted:
            raise LaundryBookingError("No reservations are available for this category")
        params = {
            "date": (requested or now).astimezone(self._tz).date().isoformat(),
            "days": 1 if requested is not None else 7,
            "calendarid": rule.extra["calendar_id"],
        }
        page = await self._get("Location/Calendar5", **params)
        for section, calendar in _ui_rows(page, "Calendar"):
            if (
                str(calendar.get("CalendarId")) != str(params["calendarid"])
                or (section.get("Title") and section["Title"] != venue.name)
                or calendar.get("Disabled")
            ):
                continue
            units = list(_ui_objects(calendar.get("Units")))
            positions = [i for i, unit in enumerate(units) if unit.get("Text") == machine.name]
            if len(positions) != 1:
                continue
            position = positions[0]
            for day in _ui_objects(calendar.get("Days")):
                for turn, turn_start, turn_end in self._calendar_turns(
                    calendar, day, day.get("Date")
                ):
                    if turn_start < now or (requested is not None and turn_start != requested):
                        continue
                    occupied = list(coerce_iterable(turn.get("Occupied")))
                    if position >= len(occupied) or occupied[position] != 0:
                        continue
                    token = _action_session(turn.get("Session"))
                    if token is None:
                        continue
                    if turn.get("Type") == 6:
                        choices = await self._get("User/BookingMore4", session=token)
                        matches = [
                            book
                            for _, book in _ui_rows(choices, "Book")
                            if tuple(coerce_iterable(book.get("Infos")))[:1] == (machine.name,)
                            and str(book.get("CalendarId")) == str(params["calendarid"])
                            and book.get("Occupied") == 0
                        ]
                        token = (
                            _action_session(matches[0].get("Session"))
                            if len(matches) == 1
                            else None
                        )
                        if token is None:
                            continue
                        await self._get(
                            "User/BookingMore4", session=token, action_result=RETURN_BOOKED
                        )
                    elif turn.get("Type") == 0 and len(units) == 1:
                        await self._get(
                            "Location/Calendar5",
                            session=token,
                            action_result=RETURN_BOOKED,
                            **params,
                        )
                    else:
                        continue
                    return _make_reservation(
                        machine.venue_id, machine.id, machine.name, turn_start, turn_end, now
                    )
        raise LaundryBookingError("No matching turn is available for this machine")

    async def async_cancel(self, reservation_id: str, *, venue_id: str | None = None) -> None:
        """Resolve a stable reservation ID to a fresh vendor cancellation token."""
        if not self._session_id:
            raise LaundryAuthError("Not logged in")
        venues, machines = self._parse_live_board(await self._get("Location/Live5"))
        calendar = await self._get("Location/Calendar4")
        bookings = await self._get("User/Bookings5")
        rules = self._parse_booking_rules(bookings, venues, machines, calendar=calendar)
        matches = [
            reservation
            for reservation in self._own_bookings(
                bookings, venues, machines, rules, datetime.now(UTC)
            )
            if reservation.id == reservation_id
            and (venue_id is None or reservation.venue_id == venue_id)
        ]
        token = (
            matches[0].extra.get("session") if len(matches) == 1 and matches[0].can_cancel else None
        )
        if token is None:
            raise LaundryNotFoundError("No matching cancellable e-vaskeri reservation")
        await self._get("User/Bookings4", session=token, action_result=RETURN_CANCELLED)

    def _own_bookings(
        self,
        payload: Mapping[str, Any],
        venues: Sequence[Venue],
        machines: Sequence[Machine],
        rules: Sequence[ReservationRule],
        now: datetime,
    ) -> Iterator[Reservation]:
        """Decode account reservations, independently of the BookNew quota counts."""
        local_today = now.astimezone(self._tz).date()
        for section, book in _ui_rows(payload, "Book"):
            if section.get("Title") != "Dine kommende reservationer" and book.get("Occupied") != 7:
                continue
            info = list(coerce_iterable(book.get("Infos")))
            name = info[0].strip() if info and isinstance(info[0], str) else None
            venue_labels = (section.get("Title"), *coerce_iterable(section.get("Description")))
            venue_ids = {venue.id for venue in venues if venue.name in venue_labels}
            # Account-level sections may not name a venue. Only attach the
            # reservation to a board machine when its exact name is unambiguous.
            found = [
                machine
                for machine in machines
                if machine.name.strip() == name and (not venue_ids or machine.venue_id in venue_ids)
            ]
            if len(found) == 1:
                venue_id, machine_id = found[0].venue_id, found[0].id
            else:
                _LOGGER.warning("No unique live-board machine for e-vaskeri reservation %r", name)
                machine_id = None
                if len(venue_ids) == 1:
                    venue_id = next(iter(venue_ids))
                elif len(venues) == 1:
                    venue_id = venues[0].id
                elif not venues:
                    venue_id = slugify(self._server_name or "laundry")
                else:
                    venue_id = ""
            first, last = _reservation_window(
                rules, venue_id, machine_id, name, book.get("CalendarId")
            )
            day = _upcoming_date(book, local_today, first, last)
            time_label = str(info[1]) if len(info) > 1 else ""
            clock = re.search(r"(\d{1,2}):(\d{2})\s*[-–]\s*(\d{1,2}):(\d{2})", time_label)
            if day is None or clock is None:
                _LOGGER.warning(
                    "Cannot resolve e-vaskeri reservation for %r (DayName=%r, Day=%r, Month=%r, time=%r)",
                    name,
                    book.get("DayName"),
                    book.get("Day"),
                    book.get("Month"),
                    time_label,
                )
                continue
            h1, m1, h2, m2 = map(int, clock.groups())
            if h1 > 23 or m1 > 59 or h2 > 24 or m2 > 59 or (h2 == 24 and m2 != 0):
                _LOGGER.warning(
                    "Invalid time %r for e-vaskeri reservation for %r on %s", time_label, name, day
                )
                continue
            local_midnight = datetime.combine(day, datetime.min.time(), tzinfo=self._tz)
            start = local_midnight + timedelta(hours=h1, minutes=m1)
            end = local_midnight + timedelta(hours=h2, minutes=m2)
            if end < start:
                end += timedelta(days=1)
            yield _make_reservation(
                venue_id,
                machine_id,
                name,
                start,
                end,
                now,
                can_cancel=book.get("Text") == "Slet",
                session=_action_session(book.get("Session")),
            )

    def _calendar_turns(
        self, calendar: Mapping[str, Any], day: Mapping[str, Any], date_value: Any
    ) -> Iterator[tuple[Mapping[str, Any], datetime, datetime]]:
        """Read turn boundaries using the vendor's local clock and signed Crop."""
        local_day = _calendar_date(date_value)
        if local_day is None:
            return
        midnight = datetime.combine(local_day, datetime.min.time(), tzinfo=self._tz)
        minute = int(_extract_number(calendar.get("Start")) or 0)
        for turn in _ui_objects(day.get("Turns")):
            length = int(_extract_number(turn.get("Duration")) or 0)
            crop = min(0, int(_extract_number(turn.get("Crop")) or 0))
            minute += crop
            begin = midnight + timedelta(minutes=minute)
            minute += length
            end = midnight + timedelta(minutes=minute)
            if length > 0:
                yield turn, begin.astimezone(UTC), end.astimezone(UTC)

    # -- payload decoding (v5 "UI description" payloads) --------------------
    @staticmethod
    def _section(nodes: Any, name: str) -> Mapping[str, Any] | None:
        """Return the first section whose Name or Title matches ``name``."""
        for section in coerce_iterable(nodes):
            if not isinstance(section, Mapping):
                continue
            label = str(section.get("Name") or section.get("Title") or "")
            if label.strip().lower() == name.strip().lower():
                return section
        return None

    @staticmethod
    def _units(section: Mapping[str, Any] | None) -> list[Mapping[str, Any]]:
        """Return every unit of a live-board section."""
        if not section:
            return []
        found: list[Mapping[str, Any]] = []
        for row in coerce_iterable(section.get("Rows")):
            if not isinstance(row, Mapping):
                continue
            for unit in coerce_iterable(row.get("Units")):
                if isinstance(unit, Mapping) and unit.get("Text"):
                    found.append(unit)
        return found

    def _parse_live_board(self, live: Mapping[str, Any]) -> tuple[list[Venue], list[Machine]]:
        """Return rooms and machines from a ``Location/Live5`` payload."""
        venues: list[Venue] = []
        machines: list[Machine] = []
        for section in coerce_iterable(live.get("Sections")):
            if not isinstance(section, Mapping):
                continue
            title = str(section.get("Title") or section.get("Name") or "Laundry")
            name = str(section.get("Name") or "")
            location_id = None
            match = re.search(r"(\d+)\s*$", name) or re.search(r"(\d+)\s*$", title)
            if match:
                location_id = int(match.group(1))
            venues.append(
                Venue(
                    id=slugify(title),
                    name=title,
                    provider_id=self.provider_id,
                    bookable=False,
                    extra={"location_id": location_id, "section": name},
                )
            )
            venue_id = venues[-1].id
            seen: dict[str, int] = {}
            for unit in self._units(section):
                unit_name = str(unit["Text"]).strip()
                machine_id = self._unit_id(unit, unit_name)
                seen[machine_id] = seen.get(machine_id, 0) + 1
                if seen[machine_id] > 1:
                    machine_id = f"{machine_id}_{seen[machine_id]}"
                raw_status = str(unit.get("Status") or "")
                process = str(unit.get("Process") or "")
                remaining = self._parse_remaining(process) if process else None
                program, temperature = self._parse_program(process) if process else (None, None)
                machines.append(
                    Machine(
                        id=machine_id,
                        name=unit_name,
                        venue_id=venue_id,
                        kind=self._map_kind(unit_name),
                        state=self._map_state(raw_status, remaining),
                        remaining=remaining,
                        program=program,
                        temperature=temperature,
                        available_at=(
                            now_plus(remaining) if remaining and remaining > timedelta(0) else None
                        ),
                        bookable=False,
                        raw_status=raw_status,
                        extra={"process": process} if process else {},
                    )
                )
        return venues, machines

    @staticmethod
    def _unit_id(unit: Mapping[str, Any], name: str) -> str:
        """Return a stable machine id: the token in the unit's SVG path."""
        svg = str(unit.get("SVG") or "")
        token = svg.rsplit("/", 1)[-1].strip()
        return token or slugify(name)

    def _parse_messages(self, messages: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
        """Return finished-run events per machine from ``User/Messages1``.

        Each section is one notification: the title is when it was sent and the
        row says which machine finished ("🏁 Vaskemaskine 3, Ryttervænget 28 er
        færdig"). Those are the account's own runs — the vendor only notifies you
        about your machines — so this is a genuine usage history.
        """
        events: dict[str, list[dict[str, Any]]] = {}
        pattern = re.compile(r"\b(Vaskemaskine|Tørretumbler|Tumbler|Mangel)\s*([\d&\s]+)")
        for section in coerce_iterable(messages.get("Sections")):
            if not isinstance(section, Mapping):
                continue
            when = _parse_danish_stamp(str(section.get("Title") or ""), self._tz)
            if when is None:
                continue
            for row in coerce_iterable(section.get("Rows")):
                if not isinstance(row, Mapping):
                    continue
                text = " ".join(
                    str(cell) for cell in (row.get("Columns2") or {}).get("Cells") or []
                )
                match = pattern.search(text)
                if not match:
                    continue
                location = re.search(r"^,\s*(.+?)\s+er færdig", text[match.end() :])
                for name in _machine_names(match.group(1), match.group(2)):
                    events.setdefault(name, []).append(
                        {
                            "at": when.isoformat(),
                            "kind": "finished",
                            "label": f"{name} finished",
                            "venue_id": slugify(location[1]) if location else None,
                        }
                    )
        for entries in events.values():
            entries.sort(key=lambda item: item["at"], reverse=True)
        return events

    def _parse_history(
        self,
        statement: Mapping[str, Any],
        events: Mapping[str, list[dict[str, Any]]],
        venues: Sequence[Venue],
        machines: Sequence[Machine],
    ) -> tuple[tuple[HistoryItem, ...], tuple[HistoryPeriod, ...]]:
        """Read charged runs and daily totals, then add unambiguous finishes."""
        locations = {
            venue.extra.get("location_id"): venue.id
            for venue in venues
            if venue.extra.get("location_id") is not None
        }
        machine_by_room = {(machine.venue_id, machine.name): machine for machine in machines}
        runs: list[HistoryItem] = []
        periods: list[HistoryPeriod] = []
        for receipt in coerce_iterable(statement.get("Receipts")):
            if not isinstance(receipt, Mapping):
                continue
            day = _parse_statement_day(str(receipt.get("Title") or ""))
            if day is None:
                continue
            lines = receipt.get("Lines")
            if not isinstance(lines, list) or not lines:
                continue  # Payments are not runs or charge periods.
            location = receipt.get("LocationId")
            venue_id = locations.get(location) if isinstance(location, int) else None
            raw_currency = receipt.get("Currency") or statement.get("Currency")
            currency = (
                raw_currency
                if isinstance(raw_currency, str) and re.fullmatch(r"[A-Z]{3}", raw_currency)
                else None
            )
            receipt_runs: list[HistoryItem] = []
            for line in lines:
                if not isinstance(line, Mapping):
                    continue
                name = str(line.get("Unit") or "").strip()
                machine = machine_by_room.get((venue_id, name)) if venue_id else None
                amount = _statement_amount(line.get("Amount"))
                kind = run_charge_kind(
                    name,
                    amount,
                    returned=line.get("Returned") is True,
                    machine_kind=machine.kind if machine else None,
                )
                clock = re.fullmatch(r"(\d{1,2}):(\d{2})", str(line.get("Time") or ""))
                if kind is None or clock is None:
                    continue
                try:
                    started = datetime(
                        day.year, day.month, day.day, *map(int, clock.groups()), tzinfo=self._tz
                    )
                except ValueError:
                    continue
                programme = str(line.get("Text") or "").strip() or None
                duration = re.search(r"\b(\d+)\s*minutter?\b", programme or "")
                receipt_runs.append(
                    HistoryItem(
                        machine=name,
                        venue_id=venue_id,
                        kind=kind,
                        machine_id=machine.id if machine else None,
                        started=started,
                        programme=programme,
                        duration_min=int(duration[1]) if duration else None,
                        price=amount if currency else None,
                        currency=currency,
                    )
                )
            runs.extend(receipt_runs)
            # LinesTotal is a net statement figure and can include adjustments.
            prices = [run.price for run in receipt_runs if run.price is not None]
            if currency and prices and len(prices) == len(receipt_runs):
                periods.append(
                    HistoryPeriod(venue_id, day.isoformat(), sum(prices, Decimal(0)), currency)
                )
        runs = self._merge_history_finishes(runs, events, machines)
        return (
            tuple(sorted(runs, key=lambda run: run.at.astimezone(UTC), reverse=True)),
            tuple(sorted(periods, key=lambda period: period.label, reverse=True)),
        )

    def _merge_history_finishes(
        self,
        runs: list[HistoryItem],
        events: Mapping[str, list[dict[str, Any]]],
        machines: Sequence[Machine],
    ) -> list[HistoryItem]:
        """Pair notices with the preceding charge, without inventing end times."""
        charges: dict[tuple[str | None, str], list[tuple[datetime, int]]] = {}
        for index, run in enumerate(runs):
            charges.setdefault((run.venue_id, run.machine), []).append(
                (run.at.astimezone(UTC), index)
            )
        for name, entries in events.items():
            by_charge: dict[int, list[tuple[datetime, int]]] = {}
            seen: set[tuple[str, datetime]] = set()
            for entry in entries:
                matching = [
                    m
                    for m in machines
                    if m.name == name
                    and (not entry.get("venue_id") or m.venue_id == entry["venue_id"])
                ]
                if len(matching) != 1:
                    continue
                machine = matching[0]
                finished = datetime.fromisoformat(entry["at"])
                key = (machine.venue_id, finished)
                if key in seen:
                    continue
                seen.add(key)
                preceding = [
                    (at, index)
                    for at, index in charges.get((machine.venue_id, name), [])
                    if timedelta(0) <= finished - at <= timedelta(hours=3)
                ]
                if not preceding:
                    runs.append(
                        HistoryItem(
                            machine=name,
                            machine_id=machine.id,
                            venue_id=machine.venue_id,
                            kind=machine.kind,
                            finished=finished.astimezone(self._tz),
                        )
                    )
                    continue
                latest = max(at for at, _ in preceding)
                candidates = [index for at, index in preceding if at == latest]
                if len(candidates) == 1:
                    minutes = int((finished - latest).total_seconds() / 60)
                    # A charge immediately before a finish may be a top-up or
                    # another cycle. Do not label it as a one-minute run.
                    if minutes >= 5:
                        by_charge.setdefault(candidates[0], []).append((finished, minutes))
            for index, candidates in by_charge.items():
                if len(candidates) == 1:
                    finished, minutes = candidates[0]
                    runs[index] = replace(
                        runs[index],
                        finished=finished.astimezone(self._tz),
                        duration_min=minutes,
                    )
        return runs

    def _parse_calendar_slots(self, calendar: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
        """Return booked/free slots per machine from ``Location/Calendar4``.

        Each calendar covers one machine group: ``Units`` gives the machine order
        and every day's ``Turns`` carry an ``Occupied`` list in that same order —
        a non-zero value means that unit is taken for that 120-minute turn.
        """
        slots: dict[str, list[dict[str, Any]]] = {}
        # Each day's turns carry no date of their own; the top-level Days list
        # supplies the date for the same index in every calendar.
        day_dates = [
            self._parse_time(day.get("Date"))
            for day in coerce_iterable(calendar.get("Days"))
            if isinstance(day, Mapping)
        ]
        for entry in coerce_iterable(calendar.get("Calendars")):
            if not isinstance(entry, Mapping):
                continue
            units = [str(unit.get("Text") or "") for unit in coerce_iterable(entry.get("Units"))]
            start_minute = _int_or_none(entry.get("Start")) or 0
            for day_index, day in enumerate(coerce_iterable(entry.get("Days"))):
                if not isinstance(day, Mapping):
                    continue
                day_start = day_dates[day_index] if day_index < len(day_dates) else None
                if day_start is None:
                    continue
                offset = timedelta(0)
                for turn in coerce_iterable(day.get("Turns")):
                    if not isinstance(turn, Mapping):
                        continue
                    turn_length = _int_or_none(turn.get("Duration")) or 120
                    # The vendor's Date/Start/Now are all in the laundry's local
                    # time; it never sends an offset, so apply the configured zone.
                    local_midnight = day_start.astimezone(self._tz).replace(
                        hour=0, minute=0, second=0, microsecond=0
                    )
                    slot_start = as_utc(local_midnight + timedelta(minutes=start_minute) + offset)
                    offset += timedelta(minutes=turn_length)
                    if slot_start is None:
                        continue
                    # 3 = closed outside opening hours, 4 = the closing turn. The
                    # open ones carry Occupied per unit: 0 free, anything else taken.
                    if turn.get("Type") in (3, 4):
                        continue
                    occupied = turn.get("Occupied") or []
                    for position, unit_name in enumerate(units):
                        if position >= len(occupied):
                            continue
                        # Occupied codes, from the booking calendar's own text
                        # switch: 7 = this account's turn, 8 = someone else's,
                        # 9 = offline. Anything else non-zero is "taken".
                        code = _int_or_none(occupied[position]) or 0
                        slots.setdefault(unit_name, []).append(
                            {
                                "start": slot_start.isoformat(),
                                "end": (slot_start + timedelta(minutes=turn_length)).isoformat(),
                                "taken": code != 0,
                                "mine": code == 7,
                            }
                        )
        for entries in slots.values():
            entries.sort(key=lambda item: item["start"])
        return slots

    def _parse_booking_rules(
        self,
        bookings: Mapping[str, Any],
        venues: Sequence[Venue],
        machines: Sequence[Machine],
        *,
        calendar: Mapping[str, Any] | None = None,
    ) -> list[ReservationRule]:
        """Return the reservation quotas from a ``User/Bookings5`` payload.

        Each section is one room and each ``BookNew`` row one *category* ("Vaskemaskine
        2 - 6", "Vaskemaskine 7"). The quota is per category — the row says how many
        reservations are left for that category — so the rule carries the scope and
        the machines it covers, which is what lets the UI grey out the right buttons
        instead of assuming one global limit.
        """
        rules: list[ReservationRule] = []
        by_location = {venue.extra.get("location_id"): venue for venue in venues}
        for section in coerce_iterable(bookings.get("Sections")):
            if not isinstance(section, Mapping):
                continue
            title = str(section.get("Title") or "")
            name = str(section.get("Name") or "")
            match = re.search(r"(\d+)\s*$", name)
            location_id = int(match.group(1)) if match else None
            venue = by_location.get(location_id) or next(
                (v for v in venues if v.name == title), (venues[0] if venues else None)
            )
            if venue is None:
                continue
            for row in coerce_iterable(section.get("Rows")):
                if not isinstance(row, Mapping):
                    continue
                entry = row.get("BookNew")
                if not isinstance(entry, Mapping):
                    continue
                if entry.get("CalendarId") is None:
                    # Bookings5 also carries a summary row ("Ny reservation") that
                    # is not a category; turning it into a rule created a quota
                    # sensor with no value.
                    continue
                label = str(entry.get("Top") or entry.get("Text") or "Reservation")
                foot = str(entry.get("Foot") or "")
                remaining = _first_int(foot) if "reservation" in foot.lower() else None
                covered = tuple(
                    machine.id
                    for machine in machines
                    if machine.venue_id == venue.id and _label_covers(label, machine.name)
                )
                first = _calendar_date(entry.get("From"))
                last = _calendar_date(entry.get("To"))
                for group in _ui_objects((calendar or {}).get("Calendars")):
                    if str(group.get("CalendarId")) == str(entry["CalendarId"]) and (
                        str(group.get("LocationId")) == str(location_id)
                        if group.get("LocationId") is not None
                        else str(group.get("Text") or "").startswith(f"{venue.name},")
                        or len(venues) == 1
                    ):
                        first = _calendar_date(group.get("From")) or first
                        last = _calendar_date(group.get("To")) or last
                        break
                rules.append(
                    ReservationRule(
                        id=f"{venue.id}:{entry.get('CalendarId') or slugify(label)}",
                        venue_id=venue.id,
                        label=label,
                        scope=ReservationScope.CATEGORY,
                        remaining=remaining,
                        enabled=bool(entry.get("Enabled", True)),
                        machine_ids=covered,
                        extra={
                            "calendar_id": entry.get("CalendarId"),
                            "location_id": entry.get("LocationId"),
                            "window_from": first.isoformat() if first else None,
                            "window_to": last.isoformat() if last else None,
                            "booking_timezone": str(self._tz),
                            "foot": foot,
                        },
                    )
                )
        return rules

    def _parse_account_summary(self, home: Mapping[str, Any]) -> Account:
        """Return the account name and balance from a ``User/Home3`` payload."""
        account = Account(name=self._username or None)
        user = home.get("User")
        if isinstance(user, Mapping):
            screen_name = user.get("Text") or user.get("ScreenName")
            if screen_name:
                account = Account(
                    name=str(screen_name),
                    balance=account.balance,
                    currency=account.currency,
                )

        saldo = self._section(home.get("Sections"), "Saldo")
        if saldo:
            for row in coerce_iterable(saldo.get("Rows")):
                if not isinstance(row, Mapping):
                    continue
                cells = self._row_cells(row)
                if len(cells) < 2:
                    continue
                label, value = cells[0].lower(), cells[1]
                if "saldo" not in label:
                    continue
                amount = parse_decimal(value, decimal_separator=",")
                currency = "DKK" if "kr" in value.lower() else None
                account = Account(
                    name=account.name,
                    balance=amount,
                    currency=currency,
                )
                break
        return account

    @staticmethod
    def _row_cells(row: Mapping[str, Any]) -> list[str]:
        """Return the text cells of a UI row, flattened."""
        cells = row.get("Cells")
        if cells is None and isinstance(row.get("Columns2"), Mapping):
            cells = row["Columns2"].get("Cells")
        out: list[str] = []
        for cell in coerce_iterable(cells):
            text = cell if isinstance(cell, str) else json.dumps(cell)
            out.append(str(text).strip())
        return out

    # -- parsing helpers --------------------------------------------------
    def _parse_time(self, value: Any) -> datetime | None:
        """Parse a vendor timestamp (ISO, epoch seconds/millis or dotted date)."""
        if value in (None, "", 0, "0"):
            return None
        if isinstance(value, (int, float)):
            seconds = float(value)
            if seconds > 1e11:  # milliseconds
                seconds /= 1000.0
            return datetime.fromtimestamp(seconds, UTC)
        text = str(value).strip()
        if re.fullmatch(r"\d{10,13}", text):
            return self._parse_time(int(text))
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            for fmt in ("%d-%m-%Y %H:%M", "%Y-%m-%d %H:%M", "%Y%m%d%H%M%S", "%d/%m/%Y %H:%M"):
                try:
                    parsed = datetime.strptime(text, fmt)
                    break
                except ValueError:
                    continue
            else:
                return None
        return as_utc(parsed)

    def _combine(self, date_part: Any, time_part: Any) -> datetime | None:
        """Combine a vendor date and time into one aware datetime."""
        if not date_part or not time_part:
            return None
        text = f"{str(date_part).strip()} {str(time_part).strip()}"
        for fmt in ("%Y-%m-%d %H:%M", "%d-%m-%Y %H:%M", "%d/%m/%Y %H:%M", "%Y%m%d %H:%M"):
            try:
                return as_utc(datetime.strptime(text, fmt))
            except ValueError:
                continue
        return None

    @staticmethod
    def _parse_program(value: Any) -> tuple[str | None, int | None]:
        """Split the programme label and temperature out of ``Process``.

        The field carries whichever parts the machine reports, e.g.
        ``"Resttid 36 minutter"`` (time only) or
        ``"Kulørt 60° · Resttid 12 minutter"`` (programme, temperature and time).
        Only what is actually present is returned — nothing is invented.
        """
        if not value:
            return None, None
        text = str(value).strip()
        temperature = None
        match = re.search(r"(\d{2,3})\s*(?:°|grader|\bC\b)", text)
        if match:
            temperature = int(match.group(1))
        without_remaining = re.sub(
            r"(?:resttid|remaining|tid)\b[^·,;]*$", "", text, flags=re.IGNORECASE
        ).strip(" ·,;:-")
        if not without_remaining:
            return None, temperature
        if re.fullmatch(r"\d{2,3}\s*°?", without_remaining):
            return None, temperature
        return without_remaining, temperature

    @staticmethod
    def _parse_remaining(value: Any) -> timedelta | None:
        """Return a remaining-time delta from Danish/English process text."""
        if not value:
            return None
        text = str(value).lower()
        hours = re.search(r"(\d+)\s*(?:time|hour)", text)
        minutes = re.search(r"(\d+)\s*(?:minut|minute|min)", text)
        if hours or minutes:
            return timedelta(
                hours=int(hours.group(1)) if hours else 0,
                minutes=int(minutes.group(1)) if minutes else 0,
            )
        if ":" in text:
            parts = text.split(":")
            try:
                return timedelta(minutes=int(parts[0]), seconds=int(parts[-1]))
            except ValueError:
                return None
        number = _extract_number(text)
        if number is None:
            return None
        return timedelta(seconds=number) if number > 600 else timedelta(minutes=number)

    @staticmethod
    def _map_state(raw: str, remaining: timedelta | None) -> MachineState:
        """Normalise a vendor status word (Danish and English)."""
        key = re.sub(r"[\s_-]+", "", raw.strip().lower())
        for word, state in _STATE_WORDS.items():
            if re.sub(r"[\s_-]+", "", word) == key:
                return state
        if remaining is not None:
            return MachineState.RUNNING if remaining > timedelta(0) else MachineState.FINISHED
        return MachineState.UNKNOWN

    @staticmethod
    def _map_kind(name: str) -> MachineKind:
        """Guess the appliance kind from its name."""
        lowered = name.lower()
        for words, kind in _KIND_WORDS:
            if any(word in lowered for word in words):
                return kind
        return MachineKind.UNKNOWN


_MONTHS: dict[str, int] = {
    "januar": 1,
    "februar": 2,
    "marts": 3,
    "april": 4,
    "maj": 5,
    "juni": 6,
    "juli": 7,
    "august": 8,
    "september": 9,
    "oktober": 10,
    "november": 11,
    "december": 12,
}


def _parse_statement_day(text: str) -> date | None:
    """Parse a statement heading containing an explicit Danish calendar date."""
    match = re.search(r"(\d{1,2})\.\s*([a-zæøå]+)\s+(\d{4})\s*$", text.lower())
    if not match or match[2] not in _MONTHS:
        return None
    try:
        return date(int(match[3]), _MONTHS[match[2]], int(match[1]))
    except ValueError:
        return None


def _statement_amount(value: Any) -> Decimal | None:
    """Statement5 amounts are integer minor units (1200 is DKK 12.00)."""
    if not isinstance(value, int) or isinstance(value, bool):
        return None
    return Decimal(value).scaleb(-2)


def _parse_danish_stamp(text: str, tz: ZoneInfo | None = None) -> datetime | None:
    """Parse a notification title such as "i går, 29.  november kl. 18:54"."""
    if not text:
        return None
    day_match = re.search(r"(\d{1,2})\.\s*([a-zæøå]+)", text, flags=re.IGNORECASE)
    time_match = re.search(r"kl\.?\s*(\d{1,2}):(\d{2})", text)
    if not time_match:
        return None
    hour, minute = int(time_match.group(1)), int(time_match.group(2))
    zone = tz or UTC
    now = datetime.now(zone)
    if day_match:
        day = int(day_match.group(1))
        month = _MONTHS.get(day_match.group(2).lower())
        if month is None:
            return None
        year = now.year if month <= now.month else now.year - 1
        try:
            return as_utc(datetime(year, month, day, hour, minute, tzinfo=zone))
        except ValueError:
            return None
    if "i går" in text.lower():
        yesterday = now - timedelta(days=1)
        return as_utc(yesterday.replace(hour=hour, minute=minute, second=0, microsecond=0))
    return None


def _machine_names(kind: str, numbers: str) -> list[str]:
    """Expand "Vaskemaskine 2 & 3" into the individual machine names."""
    found: list[str] = []
    parts = re.split(r"[&,]", numbers)
    if len(parts) > 1:
        for part in parts:
            number = re.search(r"\d+", part)
            if number:
                found.append(f"{kind} {number.group(0)}")
        return found
    number = re.search(r"\d+", numbers)
    return [f"{kind} {number.group(0)}"] if number else []


def _with_history(
    machines: Sequence[Machine],
    events: Mapping[str, list[dict[str, Any]]],
    slots: Mapping[str, list[dict[str, Any]]],
) -> list[Machine]:
    """Attach the run history and the booked/free schedule to each machine."""
    now = datetime.now(UTC)
    enriched: list[Machine] = []
    for machine in machines:
        upcoming = [
            slot
            for slot in slots.get(machine.name, [])
            if datetime.fromisoformat(slot["end"]) >= now
        ][:12]
        extra = dict(machine.extra)
        if events.get(machine.name):
            extra["history"] = [
                {key: event[key] for key in ("at", "kind", "label")}
                for event in events[machine.name][:8]
            ]
        if upcoming:
            extra["slots"] = upcoming
        enriched.append(replace(machine, extra=extra) if extra != machine.extra else machine)
    return enriched


def _mark_from_slots(machines: Sequence[Machine]) -> list[Machine]:
    """Mark machines running on a slot the calendar says is this account's turn.

    ``Location/Calendar4`` marks a slot with 7 when it belongs to the logged-in
    account, so a machine that is running while one of my slots is current is my
    run — no reservation list required.
    """
    now = datetime.now(UTC)
    mine: set[str] = set()
    for machine in machines:
        for slot in machine.extra.get("slots") or []:
            if not slot.get("mine"):
                continue
            start = datetime.fromisoformat(slot["start"])
            end = datetime.fromisoformat(slot["end"])
            if start <= now < end:
                mine.add(machine.id)
    if not mine:
        return list(machines)
    return [
        replace(machine, booked_by_me=True) if machine.id in mine else machine
        for machine in machines
    ]


def _mark_my_runs(
    machines: Sequence[Machine], reservations: Sequence[Reservation]
) -> list[Machine]:
    """Mark machines whose current run belongs to this account.

    The live board does not say who started a machine, so the only evidence
    available is the account's own reservations: a reservation that covers *now*
    means the machine running right now is mine. With no reservations (or before
    the booking flow exists) nothing is claimed.
    """
    if not reservations:
        return list(machines)
    now = datetime.now(UTC)
    active = {
        reservation.machine_id
        for reservation in reservations
        if reservation.machine_id and reservation.start <= now < reservation.end
    }
    if not active:
        return list(machines)
    return [
        replace(machine, booked_by_me=True) if machine.id in active else machine
        for machine in machines
    ]


def _first_int(text: str) -> int | None:
    """Return the first integer in ``text`` (e.g. "Du har 2 reservationer tilbage")."""
    match = re.search(r"-?\d+", text.replace(".", "").replace(",", ""))
    return int(match.group(0)) if match else None


def _label_covers(label: str, machine_name: str) -> bool:
    """Return True when a category label ("Vaskemaskine 2 - 6") covers a machine.

    The vendor writes either a single number ("Vaskemaskine 7") or a range, and the
    machine names carry the same number, so compare the numbers rather than the text.
    """
    words = [w for w in re.findall(r"[^\W\d_]+", label.lower()) if w not in {"og", "til"}]
    if words and words[0] not in re.sub(r"\d+", " ", machine_name.lower()):
        return False  # "Vaskemaskine 2 - 6" never covers a dryer that happens to be 3
    numbers = [int(n) for n in re.findall(r"\d+", label)]
    if len(numbers) >= 2:
        low, high = min(numbers[0], numbers[1]), max(numbers[0], numbers[1])
        machine_numbers = [int(n) for n in re.findall(r"\d+", machine_name)]
        return any(low <= n <= high for n in machine_numbers)
    if numbers:
        return re.search(rf"\b{numbers[0]}\b", machine_name) is not None
    return False


def now_plus(delta: timedelta) -> datetime:
    """Return ``now + delta`` in UTC (used for a remaining-time estimate)."""
    return datetime.now(UTC) + delta


def _ui_objects(value: Any) -> Iterator[Mapping[str, Any]]:
    """Iterate over object nodes, ignoring unrelated UI nodes."""
    return (item for item in coerce_iterable(value) if isinstance(item, Mapping))


def _calendar_date(value: Any) -> date | None:
    """Read the vendor's local date without converting it to UTC."""
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _ui_rows(
    payload: Mapping[str, Any], key: str
) -> Iterator[tuple[Mapping[str, Any], Mapping[str, Any]]]:
    """Yield matching UI row objects with their containing section."""
    for section in _ui_objects(payload.get("Sections")):
        for row in _ui_objects(section.get("Rows")):
            item = row.get(key)
            if isinstance(item, Mapping):
                yield section, item


def _redact_response_body(body: str, *secrets: str | None) -> str:
    """Hide echoed credentials and session fields before taking an error preview."""
    body = re.sub(
        r'(?i)("session"\s*:\s*)(?:(?:"(?:\\.|[^"\\])*(?:"|$))|(?:\[[^\]]*(?:\]|$))|[^,}\s]+)',
        r'\1"[redacted]"',
        body,
    )
    body = re.sub(r"(?i)(\bsession=)[^\s&<>\"']+", r"\1[redacted]", body)
    variants = {
        variant
        for secret in secrets
        if secret
        for variant in (
            secret,
            quote(secret, safe=""),
            quote_plus(secret),
            escape(secret),
            json.dumps(secret)[1:-1],
        )
    }
    if variants:
        pattern = "|".join(re.escape(value) for value in sorted(variants, key=len, reverse=True))
        body = re.sub(pattern, "[redacted]", body)
    return body


def _action_session(value: Any) -> str | None:
    """Accept a scalar or singleton token, never guess among multiple actions."""
    if isinstance(value, list) and len(value) == 1:
        value = value[0]
    return value if isinstance(value, str) and value.strip() else None


def _reservation_window(
    rules: Sequence[ReservationRule],
    venue_id: str,
    machine_id: str | None,
    machine_name: str | None,
    calendar_id: Any,
) -> tuple[date | None, date | None]:
    """Use a specific category, or a common window when the category is unknown."""
    venue_rules = [rule for rule in rules if rule.venue_id == venue_id]
    # Account rows normally use CalendarId=0 even when the real calendar is nonzero.
    explicit_calendar = str(calendar_id) if calendar_id not in (None, 0, "0", "") else None
    specific = [
        rule
        for rule in venue_rules
        if explicit_calendar is not None and str(rule.extra.get("calendar_id")) == explicit_calendar
    ]
    covered = [
        rule
        for rule in venue_rules
        if machine_id in rule.machine_ids
        or (machine_id is None and machine_name and _label_covers(rule.label, machine_name))
    ]
    windows = {
        (_calendar_date(rule.extra.get("window_from")), _calendar_date(rule.extra.get("window_to")))
        for rule in (specific or covered or venue_rules)
    }
    return windows.pop() if len(windows) == 1 else (None, None)


def _upcoming_date(
    book: Mapping[str, Any], today: date, first: date | None = None, last: date | None = None
) -> date | None:
    """Resolve Day/Month within the local calendar window; use DayName as a hint."""
    weekdays = ("mandag", "tirsdag", "onsdag", "torsdag", "fredag", "lørdag", "søndag")
    label = " ".join(str(book.get("DayName") or "").casefold().split()).removesuffix(" den")
    month = _MONTHS.get(str(book.get("Month", "")).strip().casefold())
    day = _first_int(str(book.get("Day", "")))
    lower = max(today, first) if first else today
    upper = last if last else date(min(lower.year + 1, date.max.year), 12, 31)
    offset = {
        "i dag": 0,
        "i aften": 0,
        "i morgen": 1,
        "i morgen aften": 1,
        "i overmorgen": 2,
    }.get(label)
    relative = today + timedelta(days=offset) if offset is not None else None
    if month is None or day is None:
        if (
            relative is not None
            and lower <= relative <= upper
            and month in (None, relative.month)
            and day in (None, relative.day)
        ):
            return relative
        return None

    earliest = None
    for year in range(lower.year, upper.year + 1):
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        if lower <= candidate <= upper:
            earliest = earliest or candidate
            if candidate == relative or label == weekdays[candidate.weekday()]:
                return candidate
    # Stale, unrecognized or missing labels cannot veto a valid absolute date.
    return earliest


def _make_reservation(
    venue_id: str,
    machine_id: str | None,
    machine_name: str | None,
    start: datetime,
    end: datetime,
    now: datetime,
    *,
    can_cancel: bool = True,
    session: str | None = None,
) -> Reservation:
    """Use the same public ID for a newly booked turn and a later account read."""
    start, end = start.astimezone(UTC), end.astimezone(UTC)
    return Reservation(
        id=f"{venue_id}:{machine_id or machine_name or 'unknown'}:{start.isoformat()}",
        venue_id=venue_id,
        machine_id=machine_id,
        machine_name=machine_name,
        start=start,
        end=end,
        can_cancel=can_cancel,
        active=start <= now < end,
        extra={"session": session} if session is not None else {},
    )


def _int_or_none(value: float | None) -> int | None:
    """Return ``value`` as an int, or ``None`` when it is missing."""
    return None if value is None else int(value)


def _quote(value: str) -> str:
    """Quote a query parameter value the same way the web bundle does."""
    return quote(str(value), safe="")
