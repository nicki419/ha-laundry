"""Setup, entity and service tests against a real Home Assistant instance."""

from __future__ import annotations

from datetime import date, timedelta
from unittest.mock import AsyncMock, call, patch

import pytest
import voluptuous as vol
from fake_provider import FakeProvider
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from support import FakeResponse, kombine_session, load_json

from custom_components.laundry_hub import async_setup_entry
from custom_components.laundry_hub.const import (
    CONF_CREDENTIALS,
    CONF_PROVIDER,
    CONF_VENUES,
    DOMAIN,
    EVENT_STATE_CHANGED,
)
from custom_components.laundry_hub.provider import LaundryAuthError, MachineState
from custom_components.laundry_hub.providers.kombine_flex import KombineFlexProvider

INIT_MODULE = "custom_components.laundry_hub.create_provider"
CREDENTIALS = {"base_url": "https://laundry.example.com", "username": "nick", "password": "secret"}


def _entry(**options) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Home laundry",
        data={CONF_PROVIDER: "rco_vision", CONF_CREDENTIALS: CREDENTIALS},
        options={CONF_VENUES: ["nordre_alle_12"], **options},
        unique_id="rco_vision_nick",
    )


def _entity_id(hass: HomeAssistant, entry: MockConfigEntry, suffix: str) -> str:
    """Resolve an entity id from its unique id.

    Entity ids depend on Home Assistant's naming rules (device name, area,
    registry history), which differ between releases. Unique ids are ours and
    stable, so tests assert through them.
    """
    registry = er.async_get(hass)
    wanted = f"{entry.entry_id}_{suffix}"
    for entity in registry.entities.values():
        if entity.config_entry_id == entry.entry_id and entity.unique_id == wanted:
            return entity.entity_id
    raise AssertionError(f"no entity with unique id {wanted!r}")


@pytest.fixture
def provider() -> FakeProvider:
    """Return the fake provider shared with the setup patch."""
    return FakeProvider(CREDENTIALS)


async def _setup(hass: HomeAssistant, provider: FakeProvider, **options) -> MockConfigEntry:
    """Set the entry up with the fake provider."""
    entry = _entry(**options)
    entry.add_to_hass(hass)
    with patch(INIT_MODULE, return_value=provider):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_setup_and_unload(hass: HomeAssistant, provider: FakeProvider) -> None:
    """A successful setup registers entities, services and cleans up on unload."""
    entry = await _setup(hass, provider)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.provider is provider
    assert hasattr(hass.services, "async_call")

    for service in ("book", "cancel", "refresh", "slots"):
        assert hass.services.has_service(DOMAIN, service)

    balance_id = _entity_id(hass, entry, "nordre_alle_12_balance")
    status_id = _entity_id(hass, entry, "nordre_alle_12_vask_1_status")
    remaining_id = _entity_id(hass, entry, "nordre_alle_12_vask_1_remaining_time")
    in_use_id = _entity_id(hass, entry, "nordre_alle_12_vask_1_in_use")
    calendar_id = _entity_id(hass, entry, "nordre_alle_12_calendar")
    assert balance_id.startswith("sensor.")
    assert status_id.startswith("sensor.")
    assert remaining_id.startswith("sensor.")
    assert in_use_id.startswith("binary_sensor.")
    assert calendar_id.startswith("calendar.")

    balance = hass.states.get(balance_id)
    assert balance.state == "125.5"
    assert balance.attributes["venue_id"] == "nordre_alle_12"
    assert balance.attributes["entry_id"] == entry.entry_id

    status = hass.states.get(status_id)
    assert status.state == MachineState.RUNNING.value
    assert status.attributes["machine_id"] == "vask_1"
    assert status.attributes["kind"] == "washer"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert provider.closed == 1
    assert not hass.services.has_service(DOMAIN, "book")
    assert not hass.services.has_service(DOMAIN, "slots")


async def test_setup_requires_auth_reauth(hass: HomeAssistant, provider: FakeProvider) -> None:
    """Rejected credentials start the reauth flow instead of failing forever."""
    provider.fail_connect = LaundryAuthError("nope")
    entry = _entry()
    entry.add_to_hass(hass)
    with patch(INIT_MODULE, return_value=provider):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert any(flow["context"].get("source") == "reauth" for flow in flows)


async def test_entities_are_disabled_for_unselected_venue(
    hass: HomeAssistant, provider: FakeProvider
) -> None:
    """Venues not selected in the options produce no entities."""
    entry = await _setup(hass, provider, **{CONF_VENUES: []})
    registry = er.async_get(hass)
    created = [e for e in registry.entities.values() if e.config_entry_id == entry.entry_id]
    assert created == []
    assert entry.state == ConfigEntryState.LOADED


async def test_refresh_service(hass: HomeAssistant, provider: FakeProvider) -> None:
    """The refresh service triggers a poll."""
    await _setup(hass, provider)
    calls = 0
    original = provider.async_fetch_snapshot

    async def counting():
        nonlocal calls
        calls += 1
        return await original()

    provider.async_fetch_snapshot = counting
    await hass.services.async_call(DOMAIN, "refresh", {}, blocking=True)
    await hass.async_block_till_done()
    assert calls >= 1


@pytest.fixture
def kombine_live():
    """Serve fixture snapshots, allowing a sequence of bad Live5 replies."""
    session_token = "fixture-account-token"
    session = kombine_session()
    get = session.get
    replies = []

    async def get_with_live_replies(url, **kwargs):
        response = await get(url, **kwargs)
        if "/Location/Live5/" in url and replies:
            return replies.pop(0)
        return response

    session.get = get_with_live_replies
    provider = KombineFlexProvider({"session": session_token}, session=session)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Kombine laundry",
        data={CONF_PROVIDER: "kombine_flex"},
    )
    return entry, provider, replies, session_token


async def test_bad_first_live_refresh_enters_setup_retry(hass, kombine_live, caplog):
    """An exhausted HTML/empty response leaves setup pending until HA retries."""
    entry, provider, replies, token = kombine_live
    html = f"<html>Try again later. session={token}</html>" + "x" * 120 + "outside-preview"
    replies.extend([FakeResponse(""), FakeResponse(html), FakeResponse(html)])
    entry.add_to_hass(hass)
    with (
        patch(INIT_MODULE, return_value=provider),
        patch("custom_components.laundry_hub.providers.kombine_flex.sleep") as delay,
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.SETUP_RETRY
        assert not hasattr(entry, "runtime_data")
        assert not er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        assert not hass.services.has_service(DOMAIN, "refresh")
        assert "Location/Live5 returned invalid JSON (HTTP 200); body=" in caplog.text
        assert "<html>Try again later." in caplog.text
        assert token not in caplog.text
        assert "outside-preview" not in caplog.text
        assert delay.await_args_list == [call(0.5), call(1.5)]
        assert not replies

        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=10))
        await hass.async_block_till_done(wait_background_tasks=True)
        assert entry.state is ConfigEntryState.LOADED
        assert er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)


@pytest.mark.parametrize(
    "bad_reply",
    [FakeResponse("<html>Temporary</html>"), FakeResponse({"Return": 100}, status=503)],
)
async def test_second_live_attempt_completes_setup(hass, kombine_live, bad_reply):
    """A transient non-JSON or 5xx read recovers before HA needs to retry setup."""
    entry, provider, replies, _ = kombine_live
    replies.append(bad_reply)
    entry.add_to_hass(hass)
    with (
        patch(INIT_MODULE, return_value=provider),
        patch("custom_components.laundry_hub.providers.kombine_flex.sleep") as delay,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    delay.assert_awaited_once_with(0.5)
    assert entry.state is ConfigEntryState.LOADED
    assert er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)


async def test_setup_propagates_first_refresh_not_ready(hass, provider):
    """The integration doesn't replace the coordinator's setup retry exception."""
    error = ConfigEntryNotReady("try again", translation_key="unavailable")
    with (
        patch(INIT_MODULE, return_value=provider),
        patch("custom_components.laundry_hub.LaundryHubCoordinator") as coordinator,
    ):
        coordinator.return_value.async_config_entry_first_refresh = AsyncMock(side_effect=error)
        with pytest.raises(ConfigEntryNotReady) as raised:
            await async_setup_entry(hass, _entry())
    assert raised.value is error


async def test_setup_without_initial_snapshot_waits_for_retry(hass, provider):
    """Even a first-refresh helper returning without data cannot start the platforms."""
    entry = _entry()
    entry.add_to_hass(hass)
    with (
        patch(INIT_MODULE, return_value=provider),
        patch.object(DataUpdateCoordinator, "async_config_entry_first_refresh"),
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert not er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)


async def test_bad_later_live_refresh_keeps_entities_and_last_snapshot(hass, kombine_live):
    """An outage marks entities unavailable without deleting them or clearing data."""
    entry, provider, replies, _ = kombine_live
    entry.add_to_hass(hass)
    with patch(INIT_MODULE, return_value=provider):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    coordinator = entry.runtime_data.coordinator
    snapshot = coordinator.data
    status_id = _entity_id(hass, entry, "testvej_1_tok-wash-1_status")
    assert hass.states.get(status_id).state != STATE_UNAVAILABLE

    replies.extend([FakeResponse("", status=503)] * 3)
    with patch("custom_components.laundry_hub.providers.kombine_flex.sleep"):
        await coordinator.async_refresh()
    assert coordinator.data is snapshot
    assert coordinator.last_update_success is False
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(status_id).state == STATE_UNAVAILABLE
    assert _entity_id(hass, entry, "testvej_1_tok-wash-1_status") == status_id
    assert not replies

    await coordinator.async_refresh()
    assert coordinator.last_update_success is True
    assert hass.states.get(status_id).state != STATE_UNAVAILABLE


async def test_next_booking_sensor_publishes_bounded_personal_history(hass: HomeAssistant) -> None:
    """Price and daily period remain available without an upcoming booking."""
    statement = load_json("kombine/statement5.json")
    statement["Receipts"][0]["Lines"] *= 31
    provider = KombineFlexProvider(
        {"session": "fixture-session"},
        session=kombine_session(**{"User/Statement5": statement}),
    )
    entry = _entry(**{CONF_VENUES: ["testvej_1"]})
    entry.add_to_hass(hass)
    with patch(INIT_MODULE, return_value=provider):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    state = hass.states.get(_entity_id(hass, entry, "testvej_1_next_booking"))
    assert state is not None and state.state == "unknown"
    attrs = state.attributes
    assert attrs["history_prices"] and attrs["history_truncated"]
    assert len(attrs["history"]) == 30
    assert next(run for run in attrs["history"] if run["price"] is not None) == {
        "machine": "Vaskemaskine 1",
        "machine_id": "tok-wash-1",
        "kind": "washer",
        "started": "2026-11-29T18:08:00+01:00",
        "finished": None,
        "duration_min": None,
        "price": 12.0,
        "currency": "DKK",
        "programme": "Program 1, Wool, 30°C",
    }
    assert attrs["history_periods"] == [
        {"period_label": "2026-11-29", "period_total": 12.0, "currency": "DKK"},
    ]


async def test_book_service_returns_reservation(
    hass: HomeAssistant, provider: FakeProvider
) -> None:
    """The book service forwards ids and returns the booking."""
    await _setup(hass, provider)
    response = await hass.services.async_call(
        DOMAIN,
        "book",
        {"machine_id": "tumbler_1", "venue_id": "nordre_alle_12", "duration": 90},
        blocking=True,
        return_response=True,
    )
    assert response["reservation_id"] == "b-new"
    assert response["machine_id"] == "tumbler_1"
    assert provider.booked[0][0] == "tumbler_1"
    assert provider.booked[0][1]["duration"] == timedelta(minutes=90)


async def test_book_service_unknown_machine(hass: HomeAssistant, provider: FakeProvider) -> None:
    """Booking a machine no account knows is a Home Assistant error."""
    await _setup(hass, provider)
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            DOMAIN, "book", {"machine_id": "ghost"}, blocking=True, return_response=True
        )


async def test_cancel_service(hass: HomeAssistant, provider: FakeProvider) -> None:
    """The cancel service passes the reservation id through."""
    await _setup(hass, provider)
    await hass.services.async_call(DOMAIN, "cancel", {"reservation_id": "b-1"}, blocking=True)
    assert provider.cancelled == ["b-1"]


async def test_calendar_lists_bookings(hass: HomeAssistant, provider: FakeProvider) -> None:
    """The venue calendar exposes the reservations."""
    entry = await _setup(hass, provider)
    start = dt_util.utcnow() - timedelta(hours=1)
    end = dt_util.utcnow() + timedelta(hours=4)
    calendar_id = _entity_id(hass, entry, "nordre_alle_12_calendar")
    events = await hass.services.async_call(
        "calendar",
        "get_events",
        {
            "entity_id": calendar_id,
            "start_date_time": start.isoformat(),
            "end_date_time": end.isoformat(),
        },
        blocking=True,
        return_response=True,
    )
    assert len(events[calendar_id]["events"]) == 1
    assert events[calendar_id]["events"][0]["summary"].startswith("Vask 1")


async def test_state_change_event_is_fired(hass: HomeAssistant, provider: FakeProvider) -> None:
    """A machine going from running to finished fires the integration event."""
    entry = await _setup(hass, provider)
    events: list[dict] = []
    hass.bus.async_listen(EVENT_STATE_CHANGED, lambda event: events.append(event.data))

    snapshot = provider.snapshot
    from dataclasses import replace

    finished = tuple(
        replace(machine, state=MachineState.FINISHED, remaining=None)
        if machine.id == "vask_1"
        else machine
        for machine in snapshot.machines
    )
    provider.snapshot = replace(snapshot, machines=finished)

    await hass.services.async_call(DOMAIN, "refresh", {"entry_id": entry.entry_id}, blocking=True)
    await hass.async_block_till_done()

    assert any(
        event["machine_id"] == "vask_1"
        and event["previous"] == MachineState.RUNNING.value
        and event["state"] == MachineState.FINISHED.value
        for event in events
    )


async def test_buttons_and_unique_ids(hass: HomeAssistant, provider: FakeProvider) -> None:
    """Buttons exist for bookable machines and unique ids are stable."""
    entry = await _setup(hass, provider)
    registry = er.async_get(hass)
    unique_ids = {
        entry_.unique_id
        for entry_ in registry.entities.values()
        if entry_.config_entry_id == entry.entry_id
    }
    assert f"{entry.entry_id}_nordre_alle_12_vask_1_book" in unique_ids
    assert f"{entry.entry_id}_nordre_alle_12_refresh" in unique_ids
    assert f"{entry.entry_id}_nordre_alle_12_cancel_next_booking" in unique_ids
    assert f"{entry.entry_id}_nordre_alle_12_calendar" in unique_ids


async def test_slots_service_validation_and_response(
    hass: HomeAssistant, provider: FakeProvider
) -> None:
    entry = await _setup(hass, provider)
    result = {
        "machine_id": "tumbler_1",
        "machine_name": "Tumbler",
        "from": "2026-11-30",
        "to": "2028-01-04",
        "slots": [],
    }

    async def slots(machine_id, start_date, days, *, venue_id):
        assert (machine_id, start_date, days, venue_id) == (
            "tumbler_1",
            date(2026, 12, 15),
            1,
            "nordre_alle_12",
        )
        return result

    provider.async_slots = slots
    payload = {
        "machine_id": "tumbler_1",
        "venue_id": "nordre_alle_12",
        "entry_id": entry.entry_id,
        "date": "2026-12-15",
    }
    assert (
        await hass.services.async_call(
            DOMAIN, "slots", payload, blocking=True, return_response=True
        )
        == result
    )
    for invalid in ({"days": 0}, {"days": 15}, {"days": 1.5}, {"date": "not a date"}):
        with pytest.raises(vol.Invalid):
            await hass.services.async_call(
                DOMAIN, "slots", {**payload, **invalid}, blocking=True, return_response=True
            )


async def test_slots_service_reports_unsupported_provider(
    hass: HomeAssistant, provider: FakeProvider
) -> None:
    await _setup(hass, provider)
    with pytest.raises(HomeAssistantError, match="does not support browsing slots"):
        await hass.services.async_call(
            DOMAIN,
            "slots",
            {"machine_id": "tumbler_1", "date": "2026-12-15"},
            blocking=True,
            return_response=True,
        )


async def test_quota_sensor_publishes_calendar_window_by_category(hass: HomeAssistant) -> None:
    calendar = load_json("kombine/calendar4.json")
    calendar["Calendars"][0].update(From="2026-12-01T00:00:00", To="2028-01-03T00:00:00")
    provider = KombineFlexProvider(
        CREDENTIALS,
        session=kombine_session(
            **{
                "Location/Calendar4": calendar,
            }
        ),
    )
    await _setup(hass, provider, **{CONF_VENUES: ["testvej_1"]})
    quotas = {
        state.attributes["calendar_id"]: state.attributes["booking_window"]
        for state in hass.states.async_all()
        if "calendar_id" in state.attributes
    }
    assert quotas == {
        1: {"from": "2026-12-01", "to": "2028-01-03"},
        2: {"from": "2026-11-30", "to": "2028-01-04"},
    }
