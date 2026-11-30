"""Kombine Flex provider (Nortec e-vaskeri, ``dk.nortec.elaundry``).

The vendor app is a .NET MAUI shell around the mobile web app at
``https://e-vaskeri.dk``; the native code only orchestrates push notifications
and a scanner, and hands the web session back to the shell. The transport itself
is a signed-URL REST-ish API documented in the web bundle that ships with the
app. Every call looks like::

    GET https://back-nortec.datpro2.dk/User/Login3/?App=TUK&session=…&username=…
        &password=…&language=da-DK&guid=…&tick=1750000000000&native=0&.json

and answers with the shared envelope
``{"ReturnTime":…, "ServerId":…, "Session":…, "Return":100, …payload}`` where
``Return`` is a numeric enum: ``100`` ok, ``101`` ok-more, ``103`` ok-no-data,
``207`` session expired, ``208`` session error, ``202`` user not found,
``244`` wrong password, ``247`` not a username.

Endpoints used here (all confirmed from the shipped bundle):

* ``User/Login3``     -- session handshake (username/password, ``guid`` device id)
* ``Location/Live4``  -- live machine board for the user's location
* ``User/Bookings3``  -- the user's bookings and account summary
* ``User/BookingMore3`` -- older bookings beyond the first page
* ``User/Statement5`` -- account statement / balance history

Response payload field names are *not* in the native binaries (the web app binds
them client-side), so payload decoding here is deliberately schema-adaptive:
the parser accepts the documented Kombine PascalCase keys and normalises whatever
it finds into the integration's own model. See
``docs/reverse-engineering/kombine-flex.md`` for what is confirmed and what needs
a live account to pin down.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar
from urllib.parse import quote, urlencode, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..provider.base import (
    Account,
    LaundryAuthError,
    LaundryBookingError,
    LaundryCapabilityError,
    LaundryConnectionError,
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

_LOGGER = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://back-nortec.datpro2.dk"
DEFAULT_APP = "TUK"

RETURN_OK = 100
RETURN_OK_MORE = 101
RETURN_OK_NO_DATA = 103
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
        # Booking is a calendar flow (Location/Calendar4|5 -> reservation) that has
        # not been exercised yet; the category list is read but nothing is booked.
        booking=False,
        cancellation=False,
        reservations_included_in_snapshot=False,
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
        self, endpoint: str, *, session: str | None = None, **params: Any
    ) -> dict[str, Any]:
        """GET one API endpoint and return its JSON envelope."""
        if self.session is None:
            raise LaundryConnectionError("No HTTP session available")
        url = self.build_url(endpoint, session=session, **params)
        headers = {
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "User-Agent": "LaundryHub/0.1 (+Home Assistant)",
        }
        try:
            response = await self.session.get(url, headers=headers)
        except Exception as err:
            raise LaundryConnectionError(f"Cannot reach {urlparse(url).netloc}: {err}") from err
        status = getattr(response, "status", 200)
        text = await response.text()
        if status >= 400:
            raise LaundryConnectionError(f"{endpoint} failed with HTTP {status}")
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as err:
            raise LaundryConnectionError(f"{endpoint} returned invalid JSON: {err}") from err
        if not isinstance(payload, dict):
            raise LaundryConnectionError(f"{endpoint} returned an unexpected payload")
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
        _LOGGER.debug("Logged in to %s (%s) as %s", self._base_url, self._domain, self._username)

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

        account = self._parse_account_summary(home)
        venues, machines = self._parse_live_board(live)
        rules = self._parse_booking_rules(bookings, venues, machines)
        machines = _with_history(
            machines,
            self._parse_messages(messages),
            self._parse_calendar_slots(calendar),
        )
        machines = _mark_from_slots(machines)
        machines = _mark_my_runs(machines, ())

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
            reservations=(),
            reservation_rules=tuple(rules),
            server_time=None,
        )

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
                for name in _machine_names(match.group(1), match.group(2)):
                    events.setdefault(name, []).append(
                        {"at": when.isoformat(), "kind": "finished", "label": f"{name} finished"}
                    )
        for entries in events.values():
            entries.sort(key=lambda item: item["at"], reverse=True)
        return events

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
                label = str(entry.get("Top") or entry.get("Text") or "Reservation")
                foot = str(entry.get("Foot") or "")
                remaining = _first_int(foot) if "reservation" in foot.lower() else None
                covered = tuple(
                    machine.id
                    for machine in machines
                    if machine.venue_id == venue.id and _label_covers(label, machine.name)
                )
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
                            "window_from": entry.get("From"),
                            "window_to": entry.get("To"),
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
            extra["history"] = events[machine.name][:8]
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

    # -- operations -------------------------------------------------------
    async def async_book(
        self,
        machine_id: str,
        *,
        venue_id: str | None = None,
        start: datetime | None = None,
        duration: timedelta | None = None,
    ) -> Reservation:
        """Booking is not mapped yet for this vendor -- see the dossier."""
        raise LaundryCapabilityError(
            "Booking via the e-vaskeri API is not implemented yet: the web bundle "
            "names the booking endpoints but the request flow needs a live account "
            "to confirm. Use the vendor app or the web app for now."
        )

    async def async_cancel(self, reservation_id: str, *, venue_id: str | None = None) -> None:
        """Cancellation is not mapped yet for this vendor."""
        raise LaundryCapabilityError("Cancelling e-vaskeri bookings is not implemented yet")

    # -- parsing helpers --------------------------------------------------


def _int_or_none(value: float | None) -> int | None:
    """Return ``value`` as an int, or ``None`` when it is missing."""
    return None if value is None else int(value)


def _quote(value: str) -> str:
    """Quote a query parameter value the same way the web bundle does."""
    return quote(str(value), safe="")
