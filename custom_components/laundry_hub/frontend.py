"""Serve the Lovelace card from the integration (no build step, no CDN)."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

from .const import DOMAIN, VERSION

_LOGGER = logging.getLogger(__name__)

DATA_FRONTEND = f"{DOMAIN}_frontend"
CARD_FILENAME = "laundry-hub-card.js"
CARD_URL = f"/{DOMAIN}/{CARD_FILENAME}"


async def async_register_frontend(hass: HomeAssistant) -> None:
    """Register the static path and inject the card once per Home Assistant run."""
    if hass.data.get(DATA_FRONTEND):
        return

    www_dir = Path(__file__).parent / "www"
    if not (www_dir / CARD_FILENAME).is_file():
        _LOGGER.warning("Card file %s is missing; the dashboard card will not load", CARD_FILENAME)
        hass.data[DATA_FRONTEND] = False
        return

    if getattr(hass, "http", None) is None:
        _LOGGER.debug("HTTP component not available; skipping card registration")
        hass.data[DATA_FRONTEND] = False
        return

    try:
        await hass.http.async_register_static_paths(
            [StaticPathConfig(f"/{DOMAIN}", str(www_dir), cache_headers=False)]
        )

        try:
            integration = await async_get_integration(hass, DOMAIN)
            version = str(integration.version or VERSION)
        except Exception:
            version = VERSION

        from homeassistant.components.frontend import add_extra_js_url

        # Cache-bust with the *content*, not the integration version: Home
        # Assistant injects this URL into every page, the browser keeps ES
        # modules per URL, and a version string that never changes means a card
        # update is never picked up (the phone keeps running the first build).
        digest = hashlib.sha256((www_dir / CARD_FILENAME).read_bytes()).hexdigest()[:10]
        add_extra_js_url(hass, f"{CARD_URL}?v={digest}")
        hass.data[DATA_FRONTEND] = True
        _LOGGER.debug("Laundry Hub card available at %s (v=%s)", CARD_URL, digest)
    except Exception as err:
        _LOGGER.debug("Could not register the Laundry Hub card: %s", err)
        hass.data[DATA_FRONTEND] = False
