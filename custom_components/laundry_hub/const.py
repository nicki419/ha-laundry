"""Constants for the Laundry Hub integration."""

from __future__ import annotations

import os
from datetime import timedelta
from typing import Final

DOMAIN: Final = "laundry_hub"
NAME: Final = "Laundry Hub"
VERSION: Final = "0.4.1"

PLATFORMS: Final = ("sensor", "binary_sensor", "button", "calendar")

CONF_PROVIDER: Final = "provider"
CONF_NAME: Final = "name"
CONF_CREDENTIALS: Final = "credentials"
CONF_VENUES: Final = "venues"
CONF_SCAN_INTERVAL: Final = "scan_interval"
CONF_CALENDAR_TOKEN: Final = "calendar_token"
CONF_CURRENCY: Final = "currency"
CONF_NOTIFY_TARGET: Final = "notify_target"
CONF_NOTIFY_ON_FINISH: Final = "notify_on_finish"
CONF_NOTIFY_ON_AVAILABLE: Final = "notify_on_available"
CONF_NOTIFY_ON_BOOKING: Final = "notify_on_booking"
CONF_REQUEST_BUDGET: Final = "requests_per_minute"
CONF_REQUEST_TIMEOUT: Final = "request_timeout"

# Polling defaults. Neither vendor publishes a rate limit (see
# docs/rate-limiting.md), so the defaults assume a conservative 60 requests per
# minute per account (one per second) and keep a full rco snapshot well under it.
DEFAULT_SCAN_INTERVAL: Final = 120
DEFAULT_CURRENCY: Final = "DKK"
MIN_SCAN_INTERVAL: Final = 30
MAX_SCAN_INTERVAL: Final = 3600

DEFAULT_REQUEST_BUDGET: Final = 60
MIN_REQUEST_BUDGET: Final = 1
MAX_REQUEST_BUDGET: Final = 600
DEFAULT_REQUEST_BURST: Final = 20
MAX_REQUEST_BURST: Final = 120
DEFAULT_REQUEST_TIMEOUT: Final = 20
MIN_REQUEST_TIMEOUT: Final = 5
MAX_REQUEST_TIMEOUT: Final = 120
DEFAULT_MAX_CONCURRENCY: Final = 2
MAX_MAX_CONCURRENCY: Final = 8
DEFAULT_MAX_RETRIES: Final = 2
MAX_MAX_RETRIES: Final = 5
DEFAULT_POLL_JITTER: Final = 0.1
MAX_POLL_JITTER: Final = 0.5

# Environment overrides, read once per poll/transport construction. They exist so
# an operator can tighten a whole installation without touching every entry.
ENV_SCAN_INTERVAL: Final = "LAUNDRY_HUB_SCAN_INTERVAL"
ENV_POLL_JITTER: Final = "LAUNDRY_HUB_POLL_JITTER"
ENV_REQUEST_BUDGET: Final = "LAUNDRY_HUB_REQUESTS_PER_MINUTE"
ENV_REQUEST_BURST: Final = "LAUNDRY_HUB_REQUEST_BURST"
ENV_REQUEST_TIMEOUT: Final = "LAUNDRY_HUB_REQUEST_TIMEOUT"
ENV_MAX_CONCURRENCY: Final = "LAUNDRY_HUB_MAX_CONCURRENCY"
ENV_MAX_RETRIES: Final = "LAUNDRY_HUB_MAX_RETRIES"
ENV_HTTP_PACING: Final = "LAUNDRY_HUB_HTTP_PACING"
ENV_RETRY_SERVER_ERRORS: Final = "LAUNDRY_HUB_RETRY_SERVER_ERRORS"

ATTR_PROVIDER: Final = "provider"
ATTR_VENUE_ID: Final = "venue_id"
ATTR_MACHINE_ID: Final = "machine_id"
ATTR_RESERVATION_ID: Final = "reservation_id"
ATTR_BALANCE: Final = "balance"

SERVICE_BOOK: Final = "book"
SERVICE_SLOTS: Final = "slots"
SERVICE_CANCEL: Final = "cancel"
SERVICE_REFRESH: Final = "refresh"

EVENT_STATE_CHANGED: Final = f"{DOMAIN}_machine_state_changed"
EVENT_BOOKING_CREATED: Final = f"{DOMAIN}_booking_created"
EVENT_BOOKING_CANCELLED: Final = f"{DOMAIN}_booking_cancelled"
EVENT_CYCLE_FINISHED: Final = f"{DOMAIN}_cycle_finished"
EVENT_MACHINE_FREE: Final = f"{DOMAIN}_machine_available"

UPDATE_INTERVAL = timedelta(seconds=DEFAULT_SCAN_INTERVAL)


def env_int(name: str, default: int) -> int:
    """Return an environment override as an int, or ``default`` when unset/unusable."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(float(raw.strip()))
    except ValueError:
        return default


def env_float(name: str, default: float) -> float:
    """Return an environment override as a float, or ``default`` when unset/unusable."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


def env_flag(name: str, default: bool) -> bool:
    """Return an environment override as a boolean flag."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in {"0", "off", "false", "no", "disabled"}


def clamp(value: float, minimum: float, maximum: float) -> float:
    """Return ``value`` clamped into ``[minimum, maximum]``."""
    return max(minimum, min(maximum, value))
