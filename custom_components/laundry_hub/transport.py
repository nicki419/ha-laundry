"""HTTP transport shared by every provider: pacing, retries and backoff.

Two vendor APIs, two very different request shapes, one problem: neither vendor
publishes a rate limit, and a Home Assistant installation is a process that can
poll many accounts from a single IP for months. This module is the single place
that decides *when* a request may leave the process:

* **Pacing** -- a token bucket per upstream host (process-wide, so two config
  entries pointing at the same host share one budget). ``requests_per_minute``
  is the sustained ceiling; ``burst`` is what may go out back-to-back before the
  bucket is empty. An empty bucket waits instead of failing.
* **Backoff** -- HTTP 429 and a 403 block page raise
  :class:`~custom_components.laundry_hub.provider.base.LaundryRateLimitedError`;
  502/503/504 are retried as transient failures. Both paths use exponential
  backoff with jitter and a cap, honour ``Retry-After`` (seconds or HTTP-date)
  when the server sends it, and impose a minimum delay so a broken upstream can
  never turn a poll loop into a tight loop.
* **Cool-down** -- a rate-limit answer parks the shared bucket for the computed
  delay, so a burst of queued work (a booking that also refreshes the snapshot)
  does not immediately hammer the vendor again.

The module deliberately has **no Home Assistant imports**: providers keep
testing in plain Python, and the token bucket is exercised with a fake clock.

Environment overrides (read when a provider is constructed):

===========================================  =========================
``LAUNDRY_HUB_REQUESTS_PER_MINUTE``          sustained requests/minute
``LAUNDRY_HUB_REQUEST_BURST``                burst size for the bucket
``LAUNDRY_HUB_REQUEST_TIMEOUT``              per-request timeout, seconds
``LAUNDRY_HUB_MAX_RETRIES``                  retries per failed request
``LAUNDRY_HUB_HTTP_PACING``                  ``0``/``off`` disables waiting
===========================================  =========================
"""

from __future__ import annotations

import asyncio
import email.utils
import inspect
import logging
import os
import random
import time
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final
from urllib.parse import urlparse

from .const import (
    CONF_REQUEST_BUDGET,
    CONF_REQUEST_TIMEOUT,
    DEFAULT_MAX_CONCURRENCY,
    DEFAULT_MAX_RETRIES,
    DEFAULT_POLL_JITTER,
    DEFAULT_REQUEST_BUDGET,
    DEFAULT_REQUEST_BURST,
    DEFAULT_REQUEST_TIMEOUT,
    ENV_HTTP_PACING,
    ENV_MAX_CONCURRENCY,
    ENV_MAX_RETRIES,
    ENV_POLL_JITTER,
    ENV_REQUEST_BUDGET,
    ENV_REQUEST_BURST,
    ENV_REQUEST_TIMEOUT,
    ENV_RETRY_SERVER_ERRORS,
    MAX_MAX_CONCURRENCY,
    MAX_MAX_RETRIES,
    MAX_POLL_JITTER,
    MAX_REQUEST_BUDGET,
    MAX_REQUEST_BURST,
    MAX_REQUEST_TIMEOUT,
    MIN_REQUEST_BUDGET,
    MIN_REQUEST_TIMEOUT,
    clamp,
    env_flag,
    env_float,
    env_int,
)
from .provider.base import LaundryConnectionError, LaundryRateLimitedError

_LOGGER = logging.getLogger(__name__)

RETRYABLE_STATUSES: Final = frozenset({502, 503, 504})
"""Transient upstream failures: retried, then surfaced as a connection error."""

BLOCKED_STATUSES: Final = frozenset({403})
"""A 403 from these vendors is a WAF/bot wall, not a credential problem."""

RATE_LIMITED_STATUSES: Final = frozenset({429})
"""Explicit "slow down" answers."""

MIN_RETRY_DELAY: Final = 1.0
"""Floor for any backoff: a failure never causes an immediate retry."""

DEFAULT_BACKOFF_BASE: Final = 2.0
DEFAULT_BACKOFF_CAP: Final = 60.0
DEFAULT_RETRY_AFTER_CAP: Final = 900.0
DEFAULT_RETRY_JITTER: Final = 0.25


@dataclass(frozen=True, slots=True)
class TransportSettings:
    """Everything the transport needs to know about a provider's limits."""

    requests_per_minute: int = DEFAULT_REQUEST_BUDGET
    burst: int = DEFAULT_REQUEST_BURST
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY
    max_retries: int = DEFAULT_MAX_RETRIES
    request_timeout: float = DEFAULT_REQUEST_TIMEOUT
    backoff_base: float = DEFAULT_BACKOFF_BASE
    backoff_cap: float = DEFAULT_BACKOFF_CAP
    retry_after_cap: float = DEFAULT_RETRY_AFTER_CAP
    retry_jitter: float = DEFAULT_RETRY_JITTER
    pacing: bool = True
    retry_server_errors: bool = False
    """Re-send a request after a 5xx.

    Off by default: these vendors answer a booking postback with a plain
    ``4xx``/``5xx`` and a token that is good exactly once, so a replay could
    book twice. 429/403 are retried regardless — the server has told us it did
    not process the request.
    """

    @property
    def rate_per_second(self) -> float:
        """Return the sustained request rate in requests per second."""
        return self.requests_per_minute / 60.0


def settings_from(options: Mapping[str, Any] | None = None) -> TransportSettings:
    """Build settings from entry options, with environment overrides on top.

    Options are the per-entry UI values; the environment is the operator's
    installation-wide override and therefore wins when it is set.
    """
    opts = options or {}
    rpm = int(
        clamp(
            env_int(
                ENV_REQUEST_BUDGET,
                _as_int(opts.get(CONF_REQUEST_BUDGET), DEFAULT_REQUEST_BUDGET),
            ),
            MIN_REQUEST_BUDGET,
            MAX_REQUEST_BUDGET,
        )
    )
    burst = int(
        clamp(
            env_int(ENV_REQUEST_BURST, DEFAULT_REQUEST_BURST),
            1,
            MAX_REQUEST_BURST,
        )
    )
    timeout = float(
        clamp(
            env_float(
                ENV_REQUEST_TIMEOUT,
                _as_float(opts.get(CONF_REQUEST_TIMEOUT), DEFAULT_REQUEST_TIMEOUT),
            ),
            MIN_REQUEST_TIMEOUT,
            MAX_REQUEST_TIMEOUT,
        )
    )
    retries = int(clamp(env_int(ENV_MAX_RETRIES, DEFAULT_MAX_RETRIES), 0, MAX_MAX_RETRIES))
    concurrency = int(
        clamp(
            env_int(ENV_MAX_CONCURRENCY, DEFAULT_MAX_CONCURRENCY),
            1,
            MAX_MAX_CONCURRENCY,
        )
    )
    return TransportSettings(
        requests_per_minute=rpm,
        burst=max(burst, 1),
        max_concurrency=concurrency,
        max_retries=retries,
        request_timeout=timeout,
        pacing=env_flag(ENV_HTTP_PACING, True),
        retry_server_errors=env_flag(ENV_RETRY_SERVER_ERRORS, False),
    )


def poll_jitter(options: Mapping[str, Any] | None = None) -> float:
    """Return the poll-interval jitter fraction (0 = perfectly periodic).

    The environment override wins over the entry option, like every other knob,
    so an operator can widen the spread for the whole installation.
    """
    if os.environ.get(ENV_POLL_JITTER, "").strip():
        return clamp(env_float(ENV_POLL_JITTER, DEFAULT_POLL_JITTER), 0.0, MAX_POLL_JITTER)
    raw = (options or {}).get("poll_jitter")
    if raw is None:
        return DEFAULT_POLL_JITTER
    return clamp(_as_float(raw, DEFAULT_POLL_JITTER), 0.0, MAX_POLL_JITTER)


def jittered(seconds: float, fraction: float, rand: Callable[[], float] = random.random) -> float:
    """Return ``seconds`` spread by ``±fraction`` (never below one second)."""
    if fraction <= 0 or seconds <= 0:
        return max(1.0, seconds)
    spread = seconds * fraction
    return max(1.0, seconds + (rand() * 2.0 - 1.0) * spread)


def parse_retry_after(value: Any, *, now: datetime | None = None) -> float | None:
    """Parse a ``Retry-After`` header (delta-seconds or HTTP-date) into seconds."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        parsed = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    reference = now or datetime.now(UTC)
    return max(0.0, (parsed - reference).total_seconds())


def _as_int(value: Any, default: int) -> int:
    """Coerce an option value to int, falling back to ``default``."""
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float) -> float:
    """Coerce an option value to float, falling back to ``default``."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


class RequestPacer:
    """A token bucket shared by every provider talking to one upstream host."""

    def __init__(
        self,
        *,
        requests_per_minute: int,
        burst: int,
        max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
        pacing: bool = True,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Any] = asyncio.sleep,
    ) -> None:
        """Create a bucket that starts full (a cold start may burst once)."""
        self.requests_per_minute = max(1, int(requests_per_minute))
        self.burst = max(1, int(burst))
        self.max_concurrency = max(1, int(max_concurrency))
        self.pacing = pacing
        self._clock = clock
        self._sleep = sleep
        self._tokens = float(self.burst)
        self._updated = clock()
        self._cooldown_until = 0.0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock: asyncio.Lock | None = None
        self._semaphore: asyncio.Semaphore | None = None

    # -- introspection ----------------------------------------------------
    @property
    def min_interval(self) -> float:
        """Return the steady-state spacing between requests, in seconds."""
        return 60.0 / self.requests_per_minute

    @property
    def cooldown_remaining(self) -> float:
        """Return how long a rate-limit cool-down still has to run."""
        return max(0.0, self._cooldown_until - self._clock())

    # -- budget -----------------------------------------------------------
    def _bind_loop(self) -> None:
        """Reset loop-bound state when the pacer is used from a new event loop."""
        loop = asyncio.get_running_loop()
        if self._loop is loop and self._lock is not None:
            return
        self._loop = loop
        self._lock = asyncio.Lock()
        self._semaphore = asyncio.Semaphore(self.max_concurrency)
        self._tokens = float(self.burst)
        self._updated = self._clock()
        self._cooldown_until = 0.0

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        """Hold one of the host's in-flight request slots."""
        self._bind_loop()
        assert self._semaphore is not None
        async with self._semaphore:
            yield

    def _refill(self, now: float) -> None:
        """Add the tokens earned since the last observation (capped at burst)."""
        elapsed = max(0.0, now - self._updated)
        if elapsed:
            self._tokens = min(self.burst, self._tokens + elapsed * self.requests_per_minute / 60)
            self._updated = now

    def penalize(self, delay: float) -> None:
        """Park the bucket for ``delay`` seconds after a rate-limit answer."""
        self._cooldown_until = max(self._cooldown_until, self._clock() + max(0.0, delay))

    def tighten(
        self, *, requests_per_minute: int, burst: int, max_concurrency: int = MAX_MAX_CONCURRENCY
    ) -> None:
        """Adopt a stricter budget (a second entry for the same host)."""
        self.requests_per_minute = max(1, min(self.requests_per_minute, int(requests_per_minute)))
        self.burst = max(1, min(self.burst, int(burst)))
        self._tokens = min(self._tokens, float(self.burst))
        if max_concurrency < self.max_concurrency:
            self.max_concurrency = max(1, int(max_concurrency))
            self._semaphore = None
            self._loop = None

    async def acquire(self) -> None:
        """Take one token, waiting for the cool-down and the refill as needed."""
        if not self.pacing:
            return
        self._bind_loop()
        assert self._lock is not None
        async with self._lock:
            while True:
                now = self._clock()
                if now < self._cooldown_until:
                    await self._sleep(self._cooldown_until - now)
                    continue
                self._refill(now)
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                missing = 1.0 - self._tokens
                await self._sleep(
                    max(min(missing / (self.requests_per_minute / 60), self.min_interval), 0.01)
                )


_PACERS: dict[str, RequestPacer] = {}


def pacer_for(
    key: str,
    settings: TransportSettings,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Any] = asyncio.sleep,
) -> RequestPacer:
    """Return the process-wide pacer for ``key`` (one bucket per upstream host)."""
    existing = _PACERS.get(key)
    if existing is not None and existing.pacing == settings.pacing:
        # A second entry for the same host may only tighten the budget.
        existing.tighten(
            requests_per_minute=settings.requests_per_minute,
            burst=settings.burst,
            max_concurrency=settings.max_concurrency,
        )
        return existing
    pacer = RequestPacer(
        requests_per_minute=settings.requests_per_minute,
        burst=settings.burst,
        max_concurrency=settings.max_concurrency,
        pacing=settings.pacing,
        clock=clock,
        sleep=sleep,
    )
    _PACERS[key] = pacer
    return pacer


def reset_pacers() -> None:
    """Drop every process-wide bucket (tests, and after a full reload)."""
    _PACERS.clear()


@dataclass(frozen=True, slots=True)
class TransportResponse:
    """A completed HTTP exchange, already drained and decoded as text."""

    status: int
    text: str
    headers: Mapping[str, str]
    url: str = ""
    """The effective URL after any redirect the session followed."""


class HttpTransport:
    """Send HTTP requests for one provider, paced, bounded and retried."""

    def __init__(
        self,
        session: Any,
        *,
        key: str,
        settings: TransportSettings | None = None,
        user_agent: str = "LaundryHub/0.1 (+Home Assistant)",
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Any] = asyncio.sleep,
        rand: Callable[[], float] = random.random,
        pacer: RequestPacer | None = None,
        blocked_statuses: frozenset[int] = BLOCKED_STATUSES,
    ) -> None:
        """Wire a provider session to its shared bucket."""
        self.session = session
        self.key = key
        self.settings = settings or TransportSettings()
        self.user_agent = user_agent
        self._clock = clock
        self._sleep = sleep
        self._rand = rand
        self.pacer = pacer or pacer_for(key, self.settings, clock=clock, sleep=sleep)
        # A page-driven portal uses 403 for "session expired", not for a WAF
        # block, so those callers pass an empty set and map the status themselves.
        self.blocked_statuses = blocked_statuses

    # -- retry math -------------------------------------------------------
    def backoff_delay(self, attempt: int, retry_after: float | None = None) -> float:
        """Return the delay before retry number ``attempt + 1``, in seconds.

        ``Retry-After`` wins when present (honoured, capped at
        ``retry_after_cap``); otherwise the exponential schedule
        ``base * 2**attempt`` is used, capped at ``backoff_cap`` and spread by
        ``retry_jitter`` so several installations do not retry in lockstep.
        """
        if retry_after is not None:
            return min(max(retry_after, MIN_RETRY_DELAY), self.settings.retry_after_cap)
        delay = min(self.settings.backoff_base * (2**attempt), self.settings.backoff_cap)
        spread = delay * self.settings.retry_jitter
        if spread:
            delay += (self._rand() * 2.0 - 1.0) * spread
        return max(MIN_RETRY_DELAY, min(delay, self.settings.backoff_cap))

    # -- request ----------------------------------------------------------
    async def async_request(
        self,
        method: str,
        url: str,
        *,
        data: Any = None,
        headers: Mapping[str, str] | None = None,
        allow_redirects: bool | None = None,
    ) -> TransportResponse:
        """Perform one request, pacing it and retrying rate-limit answers.

        Raises :class:`LaundryRateLimitedError` when the vendor asked us to
        slow down and retries are exhausted, and :class:`LaundryConnectionError`
        for transport failures and other error statuses.
        """
        if self.session is None:
            raise LaundryConnectionError("No HTTP session available")
        attempt = 0
        request_headers = {"User-Agent": self.user_agent, **dict(headers or {})}
        while True:
            await self.pacer.acquire()
            try:
                async with self.pacer.slot():
                    response = await self._send(
                        method,
                        url,
                        data=data,
                        headers=request_headers,
                        allow_redirects=allow_redirects,
                    )
            except TimeoutError as err:
                raise LaundryConnectionError(f"Cannot reach {_host(url)}: timed out") from err
            except Exception as err:
                raise LaundryConnectionError(f"Cannot reach {_host(url)}: {err}") from err

            status = int(getattr(response, "status", 200) or 200)
            response_headers = _header_map(response)
            text = await _read_text(response)

            if status in RATE_LIMITED_STATUSES or status in self.blocked_statuses:
                retry_after = parse_retry_after(response_headers.get("retry-after"))
                delay = self.backoff_delay(attempt, retry_after)
                if attempt >= self.settings.max_retries:
                    self.pacer.penalize(delay)
                    raise LaundryRateLimitedError(
                        f"{_host(url)} answered HTTP {status}; refusing to poll until "
                        f"{delay:.0f}s have passed",
                        status=status,
                        retry_after=retry_after,
                    )
                _LOGGER.warning(
                    "Rate limited by %s (HTTP %s); retrying in %.1fs (attempt %d/%d)",
                    _host(url),
                    status,
                    delay,
                    attempt + 1,
                    self.settings.max_retries,
                )
                self.pacer.penalize(delay)
                attempt += 1
                continue

            if status in RETRYABLE_STATUSES and not self.settings.retry_server_errors:
                # A booking postback token is good exactly once, so replaying a
                # 5xx could book twice. Log, park the bucket briefly so the next
                # poll does not hammer a struggling server, and let the caller
                # map the status.
                self.pacer.penalize(self.backoff_delay(attempt))
                _LOGGER.warning(
                    "%s answered HTTP %s; not retrying (server-error replays are off)",
                    _host(url),
                    status,
                )
                return TransportResponse(
                    status=status,
                    text=text,
                    headers=response_headers,
                    url=str(getattr(response, "url", "") or url),
                )

            if status in RETRYABLE_STATUSES:
                retry_after = parse_retry_after(response_headers.get("retry-after"))
                delay = self.backoff_delay(attempt, retry_after)
                if attempt >= self.settings.max_retries:
                    self.pacer.penalize(delay)
                    raise LaundryConnectionError(
                        f"{_host(url)} is unavailable (HTTP {status}); backing off {delay:.0f}s"
                    )
                _LOGGER.warning(
                    "%s is unavailable (HTTP %s); retrying in %.1fs (attempt %d/%d)",
                    _host(url),
                    status,
                    delay,
                    attempt + 1,
                    self.settings.max_retries,
                )
                self.pacer.penalize(delay)
                attempt += 1
                continue

            return TransportResponse(
                status=status,
                text=text,
                headers=response_headers,
                url=str(getattr(response, "url", "") or url),
            )

    async def _send(
        self,
        method: str,
        url: str,
        *,
        data: Any,
        headers: Mapping[str, str],
        allow_redirects: bool | None = None,
    ) -> Any:
        """Call the injected session with this transport's timeout."""
        kwargs: dict[str, Any] = {
            "headers": dict(headers),
            "timeout": self.settings.request_timeout,
        }
        if allow_redirects is not None:
            kwargs["allow_redirects"] = allow_redirects
        if data is not None:
            kwargs["data"] = data
        sender = getattr(self.session, method.lower(), None)
        if sender is None:
            raise LaundryConnectionError(f"HTTP session cannot send {method} requests")
        return await sender(url, **kwargs)


def _header_map(response: Any) -> dict[str, str]:
    """Return response headers lower-cased, tolerating doubles without any."""
    raw = getattr(response, "headers", None)
    if raw is None:
        return {}
    try:
        return {str(key).lower(): str(value) for key, value in raw.items()}
    except AttributeError:
        return {}


async def _read_text(response: Any) -> str:
    """Return the response body as text, tolerating a body-less response.

    A redirect answer is drained but never parsed, and some test doubles model
    one without a body at all.
    """
    reader = getattr(response, "text", None)
    if reader is None:
        return ""
    if isinstance(reader, str):
        return reader
    value = reader()
    if inspect.isawaitable(value):
        value = await value
    return "" if value is None else str(value)


def _host(url: str) -> str:
    """Return the host of ``url`` for log lines."""
    return urlparse(url).netloc or url
