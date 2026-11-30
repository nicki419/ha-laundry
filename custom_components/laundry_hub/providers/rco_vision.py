"""RCO VisionMobile provider (Electrolux Vision Mobile, ``com.electrolux.visionmobile``).

The vendor app talks SOAP 1.1 to a per-laundry ASP.NET (.asmx) endpoint whose
address the user configures once. Everything here mirrors the decompiled client:

* endpoint check  -- the address must end with ``/api/mobile/VisionMobile.asmx``
* envelope        -- ``<soap:Envelope>`` + ``<soap:Body>`` + operation element
                     in namespace ``http://www.rco.se/Api/Mobile``
* auth            -- ``Login(systemname, username, Password)`` returns a
                     ``loginguid`` that every later call carries
* errors          -- the ``*Result`` value is an ``int``: ``0`` ok, ``-1`` generic,
                     ``-2`` not logged in, ``-3`` no bookings left, ``-4`` slot
                     already booked, ``-5`` bookable at the terminal only,
                     ``-7`` unit offline

See ``docs/reverse-engineering/rco-visionmobile.md`` for the evidence trail.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, ClassVar
from urllib.parse import urljoin, urlparse
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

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
    parse_decimal,
    slugify,
)
from ..transport import HttpTransport, settings_from

_LOGGER = logging.getLogger(__name__)

SOAP_NAMESPACE = "http://www.rco.se/Api/Mobile"
ENDPOINT_SUFFIX = "/api/mobile/VisionMobile.asmx"
TIME_FORMAT = "%Y-%m-%dT%H:%M:%S"

RETURN_OK = 0
ERRORS = {
    -1: "Undefined server error",
    -2: "Not logged in",
    -3: "No bookings left",
    -4: "Slot already booked",
    -5: "Bookable at the terminal only",
    -7: "Unit offline",
}

# Vendor machine status words seen in VisionMobile installations (SE/DA/EN) are
# free text; map the common ones and fall back to the timestamp heuristic.
_STATUS_WORDS: dict[str, MachineState] = {
    "ledig": MachineState.AVAILABLE,
    "free": MachineState.AVAILABLE,
    "available": MachineState.AVAILABLE,
    "klar": MachineState.AVAILABLE,
    "upptagen": MachineState.RUNNING,
    "busy": MachineState.RUNNING,
    "running": MachineState.RUNNING,
    "tvättar": MachineState.RUNNING,
    "tvattar": MachineState.RUNNING,
    "vasker": MachineState.RUNNING,
    "klar / avslutad": MachineState.FINISHED,
    "avslutad": MachineState.FINISHED,
    "finished": MachineState.FINISHED,
    "done": MachineState.FINISHED,
    "fel": MachineState.OUT_OF_ORDER,
    "error": MachineState.OUT_OF_ORDER,
    "ur drift": MachineState.OFFLINE,
    "offline": MachineState.OFFLINE,
}

_KIND_WORDS: tuple[tuple[tuple[str, ...], MachineKind], ...] = (
    (("torktumlare", "dryer", "tørretumbler", "tumbler", "tork"), MachineKind.DRYER),
    (("torkskåp", "tørreskab", "drying cabinet", "cabinet", "skab"), MachineKind.DRYING_CABINET),
    (("mangel", "ironer", "rulle"), MachineKind.IRONER),
    (("tvätt", "vask", "washer", "wash", "maskin"), MachineKind.WASHER),
)


def _local(tag: str) -> str:
    """Return an XML tag's local name without its namespace."""
    return tag.rsplit("}", 1)[-1]


def _child_text(element: ET.Element, name: str) -> str | None:
    """Return the text of the first direct or nested child called ``name``."""
    for child in element.iter():
        if _local(child.tag) == name:
            text = (child.text or "").strip()
            return text
    return None


def _descendants(element: ET.Element, name: str) -> list[ET.Element]:
    """Return every descendant (and the element itself) with local name ``name``."""
    return [child for child in element.iter() if _local(child.tag) == name]


class RcoVisionProvider(LaundryProvider):
    """Electrolux Vision Mobile / RCO VisionMobile SOAP client.

    One VisionMobile installation (a laundry company's server) can expose several
    *units* -- physical laundry rooms -- each with machine groups and a shared
    booking calendar.
    """

    provider_id: ClassVar[str] = "rco_vision"
    display_name: ClassVar[str] = "RCO VisionMobile (Electrolux Vision)"
    version: ClassVar[str] = "0.1.0"
    capabilities: ClassVar[ProviderCapabilities] = ProviderCapabilities(
        live_status=True,
        balance=True,
        booking=True,
        cancellation=True,
        reservations_included_in_snapshot=True,
    )
    config_fields: ClassVar[Sequence[Mapping[str, Any]]] = (
        {
            "key": "base_url",
            "type": "url",
            "required": True,
            "label": "Server address",
            "default": "",
            "help": (
                "The laundry's VisionMobile address, e.g. "
                "https://laundry.example.com. /api/mobile/VisionMobile.asmx is added "
                "when missing."
            ),
        },
        {
            "key": "system_name",
            "type": "text",
            "required": False,
            "label": "System name",
            "default": "",
            "help": "Leave empty to ask the server (GetSystemName).",
        },
        {"key": "username", "type": "text", "required": True, "label": "Username", "default": ""},
        {"key": "password", "type": "password", "required": True, "label": "Password"},
        {
            "key": "timezone",
            "type": "text",
            "required": False,
            "label": "Venue timezone",
            "default": "Europe/Copenhagen",
            "help": "The server reports local wall-clock times without a timezone.",
        },
    )

    def __init__(
        self,
        config: Mapping[str, Any],
        *,
        session: Any = None,
        options: Mapping[str, Any] | None = None,
    ) -> None:
        """Normalise the endpoint address and remember credentials."""
        super().__init__(config, session=session, options=options)
        self._endpoint = self._build_endpoint(str(config.get("base_url", "")).strip())
        self._transport = HttpTransport(
            session,
            key=urlparse(self._endpoint).netloc.lower() or self.provider_id,
            settings=settings_from(options),
        )
        self._system_name = str(config.get("system_name", "") or "").strip()
        self._username = str(config.get("username", "") or "").strip()
        self._password = str(config.get("password", "") or "")
        tz_name = str(
            config.get("timezone") or (options or {}).get("timezone") or "Europe/Copenhagen"
        )
        try:
            self._tz = ZoneInfo(tz_name)
        except Exception:
            _LOGGER.warning("Unknown timezone %s, falling back to UTC", tz_name)
            self._tz = UTC
        self._guid: str | None = None
        self._server_time: datetime | None = None

    # -- public helpers ---------------------------------------------------
    @property
    def endpoint(self) -> str:
        """Return the SOAP endpoint actually used."""
        return self._endpoint

    @property
    def loginguid(self) -> str | None:
        """Return the current session guid (``None`` before login)."""
        return self._guid

    @staticmethod
    def _build_endpoint(base_url: str) -> str:
        """Return a full ``…/VisionMobile.asmx`` endpoint from user input."""
        if not base_url:
            raise LaundryAuthError("Server address is required")
        if not base_url.lower().startswith(("http://", "https://")):
            base_url = f"https://{base_url}"
        parsed = urlparse(base_url)
        path = parsed.path.rstrip("/")
        if path.lower().endswith(ENDPOINT_SUFFIX.lower()) or (
            path and path.lower().endswith("visionmobile.asmx")
        ):
            full = base_url
        else:
            full = urljoin(base_url.rstrip("/") + "/", ENDPOINT_SUFFIX.lstrip("/"))
        if not full.lower().endswith(ENDPOINT_SUFFIX.lower()):
            # Tolerate proxies that drop the path; the vendor app enforces the same.
            full = full.rstrip("/") + ENDPOINT_SUFFIX
        return full

    # -- SOAP plumbing ----------------------------------------------------
    def _envelope(self, operation: str, args: Mapping[str, Any] | None = None) -> str:
        """Build a SOAP 1.1 envelope exactly like the vendor client."""
        parts = [
            '<?xml version="1.0" encoding="utf-8"?>',
            '<soap:Envelope xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"',
            ' xmlns:xsd="http://www.w3.org/2001/XMLSchema"',
            ' xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">',
            "<soap:Body>",
            f'<{operation} xmlns="{SOAP_NAMESPACE}" >',
        ]
        for key, value in (args or {}).items():
            if isinstance(value, bool):
                kind, text = "xsd:bool", "true" if value else "false"
            elif isinstance(value, int):
                kind, text = "xsd:int", str(value)
            else:
                kind, text = "xsd:string", str(value)
            parts.append(f'<{key} xsi:type="{kind}">{_xml_escape(text)}</{key}>')
        parts.append(f"</{operation}>")
        parts.append("</soap:Body></soap:Envelope>")
        return "".join(parts)

    async def _call(self, operation: str, args: Mapping[str, Any] | None = None) -> ET.Element:
        """POST one SOAP operation and return the parsed document root."""
        if self.session is None:
            raise LaundryConnectionError("No HTTP session available")
        payload = self._envelope(operation, args)
        headers = {
            "Content-Type": "text/xml; charset=utf-8",
            "Cache-Control": "no-cache",
            "SOAPAction": f'"{SOAP_NAMESPACE}/{operation}"',
        }
        response = await self._transport.async_request(
            "POST", self._endpoint, data=payload, headers=headers
        )
        if response.status >= 400:
            raise LaundryConnectionError(f"{operation} failed with HTTP {response.status}")
        text = response.text
        if not text.strip():
            raise LaundryConnectionError(f"{operation} returned an empty response")
        try:
            root = ET.fromstring(text)
        except ET.ParseError as err:
            raise LaundryConnectionError(f"{operation} returned malformed XML: {err}") from err
        return root

    async def _call_result(
        self, operation: str, args: Mapping[str, Any] | None = None
    ) -> ET.Element:
        """POST an operation and return the ``*Result`` element.

        Many operations answer with a bare integer code inside ``*Result``; when
        the code is an error this raises the matching exception. Callers that
        expect a structured payload use :meth:`_call_payload` instead.
        """
        root = await self._call(operation, args)
        result = self._find_result(root, operation)
        if result is None:
            raise LaundryConnectionError(f"{operation} returned no {operation}Result element")
        code = self._error_code(result)
        if code is not None and code < RETURN_OK:
            self._raise_for_code(code, operation)
        return result

    async def _call_payload(
        self, operation: str, args: Mapping[str, Any] | None = None
    ) -> ET.Element:
        """POST an operation that returns data, still honouring integer errors."""
        return await self._call_result(operation, args)

    @staticmethod
    def _find_result(root: ET.Element, operation: str) -> ET.Element | None:
        """Return the ``<operation>Result`` element, namespace-agnostic."""
        wanted = f"{operation}Result"
        for element in root.iter():
            if _local(element.tag) == wanted:
                return element
        # .asmx wraps the payload one level deeper in some deployments.
        for element in root.iter():
            if _local(element.tag).endswith("Result") and len(list(element)):
                return element
        return None

    @staticmethod
    def _error_code(result: ET.Element) -> int | None:
        """Return the integer error code of a result element, if it is one."""
        text = (result.text or "").strip()
        inner = [c for c in result if (c.text or "").strip()]
        if not text and len(inner) == 1 and not len(list(inner[0])):
            text = (inner[0].text or "").strip()
        if re.fullmatch(r"-?\d+", text):
            return int(text)
        return None

    @staticmethod
    def _raise_for_code(code: int, operation: str) -> None:
        """Translate a vendor error code into an exception."""
        message = ERRORS.get(code, f"Server returned error {code}")
        if code == -2:
            raise LaundryAuthError(f"{operation}: {message}")
        if code in (-3, -4, -5):
            raise LaundryBookingError(f"{operation}: {message}", code=code)
        raise LaundryConnectionError(f"{operation}: {message} ({code})")

    # -- lifecycle --------------------------------------------------------
    async def async_connect(self) -> None:
        """Resolve the system name (if needed) and log in."""
        if not self._username or not self._password:
            raise LaundryAuthError("Username and password are required")
        if not self._system_name:
            result = await self._call_result("GetSystemName")
            self._system_name = (result.text or "").strip()
            if not self._system_name:
                raise LaundryConnectionError(
                    "The server did not return a system name; set it manually"
                )
        result = await self._call_result(
            "Login",
            {
                "systemname": self._system_name,
                "username": self._username,
                "Password": self._password,
            },
        )
        guid = (result.text or "").strip()
        if not guid or re.fullmatch(r"-?\d+", guid):
            raise LaundryAuthError("Login failed: check username and password")
        self._guid = guid
        _LOGGER.debug("Logged in to %s as %s", self._endpoint, self._username)

    def _require_login(self) -> str:
        """Return the loginguid or raise."""
        if not self._guid:
            raise LaundryAuthError("Not logged in")
        return self._guid

    async def async_fetch_snapshot(self) -> Snapshot:
        """Read system time, units, machines, bookings and balance."""
        guid = self._require_login()
        now = datetime.now(UTC)

        self._server_time = await self._fetch_server_time(guid)
        venues = await self._fetch_venues(guid)
        account = Account(
            name=self._username,
            balance=parse_decimal(await self._fetch_balance(guid)),
            currency=self.options.get("currency") or None,
        )

        machines: list[Machine] = []
        reservations: list[Reservation] = []
        for venue in venues:
            index = venue.extra.get("index")
            if index is None:
                continue
            try:
                await self._call_result(
                    "ConnectToUnit", {"loginguid": guid, "unitindex": int(index)}
                )
            except LaundryConnectionError as err:
                _LOGGER.warning("Unit %s unavailable: %s", venue.name, err)
                continue
            except LaundryAuthError:
                raise
            machines.extend(await self._fetch_machines(guid, venue))
            if self.capabilities.reservations_included_in_snapshot:
                reservations.extend(await self._fetch_reservations(guid, venue))

        return Snapshot(
            provider_id=self.provider_id,
            fetched_at=now,
            account=account,
            venues=tuple(venues),
            machines=tuple(machines),
            reservations=tuple(reservations),
            server_time=self._server_time,
        )

    async def _fetch_server_time(self, guid: str) -> datetime | None:
        """Return the server's wall clock converted to UTC."""
        try:
            result = await self._call_result("GetSystemDate", {"loginguid": guid})
        except LaundryConnectionError:
            return None
        return self._parse_time((result.text or "").strip())

    async def _fetch_balance(self, guid: str) -> Decimal | None:
        """Return the account balance, ``None`` when the server has none."""
        try:
            result = await self._call_result("GetUserBalance", {"loginguid": guid})
        except LaundryConnectionError:
            return None
        value = (result.text or "").strip()
        if not value:
            return None
        return parse_decimal(value)

    async def _fetch_venues(self, guid: str) -> list[Venue]:
        """Return the laundry rooms (units) the account can see."""
        result = await self._call_payload("GetUserData", {"loginguid": guid})
        venues: list[Venue] = []
        seen: dict[str, int] = {}
        for unit in _descendants(result, "MobileUnit"):
            name = _child_text(unit, "Name") or "Laundry"
            raw_index = _child_text(unit, "Index")
            index = int(raw_index) if raw_index and re.fullmatch(r"-?\d+", raw_index) else None
            venue_id = slugify(name)
            seen[venue_id] = seen.get(venue_id, 0) + 1
            if seen[venue_id] > 1:
                venue_id = f"{venue_id}_{seen[venue_id]}"
            venues.append(
                Venue(
                    id=venue_id,
                    name=name,
                    provider_id=self.provider_id,
                    bookable=self.capabilities.booking,
                    extra={
                        "index": index,
                        "web_access": _child_text(unit, "WebbAccess"),
                        "show_booked": _child_text(unit, "ShowBooked"),
                    },
                )
            )
        if not venues:
            # Old installations answer with a single flat unit.
            venues.append(
                Venue(
                    id="default",
                    name=self._system_name or "Laundry",
                    provider_id=self.provider_id,
                    bookable=self.capabilities.booking,
                    extra={"index": 0},
                )
            )
        return venues

    async def _fetch_machines(self, guid: str, venue: Venue) -> list[Machine]:
        """Return the machine groups of the currently connected unit."""
        result = await self._call_payload("GetMachineGroups", {"loginGuid": guid})
        machines: list[Machine] = []
        seen: dict[str, int] = {}
        for index, node in enumerate(_descendants(result, "BookableObjects")):
            group = next(iter(_descendants(node, "BookObject")), None)
            name = (
                _child_text(group, "Name") if group is not None else None
            ) or f"Machine {index + 1}"
            machine_id = slugify(name)
            seen[machine_id] = seen.get(machine_id, 0) + 1
            if seen[machine_id] > 1:
                machine_id = f"{machine_id}_{seen[machine_id]}"
            booked_by_me = (_child_text(group, "BookedByMe") or "").lower() == "true"
            machine_node = next(iter(_descendants(node, "Machine")), None)
            if machine_node is None:
                raw_status, start, ready = None, None, None
            else:
                raw_status = _child_text(machine_node, "Status")
                start = self._parse_time(_child_text(machine_node, "StartTime"))
                ready = self._parse_time(_child_text(machine_node, "ReadyTime"))
            state = self._map_state(raw_status, start, ready)
            machines.append(
                Machine(
                    id=machine_id,
                    name=name,
                    venue_id=venue.id,
                    kind=self._map_kind(name),
                    state=state,
                    started_at=start,
                    available_at=ready,
                    remaining=(ready - datetime.now(UTC))
                    if ready and ready > datetime.now(UTC)
                    else None,
                    booked_by_me=booked_by_me,
                    bookable=self.capabilities.booking,
                    raw_status=raw_status,
                    extra={"group_index": index},
                )
            )
        return machines

    async def _fetch_reservations(self, guid: str, venue: Venue) -> list[Reservation]:
        """Return the bookings of this user for the connected unit."""
        reservations: list[Reservation] = []
        try:
            count_result = await self._call_result("GetBookUserBookingCount", {"loginguid": guid})
        except (LaundryConnectionError, LaundryCapabilityError):
            return reservations
        count_text = (count_result.text or "").strip()
        if not re.fullmatch(r"\d+", count_text):
            return reservations
        for book_index in range(int(count_text)):
            result = await self._call_result(
                "GetBookUserBookings", {"loginguid": guid, "bookindex": book_index}
            )
            values = [(value.text or "").strip() for value in _descendants(result, "string")]
            if len(values) < 4:
                values = [text.strip() for text in (result.itertext()) if text.strip()]
            if len(values) < 4:
                continue
            date_part, name, start_text, end_text = values[0], values[1], values[2], values[3]
            can_cancel = len(values) < 5 or values[4].lower() in ("true", "1")
            start = self._combine(date_part, start_text)
            end = self._combine(date_part, end_text)
            if start is None or end is None:
                continue
            reservations.append(
                Reservation(
                    id=str(book_index),
                    venue_id=venue.id,
                    machine_name=name or None,
                    start=start,
                    end=end if end > start else start + timedelta(hours=3),
                    can_cancel=can_cancel and self.capabilities.cancellation,
                    active=start <= datetime.now(UTC) <= end,
                    extra={"bookindex": book_index},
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
        """Book a machine.

        Two vendor flows exist. Without ``start`` the "next free slot for this
        machine group" flow is used (``SetBookMachineGroup``). With ``start`` the
        booking goes through the calendar instead: ``GetBookingCalendarDays``
        finds the pass whose start time matches, then ``SetBookPass`` books that
        pass index.
        """
        guid = self._require_login()
        if not self.capabilities.booking:
            raise LaundryCapabilityError("Bookings are not supported")
        snapshot = await self.async_fetch_snapshot()
        machine = snapshot.machine(machine_id)
        if machine is None:
            raise LaundryNotFoundError(f"Unknown machine {machine_id!r}")
        venue = snapshot.venue(venue_id or machine.venue_id)
        if start is not None:
            return await self._async_book_slot(guid, machine, venue, start, duration)

        group_index = machine.extra.get("group_index")
        if group_index is None:
            raise LaundryNotFoundError(f"Machine {machine_id!r} has no bookable group")
        result = await self._call_result(
            "SetBookMachineGroup", {"loginguid": guid, "machinegroupindex": int(group_index)}
        )
        values = [text.strip() for text in result.itertext() if text.strip()]
        venue_id = venue_id or machine.venue_id
        if len(values) >= 4:
            booked_start = self._combine(values[0], values[2]) or snapshot.fetched_at
            booked_end = self._combine(values[0], values[3]) or booked_start + timedelta(hours=3)
            name = values[1] or machine.name
        else:
            booked_start = snapshot.fetched_at
            booked_end = booked_start + (duration or timedelta(hours=3))
            name = machine.name
        return Reservation(
            id=f"{slugify(name)}-{booked_start:%Y%m%d%H%M}",
            venue_id=venue_id,
            machine_id=machine.id,
            machine_name=name,
            start=booked_start,
            end=booked_end if booked_end > booked_start else booked_start + timedelta(hours=3),
            can_cancel=self.capabilities.cancellation,
        )

    async def _async_book_slot(
        self,
        guid: str,
        machine: Machine,
        venue: Venue | None,
        start: datetime,
        duration: timedelta | None,
    ) -> Reservation:
        """Book a specific start time through the vendor's calendar/pass flow."""
        if venue is None:
            raise LaundryNotFoundError(f"Unknown venue for machine {machine.id!r}")
        unit_index = venue.extra.get("index")
        if unit_index is not None:
            await self._call_result(
                "ConnectToUnit", {"loginguid": guid, "unitindex": int(unit_index)}
            )
        local_start = start.astimezone(self._tz)
        calendar = await self._call_result(
            "GetBookingCalendarDays",
            {
                "loginguid": guid,
                "startDate": local_start.strftime(TIME_FORMAT),
                "endDate": (local_start + timedelta(days=1)).strftime(TIME_FORMAT),
            },
        )
        candidates = [
            slot for slot in self._parse_slots(calendar) if slot["free"] and slot["bookable"]
        ]
        if duration is not None:
            matching_length = [
                slot for slot in candidates if slot["end"] - slot["start"] == duration
            ]
            candidates = matching_length or candidates
        wanted = start.astimezone(UTC)
        slot = next((item for item in candidates if item["start"] == wanted), None)
        if slot is None and candidates:
            tolerance = timedelta(minutes=15)
            nearest = min(candidates, key=lambda item: abs(item["start"] - wanted))
            slot = nearest if abs(nearest["start"] - wanted) <= tolerance else None
        if slot is None:
            raise LaundryBookingError(
                f"No bookable slot on {machine.name} at {local_start:%Y-%m-%d %H:%M}",
                code=-3,
            )
        await self._call_result(
            "SetBookPass",
            {
                "loginguid": guid,
                "SystemDate": slot["start"].astimezone(self._tz).strftime(TIME_FORMAT),
                "passindex": int(slot["pass_index"]),
            },
        )
        return Reservation(
            id=f"pass-{slot['pass_index']}-{slot['start']:%Y%m%d%H%M}",
            venue_id=venue.id,
            machine_id=machine.id,
            machine_name=machine.name,
            start=slot["start"],
            end=slot["end"],
            can_cancel=self.capabilities.cancellation,
            extra={"pass_index": slot["pass_index"]},
        )

    def _parse_slots(self, result: ET.Element) -> list[dict[str, Any]]:
        """Return the calendar's passes as normalised slot dicts.

        Shape (from ``XmlCalendarParser``): ``BookDay`` carries ``BookDate`` and
        ``BookPasses``; each ``BookDayPass`` has ``PassIndex``, ``StartTime``,
        ``EndTime`` and ``PassAvailability/Availability`` with ``IsFree`` and
        ``IsBookable``.
        """
        slots: list[dict[str, Any]] = []
        for day in _descendants(result, "BookDay"):
            date_text = _child_text(day, "BookDate")
            for node in _descendants(day, "BookDayPass"):
                raw_index = _child_text(node, "PassIndex")
                start_text = _child_text(node, "StartTime")
                end_text = _child_text(node, "EndTime")
                if raw_index is None or not start_text or not end_text:
                    continue
                try:
                    pass_index = int(raw_index)
                except ValueError:
                    continue
                start_dt = self._combine(date_text, start_text) if date_text else None
                end_dt = self._combine(date_text, end_text) if date_text else None
                if start_dt is None or end_dt is None:
                    continue
                availability = next(iter(_descendants(node, "Availability")), None)
                is_free = (
                    _child_text(availability, "IsFree") if availability is not None else "true"
                )
                is_bookable = (
                    _child_text(availability, "IsBookable") if availability is not None else "true"
                )
                slots.append(
                    {
                        "pass_index": pass_index,
                        "start": start_dt,
                        "end": end_dt,
                        "free": str(is_free).lower() in ("true", "1"),
                        "bookable": str(is_bookable).lower() in ("true", "1"),
                    }
                )
        return slots

    async def async_cancel(self, reservation_id: str, *, venue_id: str | None = None) -> None:
        """Cancel a reservation by its vendor index."""
        guid = self._require_login()
        try:
            book_index = int(str(reservation_id).rsplit("/", 1)[-1])
        except ValueError as err:
            raise LaundryNotFoundError(f"Bad reservation id {reservation_id!r}") from err
        await self._call_result("DelBookUserBookings", {"loginguid": guid, "bookindex": book_index})

    # -- parsing helpers --------------------------------------------------
    def _parse_time(self, value: Any) -> datetime | None:
        """Parse a vendor wall-clock timestamp into an aware UTC datetime."""
        if value is None:
            return None
        text = str(value).strip()
        if not text or text == "-":
            return None
        for fmt in (TIME_FORMAT, "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M"):
            try:
                naive = datetime.strptime(text, fmt)
            except ValueError:
                continue
            return naive.replace(tzinfo=self._tz).astimezone(UTC)
        return None

    def _combine(self, date_part: str, time_part: str) -> datetime | None:
        """Combine a vendor date (``2026-11-30`` or ``30 Nov 2026``) with ``HH:MM``."""
        if not date_part or not time_part:
            return None
        date_text = date_part.strip()
        combined = None
        for fmt in ("%Y-%m-%d", "%Y%m%d", "%d %b %Y", "%d %B %Y", "%d-%m-%Y"):
            try:
                combined = datetime.strptime(f"{date_text} {time_part.strip()}", f"{fmt} %H:%M")
                break
            except ValueError:
                continue
        if combined is None:
            # Single digit day means "today" in the vendor's format.
            with_date = self._parse_time(f"{date_text}T{time_part.strip()}")
            return with_date
        return combined.replace(tzinfo=self._tz).astimezone(UTC)

    @staticmethod
    def _map_state(
        raw_status: str | None, started: datetime | None, ready: datetime | None
    ) -> MachineState:
        """Normalise a vendor status string, falling back to timestamps."""
        if raw_status:
            key = raw_status.strip().lower()
            if key in _STATUS_WORDS:
                return _STATUS_WORDS[key]
        now = datetime.now(UTC)
        if ready and ready > now:
            return MachineState.RUNNING
        if ready and ready <= now and started:
            return MachineState.FINISHED
        if started and not ready:
            return MachineState.RUNNING
        if raw_status is None and started is None and ready is None:
            return MachineState.UNKNOWN
        return MachineState.AVAILABLE if ready is None and started is None else MachineState.RUNNING

    @staticmethod
    def _map_kind(name: str) -> MachineKind:
        """Guess the appliance kind from its name."""
        lowered = name.lower()
        for words, kind in _KIND_WORDS:
            if any(word in lowered for word in words):
                return kind
        return MachineKind.UNKNOWN


def _xml_escape(value: str) -> str:
    """Escape XML text content."""
    return (
        value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")
    )
