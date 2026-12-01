"""Serialize public laundry reservation data as an iCalendar subscription."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from hashlib import sha256
from zoneinfo import ZoneInfo

from .provider import Reservation

_DATE_TIME = "%Y%m%dT%H%M%S"
_DAY = timedelta(days=1)
_SECOND = timedelta(seconds=1)


@dataclass(frozen=True, slots=True)
class CalendarEvent:
    """Only the public data needed for an event, never provider metadata."""

    reservation_id: str
    machine: str
    venue: str
    start: datetime
    end: datetime
    updated: datetime
    sequence: int = 0
    cancelled: bool = False

    @classmethod
    def from_reservation(cls, reservation: Reservation, venue: str, now: datetime) -> CalendarEvent:
        """Project a provider reservation without retaining the vendor action token."""
        return cls(
            reservation.id,
            reservation.machine_name or reservation.machine_id or "Laundry machine",
            venue,
            reservation.start.astimezone(UTC),
            reservation.end.astimezone(UTC),
            now.astimezone(UTC),
        )


def _text(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\n", "\\n")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )


def _fold(line: str) -> str:
    size = 0
    parts = []
    for char in line:
        width = len(char.encode("utf-8"))
        if size + width > 75:
            parts.append("\r\n ")
            size = 1
        parts.append(char)
        size += width
    return "".join(parts)


def _offset(offset: timedelta) -> str:
    seconds = abs(offset) // _SECOND
    hours, seconds = divmod(seconds, 3600)
    minutes, seconds = divmod(seconds, 60)
    return f"{'-' if offset < timedelta(0) else '+'}{hours:02}{minutes:02}" + (
        f"{seconds:02}" if seconds else ""
    )


def _zone_state(zone: ZoneInfo, instant: datetime) -> tuple[timedelta, bool, str | None]:
    local = instant.astimezone(zone)
    return local.utcoffset() or timedelta(0), bool(local.dst()), local.tzname()


def _observance(
    instant: datetime, previous: timedelta, state: tuple[timedelta, bool, str | None]
) -> Iterator[str]:
    offset, daylight, name = state
    kind = "DAYLIGHT" if daylight else "STANDARD"
    yield f"BEGIN:{kind}"
    # RFC 5545 expresses a transition in the wall time before the change.
    yield f"DTSTART:{instant + previous:{_DATE_TIME}}"
    yield f"TZOFFSETFROM:{_offset(previous)}"
    yield f"TZOFFSETTO:{_offset(offset)}"
    if name:
        yield f"TZNAME:{_text(name)}"
    yield f"END:{kind}"


@lru_cache(maxsize=32)
def _timezone(zone: ZoneInfo, first_year: int, last_year: int) -> tuple[str, ...]:
    """Embed concrete tzdata observances spanning the event dates."""
    start = datetime(first_year, 1, 1, tzinfo=UTC)
    end = datetime(last_year, 1, 1, tzinfo=UTC)
    previous = _zone_state(zone, start)
    lines = ["BEGIN:VTIMEZONE", f"TZID:{_text(zone.key)}"]
    lines.extend(_observance(start, previous[0], previous))
    cursor = start
    while cursor < end:
        next_day = cursor + _DAY
        state = _zone_state(zone, next_day)
        if state != previous:
            low, high = cursor, next_day
            while high - low > _SECOND:
                middle = low + ((high - low) // _SECOND // 2) * _SECOND
                if _zone_state(zone, middle) == previous:
                    low = middle
                else:
                    high = middle
            lines.extend(_observance(high, previous[0], state))
            previous = state
        cursor = next_day
    return (*lines, "END:VTIMEZONE")


def _event_lines(event: CalendarEvent, zone: ZoneInfo) -> Iterator[str]:
    start, end = event.start.astimezone(zone), event.end.astimezone(zone)
    uid = sha256(event.reservation_id.encode()).hexdigest()
    status = "CANCELLED" if event.cancelled else "CONFIRMED"
    description = (
        f"Machine: {event.machine}\nBooked: {start:%Y-%m-%d %H:%M %Z}"
        f" – {end:%Y-%m-%d %H:%M %Z}\nVenue: {event.venue}"
    )
    yield "BEGIN:VEVENT"
    yield f"UID:{uid}@laundry-hub"
    yield f"DTSTAMP:{event.updated.astimezone(UTC):{_DATE_TIME}}Z"
    if start.fold or end.fold:
        # A local TZID value always selects the first occurrence of a repeated
        # wall time. Use explicit UTC instants for this otherwise ambiguous slot.
        yield f"DTSTART:{event.start.astimezone(UTC):{_DATE_TIME}}Z"
        yield f"DTEND:{event.end.astimezone(UTC):{_DATE_TIME}}Z"
    else:
        yield f"DTSTART;TZID={zone.key}:{start:{_DATE_TIME}}"
        yield f"DTEND;TZID={zone.key}:{end:{_DATE_TIME}}"
    yield f"SEQUENCE:{event.sequence}"
    yield f"STATUS:{status}"
    yield f"SUMMARY:{_text(f'{event.machine} — {event.venue}')}"
    yield f"LOCATION:{_text(event.venue)}"
    yield f"DESCRIPTION:{_text(description)}"
    yield "TRANSP:OPAQUE"
    yield "END:VEVENT"


def build_ical(events: Iterable[CalendarEvent], zone: ZoneInfo, now: datetime) -> str:
    """Render the current subscription, omitting every slot that has ended."""
    now = now.astimezone(UTC)
    current = sorted((e for e in events if e.end > now), key=lambda e: (e.start, e.reservation_id))
    years = [date.astimezone(zone).year for event in current for date in (event.start, event.end)]
    years.append(now.astimezone(zone).year)
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Laundry Hub//Reservations//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "REFRESH-INTERVAL;VALUE=DURATION:PT15M",
        "X-PUBLISHED-TTL:PT15M",
        *_timezone(zone, min(years) - 1, max(years) + 2),
    ]
    for event in current:
        lines.extend(_event_lines(event, zone))
    lines.append("END:VCALENDAR")
    return "\r\n".join(map(_fold, lines)) + "\r\n"
