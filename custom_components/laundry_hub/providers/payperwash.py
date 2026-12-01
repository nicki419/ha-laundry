"""Electrolux PayPerWash / Vision Web provider."""

from __future__ import annotations

from asyncio import Lock
from datetime import UTC, date, datetime, timedelta
from typing import Any, ClassVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiohttp import ClientSession

from ..provider import (
    LaundryAuthError,
    LaundryBookingError,
    LaundryError,
    LaundryNotFoundError,
    LaundryProvider,
    ProviderCapabilities,
    Reservation,
    Snapshot,
    Venue,
)
from ..provider.base import ReservationRule, ReservationScope, slugify
from ..transport import settings_from
from .payperwash_portal import (
    BALANCE,
    BOOKINGS,
    CALENDAR,
    PortalClient,
    parse_balance,
    parse_bookings,
    parse_calendar,
    reservation_id,
)

_HISTORY_LIMIT = 31  # One extra row lets the existing sensor report truncation.
_MAX_STATEMENT_PAGES = 6


def _utcnow() -> datetime:
    return datetime.now(UTC)


class PayPerWashProvider(LaundryProvider):
    """Use the WebForms terminal context; do not model groups as machines."""

    provider_id = "payperwash"
    display_name = "Electrolux PayPerWash (Vision Web)"
    requires_private_http_session = True
    capabilities: ClassVar[ProviderCapabilities] = ProviderCapabilities(
        balance=True,
        statement=True,
        reservations_included_in_snapshot=True,
        live_status=False,
        booking=True,
        cancellation=True,
        machine_programs=False,
    )
    config_fields = (
        {"key": "base_url", "type": "url", "required": True, "label": "Portal base URL"},
        {"key": "username", "type": "text", "required": True, "label": "Username"},
        {"key": "password", "type": "password", "required": True, "label": "Password"},
        {
            "key": "terminal",
            "type": "text",
            "required": True,
            "label": "Terminal label or one-based index",
        },
        {
            "key": "timezone",
            "type": "text",
            "required": False,
            "label": "Venue timezone",
            "default": "Europe/Copenhagen",
        },
    )

    def __init__(self, config, *, session=None, options=None) -> None:
        super().__init__(config, session=session, options=options)
        self._owns_session = session is None
        self._portal: PortalClient | None = None
        self._venue: Venue | None = None
        self._zone: ZoneInfo | None = None
        self._lock = Lock()  # Each navigation/action sequence owns the current form state.

    async def async_connect(self) -> None:
        """Authenticate and explicitly enter the configured terminal."""
        async with self._lock:
            await self._connect()

    async def _connect(self) -> None:
        self._venue = None
        try:
            self._zone = ZoneInfo(str(self.config.get("timezone") or "Europe/Copenhagen"))
        except (ValueError, ZoneInfoNotFoundError):
            raise LaundryError("PayPerWash requires a valid IANA timezone") from None
        username = str(self.config.get("username") or "")
        password = str(self.config.get("password") or "")
        if not username or not password:
            raise LaundryAuthError("PayPerWash login requires username and password")
        selection = str(self.config.get("terminal") or "").strip()
        if not selection:
            raise LaundryError(
                "PayPerWash TerminalSelector.aspx: terminal label or index is required"
            )
        if self.session is None:
            self.session = ClientSession()
        self._portal = PortalClient(
            self.session,
            str(self.config.get("base_url") or ""),
            settings=settings_from(self.options),
        )
        terminal = await self._portal.connect(username, password, selection)
        self._venue = Venue(slugify(terminal.label), terminal.label, self.provider_id)

    def _context(self, venue_id: str | None = None) -> tuple[PortalClient, Venue, ZoneInfo]:
        portal, venue, zone = self._portal, self._venue, self._zone
        if portal is None or venue is None or zone is None:
            raise LaundryAuthError("PayPerWash login and terminal selection required")
        if venue_id is not None and venue_id != venue.id:
            raise LaundryNotFoundError("PayPerWash terminal not found.")
        return portal, venue, zone

    async def async_slots(
        self,
        machine_id: str,
        start_date: date,
        days: int = 1,
        *,
        venue_id: str | None = None,
    ) -> dict[str, Any]:
        """Read pooled turns and match ownership against the account's own bookings."""
        if type(days) is not int or not 1 <= days <= 14:
            raise LaundryBookingError("days must be an integer from 1 to 14")
        async with self._lock:
            portal, venue, zone = self._context(venue_id)
            now = _utcnow()
            group_id = slugify(machine_id)
            name, first, last, has_next, slots = await portal.calendar_slots(
                venue.id, group_id, start_date, days, zone, now
            )
            own = (
                {
                    (booking.id, booking.end): booking
                    for booking in parse_bookings(await portal.open(BOOKINGS), venue.id, zone, now)
                }
                if slots
                else {}
            )
        turns = []
        for slot in slots:
            booking = own.get((reservation_id(venue.id, name, slot.start), slot.end))
            turn = {
                "start": slot.start.isoformat(),
                "end": slot.end.isoformat(),
                "taken": booking is not None or not slot.free,
                "mine": booking is not None,
            }
            if booking is not None and booking.can_cancel:
                turn["reservation_id"] = booking.id
            turns.append(turn)
        return {
            "machine_id": group_id,
            "machine_name": name,
            "from": first.isoformat(),
            "to": last.isoformat(),
            "has_next": has_next,
            "slots": turns,
        }

    async def async_book(
        self,
        machine_id: str,
        *,
        venue_id: str | None = None,
        start: datetime | None = None,
        duration: timedelta | None = None,
    ) -> Reservation:
        """Book a group slot. The portal defines its duration."""
        async with self._lock:
            portal, venue, zone = self._context(venue_id)
            if start is None:
                raise LaundryBookingError("Choose a PayPerWash slot start time.")
            local_start = start.astimezone(zone) if start.tzinfo else start.replace(tzinfo=zone)
            return await portal.book(venue.id, machine_id, local_start, _utcnow())

    async def async_cancel(self, reservation_id: str, *, venue_id: str | None = None) -> None:
        """Resolve and cancel the matching row on a fresh Min side page."""
        async with self._lock:
            portal, venue, zone = self._context(venue_id)
            await portal.cancel(venue.id, reservation_id, zone, _utcnow())

    async def async_fetch_snapshot(self) -> Snapshot:
        """Read our bookings, the statement and the portal's group calendar."""
        async with self._lock:
            return await self._fetch_snapshot()

    async def _fetch_snapshot(self) -> Snapshot:
        portal, venue, zone = self._context()
        now = _utcnow()
        reservations = parse_bookings(await portal.open(BOOKINGS), venue.id, zone, now)
        page = parse_balance(await portal.open(BALANCE), venue.id, zone)
        account = page.account
        history = list(page.runs)
        seen_pages = {page.transaction_rows}
        for _ in range(_MAX_STATEMENT_PAGES - 1):
            if len(history) >= _HISTORY_LIMIT or not portal.has_next_transactions():
                break
            page = parse_balance(await portal.next_transactions(), venue.id, zone)
            if page.transaction_rows in seen_pages:
                raise LaundryError(
                    f"PayPerWash {BALANCE}: transaction pager returned a previous page"
                )
            seen_pages.add(page.transaction_rows)
            history.extend(page.runs)
        has_more = portal.has_next_transactions()
        group = parse_calendar(await portal.open(CALENDAR), venue.id, zone, now)
        group_id = slugify(group.name)
        return Snapshot(
            provider_id=self.provider_id,
            fetched_at=now,
            account=account,
            venues=(venue,),
            reservations=reservations,
            reservation_rules=(
                ReservationRule(
                    id=group_id,
                    venue_id=venue.id,
                    label=group.name,
                    scope=ReservationScope.VENUE,
                    # The portal lists our bookings, not how many are allowed.
                    extra={"booking_group_id": group_id, "booking_timezone": zone.key},
                ),
            ),
            history=tuple(sorted(history, key=lambda row: row.at, reverse=True)[:_HISTORY_LIMIT]),
            history_truncated=has_more or len(history) >= _HISTORY_LIMIT,
            availability=(group,),
        )

    async def async_close(self) -> None:
        """Close sessions created outside HA entry setup; never close injected sessions."""
        async with self._lock:
            self._portal = None
            self._venue = None
            if self._owns_session and self.session is not None:
                await self.session.close()
                self.session = None


PROVIDER_CLASS = PayPerWashProvider
