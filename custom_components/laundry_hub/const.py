"""Constants for the Laundry Hub integration."""

from __future__ import annotations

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

DEFAULT_SCAN_INTERVAL: Final = 60
DEFAULT_CURRENCY: Final = "DKK"
MIN_SCAN_INTERVAL: Final = 15
MAX_SCAN_INTERVAL: Final = 3600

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
