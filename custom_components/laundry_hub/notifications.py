"""Notification delivery for Laundry Hub."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


async def async_send_notification(
    hass: HomeAssistant,
    *,
    title: str,
    message: str,
    target: str | None = None,
    notification_id: str | None = None,
) -> None:
    """Deliver a notification to a notify service, or fall back to the UI.

    ``target`` is a notify entity or legacy service, e.g. ``notify.mobile_app_pixel``
    or ``mobile_app_pixel``. Anything that fails falls back to a persistent
    notification so the user still sees it.
    """
    if target:
        domain, _, service = target.partition(".")
        if not service:
            service = domain
            domain = "notify"
        data: dict[str, Any] = {"title": title, "message": message}
        if notification_id:
            data["data"] = {"tag": notification_id}
        try:
            await hass.services.async_call(domain, service, data, blocking=False)
            return
        except (HomeAssistantError, ValueError) as err:
            _LOGGER.warning("notify.%s failed (%s), falling back to the UI", service, err)

    from homeassistant.components import persistent_notification

    persistent_notification.async_create(
        hass,
        message,
        title=title,
        notification_id=notification_id or f"{DOMAIN}_notification",
    )
