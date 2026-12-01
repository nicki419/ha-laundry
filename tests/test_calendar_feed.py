"""Exercise the calendar subscription through Home Assistant's HTTP stack."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.setup import async_setup_component
from test_ical import NOW, TOKEN, ZONE, reservation, snapshot
from test_setup import INIT_MODULE, _entity_id, _setup

from custom_components.laundry_hub.calendar_feed import CalendarFeed
from custom_components.laundry_hub.const import CONF_CALENDAR_TOKEN
from custom_components.laundry_hub.provider import LaundryConnectionError

EXTERNAL = "https://ha.dreamsasi.de"
INTERNAL = "http://192.168.10.2:8123"
CONDITIONAL = {"If-None-Match": "*", "If-Modified-Since": "Fri, 01 Jan 2038 00:00:00 GMT"}


def _next_booking(hass, entry):
    return hass.states.get(_entity_id(hass, entry, "nordre_alle_12_next_booking"))


def _field(ics, name):
    return next(line.split(":", 1)[1] for line in ics.splitlines() if line.startswith(f"{name}:"))


async def test_subscription_http_and_vendor_outage(
    hass, hass_client_no_auth, hass_storage, provider, monkeypatch
):
    monkeypatch.setattr("custom_components.laundry_hub.calendar_feed._utcnow", lambda: NOW)
    assert await async_setup_component(hass, "http", {"http": {}})
    hass.config.time_zone = "Europe/Copenhagen"
    hass.config.external_url = EXTERNAL
    hass.config.internal_url = INTERNAL
    booking = reservation(
        NOW + timedelta(days=1, hours=2),
        NOW + timedelta(days=1, hours=4),
    )
    provider.snapshot = snapshot(booking)
    entry = await _setup(hass, provider)
    token = entry.options[CONF_CALENDAR_TOKEN]
    path = f"/api/laundry_hub/calendar/{token}.ics"
    assert len(token) == 43
    assert _next_booking(hass, entry).attributes["calendar_url"] == EXTERNAL + path
    client = await hass_client_no_auth()
    response = await client.get(path, headers=CONDITIONAL)
    assert response.status == 200
    assert response.headers["Content-Type"] == "text/calendar; charset=utf-8"
    assert response.headers["Cache-Control"] == "no-store, no-cache, must-revalidate, private"
    assert response.headers["Pragma"] == "no-cache"
    assert "ETag" not in response.headers
    assert "Last-Modified" not in response.headers
    body = await response.text()
    assert body.count("BEGIN:VEVENT") == 1
    assert "SUMMARY:Vaskemaskine 4 — Ryttervænget 28" in body
    assert f"DTSTART;TZID=Europe/Copenhagen:{booking.start.astimezone(ZONE):%Y%m%dT%H%M%S}" in body
    assert f"DTEND;TZID=Europe/Copenhagen:{booking.end.astimezone(ZONE):%Y%m%dT%H%M%S}" in body
    assert TOKEN not in body and token not in body
    unknown = await client.get("/not-a-registered-path")
    assert unknown.status == 404
    for wrong in ("x" * 43, "short", "☃"):
        response = await client.get(f"/api/laundry_hub/calendar/{wrong}.ics")
        assert response.status == 404
        assert await response.read() == await unknown.read()
        assert response.headers["Content-Type"] == unknown.headers["Content-Type"]
        for header in ("Cache-Control", "Pragma"):
            assert response.headers.get(header) == unknown.headers.get(header)

    provider.fail_fetch = LaundryConnectionError("offline")
    await entry.runtime_data.coordinator.async_refresh()
    response = await client.get(path)
    assert response.status == 200
    assert await response.text() == body

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert (await client.get(path)).status == 404
    # Restart-style setup with a fresh feed object and persisted Store, but no vendor.
    provider.fail_connect = LaundryConnectionError("still offline")
    with patch(INIT_MODULE, return_value=provider):
        assert not await hass.config_entries.async_setup(entry.entry_id)
    response = await client.get(path)
    assert response.status == 200
    assert await response.text() == body
    assert TOKEN not in repr(hass_storage)


@pytest.mark.parametrize("internal", [INTERNAL, None])
async def test_subscription_url_falls_back_without_external_url(hass, provider, internal):
    hass.config.external_url = None
    hass.config.internal_url = internal
    entry = await _setup(hass, provider)
    token = entry.options[CONF_CALENDAR_TOKEN]
    assert _next_booking(hass, entry).attributes["calendar_url"] == (
        f"{internal or ''}/api/laundry_hub/calendar/{token}.ics"
    )


async def test_cancellation_is_visible_on_the_next_http_request(
    hass, hass_client_no_auth, hass_storage, provider, monkeypatch
):
    monkeypatch.setattr("custom_components.laundry_hub.calendar_feed._utcnow", lambda: NOW)
    assert await async_setup_component(hass, "http", {"http": {}})
    booking = reservation(NOW + timedelta(days=1), NOW + timedelta(days=1, hours=2))
    ended = reservation(NOW - timedelta(hours=2), NOW, machine="Expired machine")
    provider.snapshot = snapshot(booking, ended)
    entry = await _setup(hass, provider)
    path = f"/api/laundry_hub/calendar/{entry.options[CONF_CALENDAR_TOKEN]}.ics"
    client = await hass_client_no_auth()
    initial = await client.get(path)
    assert initial.status == 200
    before = (await initial.text()).replace("\r\n ", "")
    assert before.count("BEGIN:VEVENT") == 1
    assert "Expired machine" not in before
    assert _field(before, "STATUS") == "CONFIRMED"

    provider.snapshot = snapshot()
    await entry.runtime_data.coordinator.async_refresh()
    updated = await client.get(path, headers=CONDITIONAL)
    assert updated.status == 200
    after = (await updated.text()).replace("\r\n ", "")
    assert after.count("BEGIN:VEVENT") == 1
    assert _field(after, "UID") == _field(before, "UID")
    assert _field(after, "STATUS") == "CANCELLED"
    assert int(_field(after, "SEQUENCE")) == int(_field(before, "SEQUENCE")) + 1


async def test_subscription_omits_booking_after_its_end(
    hass, hass_client_no_auth, hass_storage, provider, monkeypatch
):
    now = NOW
    monkeypatch.setattr("custom_components.laundry_hub.calendar_feed._utcnow", lambda: now)
    assert await async_setup_component(hass, "http", {"http": {}})
    booking = reservation(NOW + timedelta(hours=1), NOW + timedelta(hours=2))
    provider.snapshot = snapshot(booking)
    entry = await _setup(hass, provider)
    path = f"/api/laundry_hub/calendar/{entry.options[CONF_CALENDAR_TOKEN]}.ics"
    client = await hass_client_no_auth()

    before = await client.get(path)
    assert before.status == 200
    assert (await before.text()).count("BEGIN:VEVENT") == 1

    # No vendor refresh: the next HTTP request alone must omit the ended booking.
    now = booking.end + timedelta(seconds=1)
    after = await client.get(path)
    assert after.status == 200
    assert "BEGIN:VEVENT" not in await after.text()


async def test_cancelled_events_survive_store_round_trip_and_expire(hass, hass_storage):
    near = reservation(NOW + timedelta(days=1), NOW + timedelta(days=1, hours=2))
    far = reservation(NOW + timedelta(days=75), NOW + timedelta(days=75, hours=2))
    feed = CalendarFeed(hass, "entry")
    await feed.async_load(NOW)
    await feed.async_update(snapshot(near, far), NOW)
    original = feed.render(ZONE, NOW).replace("\r\n ", "")
    assert original.count("STATUS:CONFIRMED") == 2
    later = NOW + timedelta(minutes=5)
    await feed.async_update(snapshot(), later)
    after = feed.render(ZONE, later).replace("\r\n ", "")
    assert after.count("STATUS:CANCELLED") == 2
    assert _field(after, "UID") == _field(original, "UID")
    assert int(_field(after, "SEQUENCE")) > int(_field(original, "SEQUENCE"))
    assert TOKEN not in repr(hass_storage)

    restarted = CalendarFeed(hass, "entry")
    await restarted.async_load(later)
    await restarted.async_update(snapshot(), later)
    assert restarted.render(ZONE, later).replace("\r\n ", "") == after
    after_near_end = near.end
    assert restarted.render(ZONE, after_near_end).count("STATUS:CANCELLED") == 1
    after_window = later + timedelta(days=60)
    assert "BEGIN:VEVENT" not in restarted.render(ZONE, after_window)
    await restarted.async_update(snapshot(), after_window)
    assert hass_storage["laundry_hub.calendar.entry"]["data"] == []

    await feed.async_update(snapshot(near), later)
    returned = feed.render(ZONE, later).replace("\r\n ", "")
    assert _field(returned, "UID") == _field(original, "UID")
    assert "STATUS:CONFIRMED" in returned
    assert int(_field(returned, "SEQUENCE")) > int(_field(after, "SEQUENCE"))
