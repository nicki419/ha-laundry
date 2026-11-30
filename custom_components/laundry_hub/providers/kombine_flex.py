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
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, ClassVar
from urllib.parse import quote, urlencode, urlparse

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
    Snapshot,
    Venue,
    as_utc,
    coerce_iterable,
    parse_decimal,
    slugify,
)
from ..transport import HttpTransport, settings_from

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
    "booked": MachineState.RESERVED,
    "reserved": MachineState.RESERVED,
    "reserveret": MachineState.RESERVED,
    "error": MachineState.OUT_OF_ORDER,
    "fejl": MachineState.OUT_OF_ORDER,
    "outoforder": MachineState.OUT_OF_ORDER,
    "out_of_order": MachineState.OUT_OF_ORDER,
    "offline": MachineState.OFFLINE,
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
        booking=False,
        cancellation=False,
        reservations_included_in_snapshot=True,
        statement=True,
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
            "default": "da-DK",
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
        self._transport = HttpTransport(
            session,
            key=urlparse(self._base_url).netloc.lower() or self.provider_id,
            settings=settings_from(options),
        )
        self._username = str(config.get("username", "") or "").strip()
        self._password = str(config.get("password", "") or "")
        self._language = str(config.get("language") or "da-DK")
        self._app = str(config.get("app") or DEFAULT_APP)
        self._session_id = str(config.get("session") or "").strip()
        self._device_id = str(config.get("guid") or "00000000-0000-0000-0000-000000000000")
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
        }
        response = await self._transport.async_request("GET", url, headers=headers)
        text = response.text
        if response.status >= 400:
            raise LaundryConnectionError(f"{endpoint} failed with HTTP {response.status}")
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
        """Log in (or validate a supplied session) and load the account."""
        if self._session_id:
            await self._get("User/Bookings3")
            return
        if not self._username or not self._password:
            raise LaundryAuthError("Username and password are required")
        payload = await self._get(
            "User/Login3",
            session="",
            username=self._username,
            password=self._password,
            language=self._language,
            guid=self._device_id,
        )
        session = payload.get("Session") or payload.get("session")
        if not session:
            raise LaundryAuthError("Login succeeded but no session id was returned")
        self._session_id = str(session)
        _LOGGER.debug("Logged in to %s as %s", self._base_url, self._username)

    async def async_fetch_snapshot(self) -> Snapshot:
        """Read the live board, bookings and balance."""
        if not self._session_id:
            raise LaundryAuthError("Not logged in")
        now = datetime.now(UTC)
        live = await self._get("Location/Live4")
        bookings = await self._get("User/Bookings3")

        venues = self._parse_venues(live)
        machines: list[Machine] = []
        for venue in venues:
            machines.extend(self._parse_machines(live, venue))
        account = self._parse_account(bookings, live)
        reservations: list[Reservation] = []
        for venue in venues:
            reservations.extend(self._parse_reservations(bookings, venue))

        if not venues:
            venues = [
                Venue(
                    id=self._slug(self._server_name or self._username or "laundry"),
                    name=self._server_name or self._username or "Laundry",
                    provider_id=self.provider_id,
                )
            ]

        return Snapshot(
            provider_id=self.provider_id,
            fetched_at=now,
            account=account,
            venues=tuple(venues),
            machines=tuple(machines),
            reservations=tuple(reservations),
            server_time=as_utc(
                datetime.fromtimestamp(payload_time, UTC)
                if (payload_time := _extract_number(live.get("ReturnTime")))
                else None
            ),
        )

    # -- payload decoding -------------------------------------------------
    @staticmethod
    def _slug(value: str) -> str:
        """Return a Home-Assistant-safe id fragment."""
        return slugify(value)

    def _parse_venues(self, payload: Mapping[str, Any]) -> list[Venue]:
        """Return the venues described by a live-board payload."""
        candidates: Any = (
            payload.get("Location")
            or payload.get("location")
            or payload.get("Locations")
            or payload.get("locations")
        )
        if candidates is None:
            name = payload.get("LocationName") or payload.get("locationname")
            if not name:
                return []
            candidates = [{"Name": name, "Id": payload.get("LocationId")}]
        venues: list[Venue] = []
        seen: dict[str, int] = {}
        for item in coerce_iterable(candidates):
            if not isinstance(item, Mapping):
                continue
            name = str(_first_key(item, _NAME_KEYS) or "Laundry")
            venue_id = self._slug(name)
            seen[venue_id] = seen.get(venue_id, 0) + 1
            if seen[venue_id] > 1:
                venue_id = f"{venue_id}_{seen[venue_id]}"
            raw_id = _first_key(item, _ID_KEYS)
            venues.append(
                Venue(
                    id=venue_id,
                    name=name,
                    provider_id=self.provider_id,
                    address=str(item.get("Address") or item.get("address") or "") or None,
                    bookable=False,
                    extra={"remote_id": raw_id},
                )
            )
        return venues

    def _parse_machines(self, payload: Mapping[str, Any], venue: Venue) -> list[Machine]:
        """Walk the live payload for machine-like objects and normalise them."""
        found: list[Machine] = []
        seen: dict[str, int] = {}
        for node in self._walk_dicts(payload):
            name = _first_key(node, _NAME_KEYS)
            status = _first_key(node, _STATUS_KEYS)
            if not name or status is None:
                continue
            # Skip containers that merely repeat a location name.
            if str(name).strip().lower() == venue.name.strip().lower():
                continue
            machine_id = self._slug(str(name))
            seen[machine_id] = seen.get(machine_id, 0) + 1
            if seen[machine_id] > 1:
                machine_id = f"{machine_id}_{seen[machine_id]}"
            ready = self._parse_time(_first_key(node, _TIME_KEYS))
            started = self._parse_time(_first_key(node, _START_KEYS))
            remaining = self._parse_remaining(_first_key(node, _REMAINING_KEYS))
            state = self._map_state(str(status), ready, started)
            found.append(
                Machine(
                    id=machine_id,
                    name=str(name),
                    venue_id=venue.id,
                    kind=self._map_kind(str(name)),
                    state=state,
                    started_at=started,
                    available_at=ready,
                    remaining=remaining,
                    program=_first_key(node, ("Program", "ProgramName", "Cycle")),
                    temperature=_int_or_none(
                        _extract_number(_first_key(node, ("Temperature", "Temp", "Degrees")))
                    ),
                    bookable=False,
                    raw_status=str(status),
                    extra={"remote_id": _first_key(node, _ID_KEYS)},
                )
            )
        return found

    @staticmethod
    def _walk_dicts(node: Any, depth: int = 0) -> list[dict[str, Any]]:
        """Return every dict inside ``node`` (bounded depth, cycle-safe)."""
        out: list[dict[str, Any]] = []
        if depth > 8:
            return out
        if isinstance(node, Mapping):
            out.append(dict(node))
            for value in node.values():
                out.extend(KombineFlexProvider._walk_dicts(value, depth + 1))
        elif isinstance(node, (list, tuple)):
            for item in node:
                out.extend(KombineFlexProvider._walk_dicts(item, depth + 1))
        return out

    def _parse_account(self, payload: Mapping[str, Any], live: Mapping[str, Any]) -> Account:
        """Return the account summary (name + balance) from any payload."""
        user = payload.get("User") or payload.get("user") or {}
        sources = [user, payload, live] if isinstance(user, Mapping) else [payload, live]
        balance: Decimal | None = None
        currency: str | None = None
        name: str | None = None
        for source in sources:
            if not isinstance(source, Mapping):
                continue
            for node in self._walk_dicts(source):
                if balance is None:
                    value = _first_key(node, _BALANCE_KEYS)
                    if value is not None:
                        balance = parse_decimal(value, decimal_separator=",")
                        currency = node.get("Currency") or node.get("currency")
                if name is None:
                    value = _first_key(node, ("UserName", "FullName", "Name"))
                    if isinstance(value, str) and value:
                        name = value
        return Account(name=name or self._username or None, balance=balance, currency=currency)

    def _parse_reservations(self, payload: Mapping[str, Any], venue: Venue) -> list[Reservation]:
        """Return bookings found in the bookings payload."""
        candidates: Any = payload.get("Bookings") or payload.get("bookings") or []
        reservations: list[Reservation] = []
        for index, item in enumerate(coerce_iterable(candidates)):
            if not isinstance(item, Mapping):
                continue
            machine_name = _first_key(item, ("Machine", "MachineName", "Name", "UnitName"))
            start = self._parse_time(
                _first_key(item, ("Start", "StartTime", "From", "BookingStart"))
            )
            end = self._parse_time(_first_key(item, ("End", "EndTime", "To", "BookingEnd")))
            if start is None or end is None:
                date_text = _first_key(item, ("Date", "BookingDate", "Day"))
                start_text = _first_key(item, ("StartTime", "FromTime", "From"))
                end_text = _first_key(item, ("EndTime", "ToTime", "To"))
                start = self._combine(date_text, start_text) or start
                end = self._combine(date_text, end_text) or end
            if start is None:
                continue
            if end is None or end <= start:
                end = start + timedelta(hours=3)
            can_cancel = bool(_first_key(item, ("CanDelete", "CanCancel", "Deletable")) or False)
            reservations.append(
                Reservation(
                    id=str(_first_key(item, _ID_KEYS) or f"{venue.id}-{index}"),
                    venue_id=venue.id,
                    machine_id=self._slug(str(machine_name)) if machine_name else None,
                    machine_name=str(machine_name) if machine_name else None,
                    start=start,
                    end=end,
                    can_cancel=can_cancel,
                    active=start <= datetime.now(UTC) <= end,
                )
            )
        return reservations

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
    def _parse_remaining(value: Any) -> timedelta | None:
        """Return a remaining-time delta from minutes/seconds/``mm:ss`` text."""
        if value is None:
            return None
        if isinstance(value, str) and ":" in value:
            parts = value.split(":")
            try:
                minutes, seconds = int(parts[0]), int(parts[-1])
                return timedelta(minutes=minutes, seconds=seconds)
            except ValueError:
                return None
        number = _extract_number(value)
        if number is None:
            return None
        return timedelta(seconds=number) if number > 600 else timedelta(minutes=number)

    @staticmethod
    def _map_state(raw: str, ready: datetime | None, started: datetime | None) -> MachineState:
        """Normalise a vendor state word, falling back to timestamps."""
        key = re.sub(r"[\s_-]+", "", raw.strip().lower())
        for word, state in _STATE_WORDS.items():
            if re.sub(r"[\s_-]+", "", word) == key:
                return state
        now = datetime.now(UTC)
        if ready and ready > now:
            return MachineState.RUNNING
        if ready and ready <= now:
            return MachineState.FINISHED
        if started:
            return MachineState.RUNNING
        return MachineState.UNKNOWN

    @staticmethod
    def _map_kind(name: str) -> MachineKind:
        """Guess the appliance kind from its name."""
        lowered = name.lower()
        for words, kind in _KIND_WORDS:
            if any(word in lowered for word in words):
                return kind
        return MachineKind.UNKNOWN


def _int_or_none(value: float | None) -> int | None:
    """Return ``value`` as an int, or ``None`` when it is missing."""
    return None if value is None else int(value)


def _quote(value: str) -> str:
    """Quote a query parameter value the same way the web bundle does."""
    return quote(str(value), safe="")
