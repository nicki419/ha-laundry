"""Public provider API for Laundry Hub plugins.

Third-party plugins should import from this package only::

    from custom_components.laundry_hub.provider import (
        LaundryProvider,
        Machine,
        MachineKind,
        MachineState,
        ProviderCapabilities,
        Reservation,
        ReservationRule,
        ReservationScope,
        Snapshot,
        Venue,
    )

The concrete modules (``.base``, ``.registry``) may be reorganised; the names
re-exported here are the stable surface described in
``docs/provider-plugin-guide.md``.
"""

from __future__ import annotations

from .base import (
    PROVIDER_API_VERSION,
    Account,
    AvailabilityGroup,
    AvailabilitySlot,
    HistoryItem,
    HistoryPeriod,
    LaundryAuthError,
    LaundryBookingError,
    LaundryCapabilityError,
    LaundryConnectionError,
    LaundryError,
    LaundryNotFoundError,
    LaundryProvider,
    LaundryRateLimitedError,
    Machine,
    MachineKind,
    MachineState,
    ProviderCapabilities,
    Reservation,
    ReservationRule,
    ReservationScope,
    Snapshot,
    Venue,
    as_utc,
    coerce_iterable,
    parse_decimal,
)
from .registry import (
    PROVIDER_ENTRY_POINT_GROUP,
    ProviderInfo,
    ProviderLoadError,
    ProviderNotFoundError,
    create_provider,
    discover,
    get_provider_class,
    provider_choices,
)

__all__ = [
    "PROVIDER_API_VERSION",
    "PROVIDER_ENTRY_POINT_GROUP",
    "Account",
    "AvailabilityGroup",
    "AvailabilitySlot",
    "HistoryItem",
    "HistoryPeriod",
    "LaundryAuthError",
    "LaundryBookingError",
    "LaundryCapabilityError",
    "LaundryConnectionError",
    "LaundryError",
    "LaundryNotFoundError",
    "LaundryProvider",
    "LaundryRateLimitedError",
    "Machine",
    "MachineKind",
    "MachineState",
    "ProviderCapabilities",
    "ProviderInfo",
    "ProviderLoadError",
    "ProviderNotFoundError",
    "Reservation",
    "ReservationRule",
    "ReservationScope",
    "Snapshot",
    "Venue",
    "as_utc",
    "coerce_iterable",
    "create_provider",
    "discover",
    "get_provider_class",
    "parse_decimal",
    "provider_choices",
]
