"""Poll scheduling: configurable interval, jitter, start-up stagger, backoff."""

from __future__ import annotations

import logging
from datetime import timedelta

import pytest
from fake_provider import FakeProvider
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.laundry_hub import coordinator as coordinator_module
from custom_components.laundry_hub.calendar_feed import CalendarFeed
from custom_components.laundry_hub.const import (
    CONF_PROVIDER,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)
from custom_components.laundry_hub.coordinator import (
    LaundryHubCoordinator,
    reset_startup_stagger,
    scan_interval_seconds,
)
from custom_components.laundry_hub.provider import (
    LaundryAuthError,
    LaundryRateLimitedError,
)


def _entry(**options) -> MockConfigEntry:
    """Return a config entry carrying the given options."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Home laundry",
        data={CONF_PROVIDER: "rco_vision"},
        options=options,
        unique_id="polling",
    )


def _coordinator(hass: HomeAssistant, provider: FakeProvider, **options) -> LaundryHubCoordinator:
    """Build a coordinator without going through full entry setup."""
    entry = _entry(**options)
    entry.add_to_hass(hass)
    feed = CalendarFeed(hass, entry.entry_id)
    return LaundryHubCoordinator(hass, entry, provider, feed)


class ReloginRateLimitedProvider(FakeProvider):
    """Expire the session once, then answer the retry with a 429."""

    def __init__(self) -> None:
        """Start with no attempts recorded."""
        super().__init__({})
        self.fetches = 0

    async def async_fetch_snapshot(self):
        """Fail differently on the first and second attempt."""
        self.fetches += 1
        if self.fetches == 1:
            raise LaundryAuthError("session expired")
        raise LaundryRateLimitedError("slow down", status=429, retry_after=180)


@pytest.fixture
def provider() -> FakeProvider:
    """Return a fake provider that never touches the network."""
    return FakeProvider({})


@pytest.fixture
def no_jitter(monkeypatch):
    """Make jitter a no-op so interval assertions are exact."""
    monkeypatch.setattr(coordinator_module, "jittered", lambda seconds, fraction, *a, **k: seconds)


# -- configuration --------------------------------------------------------
def test_scan_interval_defaults_and_clamps() -> None:
    """The interval is bounded: never below 30s, never above an hour."""
    assert scan_interval_seconds({}) == DEFAULT_SCAN_INTERVAL
    assert scan_interval_seconds({CONF_SCAN_INTERVAL: 5}) == MIN_SCAN_INTERVAL
    assert scan_interval_seconds({CONF_SCAN_INTERVAL: 10**9}) == MAX_SCAN_INTERVAL
    assert scan_interval_seconds({CONF_SCAN_INTERVAL: "garbage"}) == DEFAULT_SCAN_INTERVAL


def test_scan_interval_environment_override(monkeypatch) -> None:
    """An operator can throttle the whole installation, beating every option."""
    monkeypatch.setenv("LAUNDRY_HUB_SCAN_INTERVAL", "300")
    assert scan_interval_seconds({}) == 300
    # The installation-wide override wins over a per-entry option, so a single
    # environment variable can slow every account down during an incident.
    assert scan_interval_seconds({CONF_SCAN_INTERVAL: 90}) == 300
    # A blank/garbage override falls back to the entry option.
    monkeypatch.setenv("LAUNDRY_HUB_SCAN_INTERVAL", " ")
    assert scan_interval_seconds({CONF_SCAN_INTERVAL: 90}) == 90


def test_defaults_are_conservative() -> None:
    """Shipping defaults keep a full rco poll under the assumed 60 req/min."""
    assert DEFAULT_SCAN_INTERVAL >= 120
    assert MIN_SCAN_INTERVAL >= 30


# -- scheduling -----------------------------------------------------------
async def test_startup_stagger_separates_entries(
    hass: HomeAssistant, provider: FakeProvider, no_jitter
) -> None:
    """Two entries in one process do not schedule their first poll together."""
    reset_startup_stagger()
    first = _coordinator(hass, provider, **{CONF_SCAN_INTERVAL: 120})
    second = _coordinator(hass, provider, **{CONF_SCAN_INTERVAL: 120})

    await first.async_refresh()
    await second.async_refresh()

    assert first.update_interval == timedelta(seconds=120)
    assert second.update_interval == timedelta(seconds=126)


async def test_successful_poll_returns_to_the_configured_interval(
    hass: HomeAssistant, provider: FakeProvider, no_jitter
) -> None:
    """After a refresh the next poll is scheduled at the configured interval."""
    coordinator = _coordinator(hass, provider, **{CONF_SCAN_INTERVAL: 300})
    await coordinator.async_refresh()
    assert coordinator.last_update_success is True
    assert coordinator.update_interval == timedelta(seconds=300)


async def test_jitter_keeps_each_poll_inside_the_band(
    hass: HomeAssistant, provider: FakeProvider
) -> None:
    """Jitter is applied per poll but stays within ±10% of the interval."""
    coordinator = _coordinator(hass, provider, **{CONF_SCAN_INTERVAL: 600})
    await coordinator.async_refresh()
    seconds = coordinator.update_interval.total_seconds()
    assert 540 <= seconds <= 660


# -- rate limits ----------------------------------------------------------
async def test_rate_limit_backs_off_for_retry_after(
    hass: HomeAssistant, provider: FakeProvider, no_jitter, caplog
) -> None:
    """A 429 with Retry-After stretches the interval and logs at warn level."""
    coordinator = _coordinator(hass, provider, **{CONF_SCAN_INTERVAL: 120})
    provider.fail_fetch = LaundryRateLimitedError("slow down", status=429, retry_after=300)

    with caplog.at_level(logging.WARNING):
        await coordinator.async_refresh()

    assert coordinator.last_update_success is False
    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.update_interval == timedelta(seconds=300)
    assert any(
        record.levelname == "WARNING" and "slow down" in record.getMessage()
        for record in caplog.records
    )


async def test_rate_limit_without_retry_after_doubles_the_interval(
    hass: HomeAssistant, provider: FakeProvider, no_jitter
) -> None:
    """With no server hint the coordinator at least doubles the interval."""
    coordinator = _coordinator(hass, provider, **{CONF_SCAN_INTERVAL: 120})
    provider.fail_fetch = LaundryRateLimitedError("blocked", status=403)

    await coordinator.async_refresh()
    assert coordinator.update_interval == timedelta(seconds=240)


async def test_rate_limit_backoff_is_capped(
    hass: HomeAssistant, provider: FakeProvider, no_jitter
) -> None:
    """A vendor cannot park the integration for longer than an hour."""
    coordinator = _coordinator(hass, provider, **{CONF_SCAN_INTERVAL: 120})
    provider.fail_fetch = LaundryRateLimitedError("gone", status=429, retry_after=86_400)

    await coordinator.async_refresh()
    assert coordinator.update_interval == timedelta(seconds=MAX_SCAN_INTERVAL)


async def test_poll_recovers_after_rate_limit(
    hass: HomeAssistant, provider: FakeProvider, no_jitter
) -> None:
    """Once the vendor answers again the interval returns to normal."""
    coordinator = _coordinator(hass, provider, **{CONF_SCAN_INTERVAL: 120})
    provider.fail_fetch = LaundryRateLimitedError("slow", status=429, retry_after=600)
    await coordinator.async_refresh()
    assert coordinator.update_interval == timedelta(seconds=600)

    provider.fail_fetch = None
    await coordinator.async_refresh()
    assert coordinator.last_update_success is True
    assert coordinator.update_interval == timedelta(seconds=120)


async def test_rate_limit_during_relogin_is_not_an_auth_failure(
    hass: HomeAssistant, provider: FakeProvider, no_jitter
) -> None:
    """A 429 on the retry after an expired session is a backoff, not a reauth."""
    flaky = ReloginRateLimitedProvider()
    coordinator = _coordinator(hass, flaky, **{CONF_SCAN_INTERVAL: 120})

    await coordinator.async_refresh()

    assert flaky.connected == 1  # the transparent re-login happened
    assert coordinator.last_update_success is False
    assert not isinstance(coordinator.last_exception, LaundryAuthError)
    assert coordinator.update_interval == timedelta(seconds=180)
