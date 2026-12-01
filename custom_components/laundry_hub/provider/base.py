"""Domain model and the provider contract for Laundry Hub.

This module is deliberately free of Home Assistant imports so that provider
plugins and their tests can run in a plain Python environment. Everything here
is part of the *public* provider API: changes need a
``PROVIDER_API_VERSION`` bump.

Vocabulary
----------
venue       A physical laundry room / laundromat ("vaskeri") the provider knows
            about. One provider account can see several venues.
machine     A single washer, dryer, drying cabinet or ironer.
reservation A booked time slot on a machine.
snapshot    One immutable read of everything the coordinator needs for a poll.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any, ClassVar

PROVIDER_API_VERSION = 1
"""Bumped whenever a change here breaks existing provider plugins."""


class MachineKind(StrEnum):
    """What kind of appliance a machine is."""

    WASHER = "washer"
    DRYER = "dryer"
    DRYING_CABINET = "drying_cabinet"
    IRONER = "ironer"
    UNKNOWN = "unknown"


class MachineState(StrEnum):
    """Normalised machine state, independent of vendor wording."""

    AVAILABLE = "available"
    RESERVED = "reserved"
    RUNNING = "running"
    FINISHED = "finished"
    OUT_OF_ORDER = "out_of_order"
    OFFLINE = "offline"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class Venue:
    """A laundry room visible to the account."""

    id: str
    name: str
    provider_id: str
    address: str | None = None
    bookable: bool = False
    extra: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Machine:
    """A single appliance and its last known state."""

    id: str
    name: str
    venue_id: str
    kind: MachineKind = MachineKind.UNKNOWN
    state: MachineState = MachineState.UNKNOWN
    started_at: datetime | None = None
    available_at: datetime | None = None
    remaining: timedelta | None = None
    program: str | None = None
    temperature: int | None = None
    cycles_left: int | None = None
    bookable: bool = False
    booked_by_me: bool = False
    raw_status: str | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)

    @property
    def is_running(self) -> bool:
        """Return True while the machine is in a programme."""
        return self.state is MachineState.RUNNING

    @property
    def is_available(self) -> bool:
        """Return True when the machine can be used right now."""
        return self.state is MachineState.AVAILABLE


@dataclass(frozen=True, slots=True)
class Reservation:
    """A booked time slot."""

    id: str
    venue_id: str
    start: datetime
    end: datetime
    machine_id: str | None = None
    machine_name: str | None = None
    can_cancel: bool = True
    active: bool = False
    # Provider-private metadata can contain action credentials.
    extra: Mapping[str, Any] = field(default_factory=dict, repr=False)

    def is_past(self, now: datetime | None = None) -> bool:
        """Return True when the slot has already ended."""
        return self.end <= (now or datetime.now(UTC))


class ReservationScope(StrEnum):
    """How a provider meters reservation quotas.

    They genuinely differ: e-vaskeri gives a quota *per machine category*
    ("Vaskemaskine 2 - 6" and "Vaskemaskine 7" each allow two active bookings),
    while other laundries have one quota for the whole room or account. The
    contract carries the scope so the UI never guesses.
    """

    CATEGORY = "category"
    VENUE = "venue"
    ACCOUNT = "account"


@dataclass(frozen=True, slots=True)
class ReservationRule:
    """One reservation quota, as the provider reports it.

    ``remaining`` is what the vendor actually said ("Du har 2 reservationer
    tilbage"); ``limit`` is only set when the provider states a maximum. A
    pooled calendar can supply ``extra["booking_group_id"]`` instead of machine
    IDs; this public ID is used by the booking and slots services.
    """

    id: str
    venue_id: str
    label: str
    scope: ReservationScope = ReservationScope.CATEGORY
    remaining: int | None = None
    limit: int | None = None
    enabled: bool = True
    machine_ids: tuple[str, ...] = ()
    extra: Mapping[str, Any] = field(default_factory=dict)

    @property
    def exhausted(self) -> bool:
        """Return True when the quota leaves no room for another booking."""
        return self.remaining is not None and self.remaining <= 0


@dataclass(frozen=True, slots=True)
class Account:
    """The logged-in user as the provider sees them."""

    name: str | None = None
    balance: Decimal | None = None
    currency: str | None = None
    card_number: str | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)

    def balance_display(self) -> str | None:
        """Return a human readable balance string."""
        if self.balance is None:
            return None
        amount = f"{self.balance:.2f}"
        return f"{amount} {self.currency}".strip() if self.currency else amount


@dataclass(frozen=True, slots=True)
class HistoryItem:
    """An account's run, evidenced by a charge, finish notification, or both."""

    machine: str
    venue_id: str | None
    kind: MachineKind
    machine_id: str | None = None
    started: datetime | None = None
    finished: datetime | None = None
    duration_min: int | None = None
    price: Decimal | None = None
    currency: str | None = None
    programme: str | None = None

    @property
    def at(self) -> datetime:
        """Group a charge by its local statement date, or a notice by its date."""
        if (at := self.started or self.finished) is None:
            raise ValueError("History item has no timestamp")
        return at


@dataclass(frozen=True, slots=True)
class HistoryPeriod:
    """Total of classified run charges for a statement period (not a balance)."""

    venue_id: str | None
    label: str
    total: Decimal
    currency: str


@dataclass(frozen=True, slots=True)
class AvailabilitySlot:
    """A local calendar window; false means not bookable, not necessarily occupied."""

    start: datetime
    end: datetime
    free: bool


@dataclass(frozen=True, slots=True)
class AvailabilityGroup:
    """One group-level booking grid, independent of individual machine status."""

    venue_id: str
    name: str
    slots: tuple[AvailabilitySlot, ...]


@dataclass(frozen=True, slots=True)
class Snapshot:
    """One immutable read of the provider account."""

    provider_id: str
    fetched_at: datetime
    account: Account = field(default_factory=Account)
    venues: tuple[Venue, ...] = ()
    machines: tuple[Machine, ...] = ()
    reservations: tuple[Reservation, ...] = ()
    reservation_rules: tuple[ReservationRule, ...] = ()
    server_time: datetime | None = None
    history: tuple[HistoryItem, ...] = ()
    history_periods: tuple[HistoryPeriod, ...] = ()
    availability: tuple[AvailabilityGroup, ...] = ()
    history_truncated: bool = False

    @property
    def history_prices(self) -> bool:
        """Whether this account snapshot actually contains per-run prices."""
        return any(run.price is not None for run in self.history)

    def availability_for(self, venue_id: str) -> tuple[AvailabilityGroup, ...]:
        """Return the booking grids belonging to one venue."""
        return tuple(group for group in self.availability if group.venue_id == venue_id)

    def machines_for(self, venue_id: str) -> tuple[Machine, ...]:
        """Return the machines belonging to one venue."""
        return tuple(m for m in self.machines if m.venue_id == venue_id)

    def reservations_for(self, venue_id: str) -> tuple[Reservation, ...]:
        """Return the reservations belonging to one venue, soonest first."""
        found = [r for r in self.reservations if r.venue_id == venue_id]
        return tuple(sorted(found, key=lambda r: r.start))

    def reservation_rules_for(self, venue_id: str) -> tuple[ReservationRule, ...]:
        """Return the reservation quotas that apply to one venue."""
        return tuple(rule for rule in self.reservation_rules if rule.venue_id == venue_id)

    def machine(self, machine_id: str) -> Machine | None:
        """Return one machine by id, if it is still known."""
        return next((m for m in self.machines if m.id == machine_id), None)

    def venue(self, venue_id: str) -> Venue | None:
        """Return one venue by id, if it is still known."""
        return next((v for v in self.venues if v.id == venue_id), None)

    def next_reservation(self) -> Reservation | None:
        """Return the soonest reservation that has not ended yet."""
        upcoming = [r for r in self.reservations if not r.is_past(self.fetched_at)]
        return min(upcoming, key=lambda r: r.start) if upcoming else None


@dataclass(frozen=True, slots=True)
class ProviderCapabilities:
    """What a provider plugin can actually do.

    Entities and services are built from these flags, so a provider that only
    reports machine status does not get booking buttons it cannot honour.
    """

    live_status: bool = True
    balance: bool = False
    booking: bool = False
    cancellation: bool = False
    statement: bool = False
    reservations_included_in_snapshot: bool = False
    machine_programs: bool = False
    push_notifications: bool = False


class LaundryError(Exception):
    """Base class for provider errors surfaced by this integration."""


class LaundryConnectionError(LaundryError):
    """The provider could not be reached."""


class LaundryRateLimitedError(LaundryConnectionError):
    """The provider asked us to slow down (HTTP 429, or a 403 block page).

    ``retry_after`` carries the upstream ``Retry-After`` value in seconds when
    the server sent one, and ``status`` the HTTP status that triggered it.
    """

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        """Store the upstream status and the requested cool-down."""
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


class LaundryHTTPResponseError(LaundryConnectionError):
    """The provider returned an unsuccessful status or an unusable body."""

    def __init__(self, endpoint: str, reason: str, status: int, *, safe_body: str) -> None:
        """Include a bounded preview; callers must redact credentials first."""
        self.status = status
        preview = safe_body[:120]
        if len(safe_body) > len(preview):
            preview += "…"
        super().__init__(f"{endpoint} {reason} (HTTP {status}); body={preview!r}")


class LaundryAuthError(LaundryError):
    """Credentials were rejected or the session expired."""


class LaundryCapabilityError(LaundryError):
    """The provider does not support the requested operation."""


class LaundryNotFoundError(LaundryError):
    """The requested venue, machine or reservation does not exist."""


class LaundryBookingError(LaundryError):
    """The provider refused the booking or cancellation."""

    def __init__(self, message: str, *, code: int | str | None = None) -> None:
        """Store the vendor error code alongside the message."""
        super().__init__(message)
        self.code = code


class LaundryProvider(ABC):
    """Contract every laundry provider plugin implements.

    Subclasses must be safe to instantiate from ``__init__`` forward: all I/O
    happens in :meth:`async_connect` and the async methods, never in the
    constructor. ``session`` is an ``aiohttp.ClientSession`` in Home Assistant,
    or a duck-typed stand-in in tests (``.get``/``.post`` returning an object
    with ``.status``, ``.text()`` and ``.json()``).
    """

    provider_id: ClassVar[str] = ""
    display_name: ClassVar[str] = ""
    version: ClassVar[str] = "0.1.0"
    capabilities: ClassVar[ProviderCapabilities] = ProviderCapabilities()
    requires_private_http_session: ClassVar[bool] = False
    """Use an account-specific cookie jar instead of sharing the HA session."""

    config_fields: ClassVar[Sequence[Mapping[str, Any]]] = ()
    """Declarative description of the credentials/config a provider needs.

    Consumed by the config flow so a new plugin needs no Home Assistant code::

        {"key": "username", "type": "text", "required": True,
         "label": "Username", "default": ""}
        {"key": "base_url", "type": "url", "required": True,
         "label": "Server address", "default": "https://…"}
        {"key": "secret", "type": "password", "required": True,
         "label": "Password"}

    Supported ``type`` values: ``text``, ``password``, ``url``, ``integer``,
    ``boolean``, ``select`` (with ``"options": [[value, label], …]``).
    """

    def __init__(
        self,
        config: Mapping[str, Any],
        *,
        session: Any = None,
        options: Mapping[str, Any] | None = None,
    ) -> None:
        """Store the validated config; perform no I/O."""
        self.config: Mapping[str, Any] = dict(config)
        self.options: Mapping[str, Any] = dict(options or {})
        self.session = session

    # -- lifecycle -------------------------------------------------------
    @abstractmethod
    async def async_connect(self) -> None:
        """Log in and prepare state.

        Raise :class:`LaundryAuthError` for bad credentials and
        :class:`LaundryConnectionError` when the endpoint is unreachable.
        """

    @abstractmethod
    async def async_fetch_snapshot(self) -> Snapshot:
        """Return the current account state. Called on every poll."""

    async def async_close(self) -> None:
        """Release resources. The shared aiohttp session is not closed here."""
        return None

    # -- optional operations --------------------------------------------
    async def async_slots(
        self,
        machine_id: str,
        start_date: date,
        days: int = 1,
        *,
        venue_id: str | None = None,
    ) -> dict[str, Any]:
        """Read a chunk of a machine or pooled group's calendar without changing it."""
        raise LaundryCapabilityError(
            f"{self.display_name or self.provider_id} does not support browsing slots"
        )

    async def async_book(
        self,
        machine_id: str,
        *,
        venue_id: str | None = None,
        start: datetime | None = None,
        duration: timedelta | None = None,
    ) -> Reservation:
        """Book a machine slot; providers without booking raise."""
        raise LaundryCapabilityError(
            f"{self.display_name or self.provider_id} does not support booking"
        )

    async def async_cancel(self, reservation_id: str, *, venue_id: str | None = None) -> None:
        """Cancel a reservation; providers without cancellation raise."""
        raise LaundryCapabilityError(
            f"{self.display_name or self.provider_id} does not support cancellation"
        )

    # -- helpers ---------------------------------------------------------
    @classmethod
    def supports(cls, capability: str) -> bool:
        """Return whether a named capability flag is set."""
        return bool(getattr(cls.capabilities, capability, False))

    def __repr__(self) -> str:
        """Return a debugging representation without secrets."""
        return f"<{type(self).__name__} provider_id={self.provider_id!r}>"


_TRANSLITERATION = str.maketrans(
    {
        "æ": "ae",
        "ø": "o",
        "å": "a",
        "ä": "a",
        "ö": "o",
        "ü": "u",
        "ß": "ss",
        "é": "e",
        "è": "e",
        "ê": "e",
        "á": "a",
        "ó": "o",
        "í": "i",
        "ú": "u",
        "ñ": "n",
        "ç": "c",
        "&": " and ",
    }
)


def slugify(value: str) -> str:
    """Return a stable ASCII identifier from vendor text.

    Nordic characters are transliterated rather than dropped, so ``Søndre Alle``
    becomes ``sondre_alle`` instead of ``s_ndre_alle``.
    """
    text = str(value).strip().lower().translate(_TRANSLITERATION)
    slug = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
    return slug or "unknown"


def as_utc(value: datetime | None) -> datetime | None:
    """Return ``value`` as an aware UTC datetime (naive input is assumed UTC)."""
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def parse_decimal(value: Any, *, decimal_separator: str = ".") -> Decimal | None:
    """Parse a vendor amount into a :class:`~decimal.Decimal`.

    Vendor APIs are inconsistent: ``"125.50"``, ``"125,50"``, ``"1 234,50"`` and
    plain numbers all occur. Empty or unparseable values return ``None`` instead
    of raising, because a missing balance must never break a poll.
    """
    if value is None:
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    # Currency words, symbols and stray punctuation vary wildly ("-12,00 kr.",
    # "1 234,50", "EUR 1.234,50"), so keep only what can be part of a number and
    # then decide which separator is the decimal one by position.
    text = re.sub(r"[^0-9,.\-\u2212]", "", str(value)).strip("-.,")
    if not text:
        return None
    negative = "\u2212" in str(value) or str(value).strip().startswith("-")
    if "-" in text[1:]:
        text = text.replace("-", "")
    text = text.replace("-", "").replace("\u2212", "")
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")
    text = text.rstrip(".,-")
    if not text:
        return None
    try:
        amount = Decimal(text)
    except Exception:
        return None
    return -amount if negative and amount > 0 else amount


def coerce_iterable(value: Any) -> Iterable[Any]:
    """Return ``value`` as an iterable, treating ``None`` as empty.

    Vendor JSON sometimes wraps a list in a single-element list or omits the key
    entirely; both shapes are normalised here.
    """
    if value is None:
        return ()
    if isinstance(value, (str, bytes, Mapping)):
        return (value,)
    if isinstance(value, Iterable):
        return value
    return (value,)
