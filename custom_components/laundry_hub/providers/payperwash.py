"""Electrolux PayPerWash / Vision Web provider (read-only)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import ClassVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aiohttp import ClientSession

from ..provider import (
    LaundryAuthError,
    LaundryError,
    LaundryProvider,
    ProviderCapabilities,
    Snapshot,
    Venue,
)
from ..provider.base import slugify
from .payperwash_portal import (
    BALANCE,
    BOOKINGS,
    CALENDAR,
    PortalClient,
    parse_balance,
    parse_bookings,
    parse_calendar,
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
        booking=False,
        cancellation=False,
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

    async def async_connect(self) -> None:
        """Authenticate and explicitly enter the configured terminal."""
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
        self._portal = PortalClient(self.session, str(self.config.get("base_url") or ""))
        terminal = await self._portal.connect(username, password, selection)
        self._venue = Venue(slugify(terminal.label), terminal.label, self.provider_id)

    async def async_fetch_snapshot(self) -> Snapshot:
        """Read our bookings, the statement and the portal's group calendar."""
        portal, venue, zone = self._portal, self._venue, self._zone
        if portal is None or venue is None or zone is None:
            raise LaundryAuthError("PayPerWash login and terminal selection required")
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
        return Snapshot(
            provider_id=self.provider_id,
            fetched_at=now,
            account=account,
            venues=(venue,),
            reservations=reservations,
            history=tuple(sorted(history, key=lambda row: row.at, reverse=True)[:_HISTORY_LIMIT]),
            history_truncated=has_more or len(history) >= _HISTORY_LIMIT,
            availability=(group,),
        )

    async def async_close(self) -> None:
        """Close sessions created outside HA entry setup; never close injected sessions."""
        self._portal = None
        self._venue = None
        if self._owns_session and self.session is not None:
            await self.session.close()
            self.session = None


PROVIDER_CLASS = PayPerWashProvider
