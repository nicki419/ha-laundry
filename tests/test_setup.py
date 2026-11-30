"""Setup, entity and service tests against a real Home Assistant instance."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import pytest
from fake_provider import FakeProvider
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.laundry_hub.const import (
    CONF_CREDENTIALS,
    CONF_PROVIDER,
    CONF_VENUES,
    DOMAIN,
    EVENT_STATE_CHANGED,
)
from custom_components.laundry_hub.provider import LaundryAuthError, MachineState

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

    for service in ("book", "cancel", "refresh"):
        assert hass.services.has_service(DOMAIN, service)

    states = {state.entity_id for state in hass.states.async_all()}
    assert "sensor.nordre_alle_12_balance" in states
    assert "sensor.nordre_alle_12_vask_1_status" in states
    assert "sensor.nordre_alle_12_vask_1_remaining_time" in states
    assert "binary_sensor.nordre_alle_12_vask_1_in_use" in states
    assert "calendar.nordre_alle_12_bookings" in states

    balance = hass.states.get("sensor.nordre_alle_12_balance")
    assert balance.state == "125.5"
    assert balance.attributes["venue_id"] == "nordre_alle_12"
    assert balance.attributes["entry_id"] == entry.entry_id

    status = hass.states.get("sensor.nordre_alle_12_vask_1_status")
    assert status.state == MachineState.RUNNING.value
    assert status.attributes["machine_id"] == "vask_1"
    assert status.attributes["kind"] == "washer"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert provider.closed == 1
    assert not hass.services.has_service(DOMAIN, "book")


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
    states = {state.entity_id for state in hass.states.async_all()}
    assert not any(
        entity.startswith(("sensor.nordre", "button.nordre", "calendar.nordre"))
        for entity in states
    )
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
    await _setup(hass, provider)
    start = dt_util.utcnow() - timedelta(hours=1)
    end = dt_util.utcnow() + timedelta(hours=4)
    events = await hass.services.async_call(
        "calendar",
        "get_events",
        {
            "entity_id": "calendar.nordre_alle_12_bookings",
            "start_date_time": start.isoformat(),
            "end_date_time": end.isoformat(),
        },
        blocking=True,
        return_response=True,
    )
    assert len(events["calendar.nordre_alle_12_bookings"]["events"]) == 1
    assert events["calendar.nordre_alle_12_bookings"]["events"][0]["summary"].startswith("Vask 1")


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
