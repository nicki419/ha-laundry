"""Persist the last good calendar data and serve private subscription URLs."""

from __future__ import annotations

import logging
import re
import secrets
from asyncio import Lock
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import CONF_CALENDAR_TOKEN, DOMAIN
from .ical import CalendarEvent, build_ical
from .provider import Snapshot

_LOGGER = logging.getLogger(__name__)
_FEEDS = f"{DOMAIN}_calendar_feeds"
_VIEW = f"{DOMAIN}_calendar_view"
_TOKEN_FORMAT = re.compile(r"[a-zA-Z0-9_-]{43}")
_TOMBSTONE_WINDOW = timedelta(days=60)
_PATH = f"/api/{DOMAIN}/calendar/{{token}}.ics"


def _store(hass: HomeAssistant, entry_id: str) -> Store[list[dict[str, Any]]]:
    return Store(hass, 1, f"{DOMAIN}.calendar.{entry_id}", private=True)


class CalendarFeed:
    """Keep confirmed events and tombstones, independent of provider availability."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store = _store(hass, entry_id)
        self._events: dict[str, CalendarEvent] = {}
        self._lock = Lock()
        self._dirty = False

    @staticmethod
    def _live(event: CalendarEvent, now: datetime) -> bool:
        return event.end > now and (not event.cancelled or event.updated + _TOMBSTONE_WINDOW > now)

    async def async_load(self, now: datetime) -> None:
        """Restore the last good calendar on startup, ignoring expired records."""
        data = await self._store.async_load() or []
        for row in data:
            event = CalendarEvent(
                **{
                    **row,
                    **{
                        key: datetime.fromisoformat(row[key]) for key in ("start", "end", "updated")
                    },
                }
            )
            self._events[event.reservation_id] = event
        await self.async_prune(now)

    async def _async_save(self, events: dict[str, CalendarEvent]) -> None:
        if self._events == events and not self._dirty:
            return
        self._events = events
        data = [
            {
                **asdict(event),
                **{key: getattr(event, key).isoformat() for key in ("start", "end", "updated")},
            }
            for event in events.values()
        ]
        try:
            await self._store.async_save(data)
        except (OSError, HomeAssistantError):
            self._dirty = True
            _LOGGER.warning("Could not save laundry calendar data; keeping it in memory")
        else:
            self._dirty = False

    async def async_update(self, snapshot: Snapshot, now: datetime) -> None:
        """Reconcile successful snapshots only; a transport error is not a cancellation."""
        async with self._lock:
            events: dict[str, CalendarEvent] = {}
            for reservation in snapshot.reservations:
                venue = snapshot.venue(reservation.venue_id)
                event = CalendarEvent.from_reservation(
                    reservation, venue.name if venue else reservation.venue_id, now
                )
                if not self._live(event, now):
                    continue
                old = self._events.get(event.reservation_id)
                if old and self._live(old, now):
                    candidate = replace(event, updated=old.updated, sequence=old.sequence)
                    event = old if candidate == old else replace(event, sequence=old.sequence + 1)
                events[event.reservation_id] = event
            for key, old in self._events.items():
                if key in events or not self._live(old, now):
                    continue
                if not old.cancelled and old.start > now:
                    old = replace(old, updated=now, sequence=old.sequence + 1, cancelled=True)
                # A vendor's *upcoming* list may drop an in-progress booking.
                events[key] = old
            await self._async_save(events)

    async def async_prune(self, now: datetime) -> None:
        """Clean up persisted records even when requests arrive during an outage."""
        async with self._lock:
            await self._async_save(
                {key: event for key, event in self._events.items() if self._live(event, now)}
            )

    def render(self, zone: ZoneInfo, now: datetime) -> str:
        """Serve the last known data, filtered against the clock at request time."""
        return build_ical(
            (event for event in self._events.values() if self._live(event, now)), zone, now
        )


def _utcnow() -> datetime:
    """Indirection so tests can pin the clock without freezing global time."""
    return dt_util.utcnow()


class LaundryCalendarView(HomeAssistantView):
    """Authenticate subscription GETs solely with their bearer URL token."""

    url = _PATH
    name = f"api:{DOMAIN}:calendar"
    requires_auth = False

    async def get(self, request: web.Request, token: str) -> web.Response:
        """Serve a calendar or the same 404 for every nonmatching token."""
        hass: HomeAssistant = request.app["hass"]
        matched = None
        if _TOKEN_FORMAT.fullmatch(token):
            feeds = hass.data[_FEEDS]
            for entry in hass.config_entries.async_entries(DOMAIN):
                credential = entry.options.get(CONF_CALENDAR_TOKEN, "")
                if (
                    entry.disabled_by is None
                    and isinstance(credential, str)
                    and _TOKEN_FORMAT.fullmatch(credential)
                    and secrets.compare_digest(token, credential)
                ):
                    matched = feeds.get(entry.entry_id)
        headers = {
            "Cache-Control": "no-store, no-cache, must-revalidate, private",
            "Pragma": "no-cache",
        }
        if matched is None:
            # Bare 404: identical to any other unknown path, so a probe cannot
            # tell a real subscription URL from a miss.
            raise web.HTTPNotFound()
        zone = await dt_util.async_get_time_zone(hass.config.time_zone or "UTC")
        if zone is None:
            zone = await dt_util.async_get_time_zone("UTC")
            assert zone is not None
        now = _utcnow()
        await matched.async_prune(now)
        return web.Response(
            text=matched.render(zone, now),
            content_type="text/calendar",
            charset="utf-8",
            headers=headers,
        )


@callback
def calendar_url(hass: HomeAssistant, entry: ConfigEntry) -> str | None:
    """Expose the configured public URL, the internal URL, or just the private path."""
    if not (token := entry.options.get(CONF_CALENDAR_TOKEN)):
        return None
    base = hass.config.external_url or hass.config.internal_url or ""
    return base.rstrip("/") + _PATH.format(token=token)


async def async_setup_calendar(hass: HomeAssistant, entry: ConfigEntry) -> CalendarFeed:
    """Initialize an account's persisted feed before attempting vendor connectivity."""
    if not entry.options.get(CONF_CALENDAR_TOKEN):
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, CONF_CALENDAR_TOKEN: secrets.token_urlsafe(32)}
        )
    feeds = hass.data.setdefault(_FEEDS, {})
    if (feed := feeds.get(entry.entry_id)) is None:
        feed = CalendarFeed(hass, entry.entry_id)
        await feed.async_load(dt_util.utcnow())
        feeds[entry.entry_id] = feed
    if getattr(hass, "http", None) is not None and not hass.data.get(_VIEW):
        hass.http.register_view(LaundryCalendarView())
        hass.data[_VIEW] = True
    return feed


@callback
def async_unload_calendar(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Stop serving the account on unload."""
    hass.data.get(_FEEDS, {}).pop(entry.entry_id, None)


async def async_remove_calendar(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete persisted events when the account is removed from Home Assistant."""
    async_unload_calendar(hass, entry)
    await _store(hass, entry.entry_id).async_remove()
