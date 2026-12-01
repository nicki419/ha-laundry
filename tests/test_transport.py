"""Tests for the paced, retrying HTTP transport.

The clock and the sleep function are injected, so these tests are instantaneous
and deterministic: every delay the transport *would* wait is recorded instead of
being slept through.
"""

from __future__ import annotations

import asyncio
import email.utils
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from support import FakeResponse, kombine_session, rco_session

from custom_components.laundry_hub.provider import (
    LaundryAuthError,
    LaundryConnectionError,
    LaundryRateLimitedError,
)
from custom_components.laundry_hub.providers.kombine_flex import KombineFlexProvider
from custom_components.laundry_hub.providers.payperwash_portal import PortalClient
from custom_components.laundry_hub.providers.rco_vision import RcoVisionProvider
from custom_components.laundry_hub.transport import (
    HttpTransport,
    TransportSettings,
    jittered,
    pacer_for,
    parse_retry_after,
    poll_jitter,
    reset_pacers,
    settings_from,
)

RCO_CONFIG = {
    "base_url": "https://laundry.example.com",
    "username": "nick",
    "password": "secret",
    "timezone": "Europe/Copenhagen",
}


class Clock:
    """A manually advanced monotonic clock that records sleeps."""

    def __init__(self) -> None:
        """Start at an arbitrary non-zero instant."""
        self.now = 1_000.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        """Return the current fake time."""
        return self.now

    async def sleep(self, delay: float) -> None:
        """Record the delay and advance time by it."""
        self.sleeps.append(delay)
        self.now += delay


@dataclass
class ScriptedSession:
    """Return queued (status, body, headers) replies and record the calls."""

    replies: list[tuple[int, Any, dict[str, str]]] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)
    raise_on_call: Exception | None = None

    async def _reply(self, method: str, url: str, **kwargs: Any) -> Any:
        """Pop the next scripted reply."""
        self.calls.append({"method": method, "url": url, **kwargs})
        if self.raise_on_call is not None:
            raise self.raise_on_call
        status, body, headers = self.replies.pop(0)
        return FakeResponse(body, status=status, headers=headers)

    async def get(self, url: str, **kwargs: Any) -> Any:
        """Answer a GET."""
        return await self._reply("GET", url, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> Any:
        """Answer a POST."""
        return await self._reply("POST", url, **kwargs)


def _settings(**overrides: Any) -> TransportSettings:
    """Return fast, deterministic settings with a single-token bucket."""
    base: dict[str, Any] = {
        "requests_per_minute": 60,
        "burst": 1,
        "max_retries": 1,
        "request_timeout": 5.0,
        "retry_jitter": 0.0,
    }
    base.update(overrides)
    return TransportSettings(**base)


def _transport(
    session: Any, clock: Clock, key: str = "transport-test", **overrides: Any
) -> HttpTransport:
    """Build a transport wired to the fake clock."""
    reset_pacers()
    return HttpTransport(
        session,
        key=key,
        settings=_settings(**overrides),
        clock=clock.monotonic,
        sleep=clock.sleep,
        rand=lambda: 0.5,
    )


# -- Retry-After parsing --------------------------------------------------
@pytest.mark.parametrize(
    ("value", "expected"),
    [("120", 120.0), (" 0 ", 0.0), ("1.5", 1.5), (None, None), ("", None), ("soon", None)],
)
def test_retry_after_delta_seconds(value, expected) -> None:
    """Plain seconds are parsed, garbage is ignored."""
    assert parse_retry_after(value) == expected


def test_retry_after_http_date() -> None:
    """An HTTP-date is converted into a delay relative to now."""
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    header = email.utils.format_datetime(now + timedelta(seconds=90), usegmt=True)
    assert parse_retry_after(header, now=now) == pytest.approx(90, abs=1)


def test_retry_after_in_the_past_is_zero() -> None:
    """A stale HTTP-date never produces a negative delay."""
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    header = email.utils.format_datetime(now - timedelta(minutes=5), usegmt=True)
    assert parse_retry_after(header, now=now) == 0


# -- backoff maths --------------------------------------------------------
def test_backoff_is_exponential_and_capped() -> None:
    """2s, 4s, 8s … capped at the configured ceiling."""
    transport = _transport(ScriptedSession(), Clock())
    assert transport.backoff_delay(0) == 2.0
    assert transport.backoff_delay(1) == 4.0
    assert transport.backoff_delay(2) == 8.0
    assert transport.backoff_delay(20) == 60.0


def test_backoff_never_below_the_floor() -> None:
    """A zero Retry-After still cannot cause an immediate retry."""
    transport = _transport(ScriptedSession(), Clock())
    assert transport.backoff_delay(0, retry_after=0) == 1.0


def test_backoff_honours_retry_after_and_caps_it() -> None:
    """Retry-After wins over the exponential schedule, up to its own cap."""
    transport = _transport(ScriptedSession(), Clock())
    assert transport.backoff_delay(0, retry_after=90) == 90.0
    assert transport.backoff_delay(0, retry_after=10_000) == 900.0


def test_jitter_stays_inside_the_band() -> None:
    """Jitter spreads an interval by ±fraction and never below one second."""
    samples = [jittered(120, 0.1) for _ in range(200)]
    assert min(samples) >= 108
    assert max(samples) <= 132
    assert jittered(120, 0, lambda: 0.0) == 120


def test_jitter_is_off_inside_the_band_edges() -> None:
    """rand=0 and rand=1 hit the exact lower and upper edges."""
    assert jittered(100, 0.1, lambda: 0.0) == pytest.approx(90)
    assert jittered(100, 0.1, lambda: 1.0) == pytest.approx(110)


# -- retry paths ----------------------------------------------------------
async def test_429_waits_for_retry_after_then_succeeds(caplog) -> None:
    """A Retry-After header is honoured before the retry, and logged at warn."""
    clock = Clock()
    session = ScriptedSession([(429, "slow down", {"Retry-After": "30"}), (200, "ok", {})])
    transport = _transport(session, clock, max_retries=1)

    response = await transport.async_request("GET", "https://api.example.com/x")

    assert response.status == 200
    assert len(session.calls) == 2
    assert clock.sleeps == [pytest.approx(30.0)]
    assert any(record.levelname == "WARNING" for record in caplog.records)


async def test_429_exhausts_retries_and_raises_rate_limited() -> None:
    """Without retries left, the caller gets a rate-limit error carrying Retry-After."""
    clock = Clock()
    session = ScriptedSession([(429, "nope", {"Retry-After": "45"})])
    transport = _transport(session, clock, max_retries=0)

    with pytest.raises(LaundryRateLimitedError) as err:
        await transport.async_request("GET", "https://api.example.com/x")

    assert err.value.status == 429
    assert err.value.retry_after == 45
    assert isinstance(err.value, LaundryConnectionError)
    assert len(session.calls) == 1
    assert not clock.sleeps
    # The bucket is parked, so nothing else leaves the process immediately.
    assert transport.pacer.cooldown_remaining == pytest.approx(45)


async def test_403_is_treated_as_a_block() -> None:
    """A WAF/bot 403 is a rate-limit signal, not a credential problem."""
    clock = Clock()
    session = ScriptedSession([(403, "blocked", {})])
    transport = _transport(session, clock, max_retries=0)

    with pytest.raises(LaundryRateLimitedError) as err:
        await transport.async_request("GET", "https://api.example.com/x")

    assert err.value.status == 403
    assert transport.pacer.cooldown_remaining >= 1.0


async def test_503_is_retried_when_opted_in(caplog) -> None:
    """With server-error retries enabled, transient 5xx answers are retried."""
    clock = Clock()
    session = ScriptedSession([(503, "", {}), (503, "", {})])
    transport = _transport(session, clock, max_retries=1, retry_server_errors=True)

    with pytest.raises(LaundryConnectionError) as err:
        await transport.async_request("GET", "https://api.example.com/x")

    assert not isinstance(err.value, LaundryRateLimitedError)
    assert len(session.calls) == 2
    assert clock.sleeps and min(clock.sleeps) >= 1.0
    assert any(record.levelname == "WARNING" for record in caplog.records)


async def test_503_is_not_replayed_by_default(caplog) -> None:
    """A 5xx is surfaced, not re-sent: the request may be a one-shot mutation."""
    clock = Clock()
    session = ScriptedSession([(503, "", {})])
    transport = _transport(session, clock, max_retries=2)

    response = await transport.async_request("POST", "https://api.example.com/x")

    assert response.status == 503
    assert len(session.calls) == 1
    assert not clock.sleeps
    assert any(record.levelname == "WARNING" for record in caplog.records)
    # The bucket is still parked, so the next request cannot hammer the server.
    assert transport.pacer.cooldown_remaining >= 1.0


async def test_429_is_still_retried_without_server_error_replays(caplog) -> None:
    """A rate-limit answer is safe to retry even when 5xx replays are off."""
    clock = Clock()
    session = ScriptedSession([(429, "", {"Retry-After": "2"}), (200, "ok", {})])
    transport = _transport(session, clock, max_retries=2)

    response = await transport.async_request("POST", "https://api.example.com/x")

    assert response.status == 200
    assert len(session.calls) == 2
    assert clock.sleeps == [pytest.approx(2.0)]


async def test_network_failure_is_wrapped() -> None:
    """A raise from the session becomes a provider-level connection error."""
    session = ScriptedSession(raise_on_call=OSError("connection refused"))
    transport = _transport(session, Clock())

    with pytest.raises(LaundryConnectionError):
        await transport.async_request("GET", "https://api.example.com/x")


async def test_timeout_is_passed_to_the_session() -> None:
    """Every request carries the configured timeout."""
    session = ScriptedSession([(200, "ok", {})])
    transport = _transport(session, Clock(), request_timeout=7.0)
    await transport.async_request("GET", "https://api.example.com/x")
    assert session.calls[0]["timeout"] == 7.0


# -- pacing ---------------------------------------------------------------
async def test_pacing_spaces_requests_at_the_configured_rate() -> None:
    """A one-token bucket at 60 req/min puts two seconds between three calls."""
    clock = Clock()
    session = ScriptedSession([(200, "ok", {}) for _ in range(3)])
    transport = _transport(session, clock, requests_per_minute=60, burst=1)

    for _ in range(3):
        await transport.async_request("GET", "https://api.example.com/x")

    assert clock.sleeps == [pytest.approx(1.0)] * 2


async def test_burst_allows_a_snapshot_without_waiting() -> None:
    """A cold bucket carries a burst, so one poll does not crawl."""
    clock = Clock()
    session = ScriptedSession([(200, "ok", {}) for _ in range(5)])
    transport = _transport(session, clock, requests_per_minute=30, burst=5)

    for _ in range(5):
        await transport.async_request("GET", "https://api.example.com/x")

    assert clock.sleeps == []


async def test_pacing_can_be_disabled() -> None:
    """Pacing off means the bucket never waits (tests and local debugging)."""
    clock = Clock()
    pacer = pacer_for(
        "disabled", _settings(pacing=False, burst=1), clock=clock.monotonic, sleep=clock.sleep
    )
    for _ in range(10):
        await pacer.acquire()
    assert pacer.pacing is False
    assert clock.sleeps == []


def test_pacers_are_shared_per_host_and_only_tighten() -> None:
    """Two entries on one host share a bucket; a stricter budget wins."""
    reset_pacers()
    first = pacer_for("shared", _settings(requests_per_minute=60, burst=10))
    second = pacer_for("shared", _settings(requests_per_minute=20, burst=5, max_concurrency=1))
    assert first is second
    assert second.requests_per_minute == 20
    assert second.burst == 5
    assert second.max_concurrency == 1


async def test_concurrency_is_bounded_per_host() -> None:
    """No more than ``max_concurrency`` requests are in flight at once."""
    reset_pacers()

    class TrackingSession:
        """Count overlapping requests."""

        def __init__(self) -> None:
            self.active = 0
            self.peak = 0

        async def get(self, url: str, **kwargs: Any) -> Any:
            self.active += 1
            self.peak = max(self.peak, self.active)
            try:
                await asyncio.sleep(0.01)
                return FakeResponse("ok", status=200)
            finally:
                self.active -= 1

    session = TrackingSession()
    settings = _settings(pacing=False, max_concurrency=2)
    transport = HttpTransport(session, key="concurrency", settings=settings)

    await asyncio.gather(
        *(transport.async_request("GET", "https://api.example.com/x") for _ in range(6))
    )

    assert session.peak == 2


# -- settings -------------------------------------------------------------
def test_settings_from_options_are_clamped(monkeypatch) -> None:
    """Options are bounded, and an environment override wins over the option."""
    monkeypatch.delenv("LAUNDRY_HUB_REQUESTS_PER_MINUTE", raising=False)
    settings = settings_from({"requests_per_minute": 10_000, "request_timeout": 0})
    assert settings.requests_per_minute == 600
    assert settings.request_timeout == 5

    monkeypatch.setenv("LAUNDRY_HUB_REQUESTS_PER_MINUTE", "12")
    assert settings_from({"requests_per_minute": 90}).requests_per_minute == 12


def test_poll_jitter_environment_wins_and_is_clamped(monkeypatch) -> None:
    """The operator's jitter override beats the entry value and stays in range."""
    monkeypatch.delenv("LAUNDRY_HUB_POLL_JITTER", raising=False)
    assert poll_jitter({"poll_jitter": 0.2}) == 0.2
    assert poll_jitter({"poll_jitter": 9.0}) == 0.5

    monkeypatch.setenv("LAUNDRY_HUB_POLL_JITTER", "0.05")
    assert poll_jitter({"poll_jitter": 0.2}) == 0.05
    assert poll_jitter(None) == 0.05

    monkeypatch.setenv("LAUNDRY_HUB_POLL_JITTER", "99")
    assert poll_jitter({"poll_jitter": 0.2}) == 0.5


# -- provider integration -------------------------------------------------
async def test_rco_maps_http_429_to_rate_limited() -> None:
    """The RCO provider surfaces a 429 as a rate-limit error, not a parse error."""
    session = rco_session()
    provider = RcoVisionProvider(RCO_CONFIG, session=session)
    await provider.async_connect()
    session.status = 429

    with pytest.raises(LaundryRateLimitedError):
        await provider.async_fetch_snapshot()


async def test_kombine_maps_http_403_to_rate_limited() -> None:
    """The Kombine provider treats a 403 block page as a rate limit."""
    session = kombine_session()
    provider = KombineFlexProvider(
        {"base_url": "https://back-nortec.datpro2.dk", "username": "nick", "password": "secret"},
        session=session,
    )
    await provider.async_connect()
    session.status = 403

    with pytest.raises(LaundryRateLimitedError):
        await provider.async_fetch_snapshot()


# -- payperwash portal integration ----------------------------------------
def test_portal_traffic_uses_the_shared_host_bucket() -> None:
    """The WebForms portal is paced by the same per-host bucket, not its own."""
    reset_pacers()
    client = PortalClient(ScriptedSession([]), "https://payperwash.example/PPW0160/")

    assert client.transport.pacer is pacer_for("payperwash.example", client.transport.settings)


async def test_portal_429_backs_off_and_reports_rate_limited() -> None:
    """A portal 429 is retried with backoff, then surfaced as a rate limit."""
    clock = Clock()
    session = ScriptedSession([(429, "", {}), (429, "", {})])
    client = PortalClient(
        session, "https://payperwash.example/PPW0160/", settings=_settings(max_retries=1)
    )
    reset_pacers()
    client.transport = HttpTransport(
        session,
        key="payperwash.example",
        settings=_settings(max_retries=1),
        clock=clock.monotonic,
        sleep=clock.sleep,
        rand=lambda: 0.5,
    )

    with pytest.raises(LaundryRateLimitedError):
        await client._request("https://payperwash.example/PPW0160/Portal.aspx", "Portal.aspx")

    assert len(session.calls) == 2
    assert clock.sleeps and min(clock.sleeps) >= 1.0


async def test_portal_403_stays_an_auth_error() -> None:
    """The portal uses 403 for an expired session, so it must not look like a block."""
    session = ScriptedSession([(403, "", {})])
    client = PortalClient(session, "https://payperwash.example/PPW0160/", settings=_settings())

    with pytest.raises(LaundryAuthError):
        await client._request(
            "https://payperwash.example/PPW0160/BookingMain.aspx", "BookingMain.aspx"
        )

    assert len(session.calls) == 1
