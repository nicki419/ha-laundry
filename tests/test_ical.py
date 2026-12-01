"""iCalendar serialization and reservation lifecycle tests."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from fake_provider import make_snapshot

from custom_components.laundry_hub.provider import Reservation

NOW = datetime(2026, 11, 30, 12, tzinfo=UTC)
ZONE = ZoneInfo("Europe/Copenhagen")
TOKEN = "private-vendor-action-token"


def reservation(start, end, *, machine="Vaskemaskine 4"):
    return Reservation(
        id=f"nordre_alle_12:vask_1:{start.isoformat()}",
        venue_id="nordre_alle_12",
        machine_id="vask_1",
        machine_name=machine,
        start=start,
        end=end,
        extra={"session": TOKEN},
    )


def snapshot(*reservations):
    base = make_snapshot()
    return replace(
        base,
        fetched_at=NOW,
        venues=(replace(base.venues[0], name="Ryttervænget 28"),),
        reservations=reservations,
    )


def test_calendar_folds_escapes_and_serializes_in_the_ha_timezone():
    from custom_components.laundry_hub.ical import CalendarEvent, build_ical

    winter = reservation(
        datetime(2026, 12, 1, 14, tzinfo=UTC),
        datetime(2026, 12, 1, 16, tzinfo=UTC),
        machine="Vask, ; \\\r\n" + "æ🧺" * 45,
    )
    summer = reservation(datetime(2027, 7, 1, 14, tzinfo=UTC), datetime(2027, 7, 1, 16, tzinfo=UTC))
    events = [CalendarEvent.from_reservation(r, "Ryttervænget 28", NOW) for r in (winter, summer)]
    ics = build_ical(events, ZONE, NOW)
    lines = ics.encode().split(b"\r\n")
    assert lines[-1] == b""
    assert all(len(line) <= 75 and b"\n" not in line and b"\r" not in line for line in lines)
    for line in lines:
        line.decode("utf-8")  # folds may not split a multibyte character
    for prefix in ("SUMMARY:Vask,", "DESCRIPTION:Machine: Vask,"):
        escaped = prefix.replace(",", "\\,")
        physical_lines = ics.split("\r\n")
        index = next(i for i, line in enumerate(physical_lines) if line.startswith(escaped))
        assert physical_lines[index + 1].startswith(" æ") or physical_lines[index + 1].startswith(
            " 🧺"
        )
    unfolded = ics.replace("\r\n ", "")
    assert "SUMMARY:Vask\\, \\; \\\\\\n" in unfolded
    assert "LOCATION:Ryttervænget 28" in unfolded
    assert TOKEN not in unfolded
    assert unfolded.count("BEGIN:VEVENT\r\n") == 2
    for field in (
        "VERSION:2.0",
        "PRODID:",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "REFRESH-INTERVAL;VALUE=DURATION:PT15M",
        "X-PUBLISHED-TTL:PT15M",
        "BEGIN:VTIMEZONE",
        "TZID:Europe/Copenhagen",
        "BEGIN:STANDARD",
        "BEGIN:DAYLIGHT",
        "DTSTAMP:20261130T120000Z",
        "DTSTART;TZID=Europe/Copenhagen:20261201T150000",
        "DTEND;TZID=Europe/Copenhagen:20261201T170000",
        "DTSTART;TZID=Europe/Copenhagen:20270701T160000",
        "DTEND;TZID=Europe/Copenhagen:20270701T180000",
        "TRANSP:OPAQUE",
        "STATUS:CONFIRMED",
        "SEQUENCE:0",
    ):
        assert field in unfolded
    again = build_ical([replace(events[0], updated=NOW + timedelta(minutes=5))], ZONE, NOW)
    assert next(line for line in unfolded.splitlines() if line.startswith("UID:")) in again.replace(
        "\r\n ", ""
    )


def test_calendar_includes_running_but_not_ended_reservations():
    from custom_components.laundry_hub.ical import CalendarEvent, build_ical

    ended = reservation(NOW - timedelta(days=2), NOW - timedelta(days=1), machine="Yesterday")
    running = reservation(NOW - timedelta(hours=1), NOW + timedelta(hours=1), machine="Today")
    just_ended = reservation(NOW - timedelta(hours=2), NOW, machine="Just ended")
    events = [
        CalendarEvent.from_reservation(r, "Laundry", NOW) for r in (ended, running, just_ended)
    ]
    ics = build_ical(events, ZONE, NOW)
    assert "SUMMARY:Today — Laundry" in ics
    assert ics.count("BEGIN:VEVENT\r\n") == 1
    assert "Yesterday" not in ics
    assert "Just ended" not in ics
