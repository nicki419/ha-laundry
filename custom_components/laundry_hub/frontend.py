"""Serve the Lovelace card from the integration (no build step, no CDN)."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from aiohttp import web
from homeassistant.components.http import HomeAssistantView, StaticPathConfig
from homeassistant.core import HomeAssistant

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

DATA_FRONTEND = f"{DOMAIN}_frontend"
CARD_FILENAME = "laundry-hub-card.js"
CARD_PATH = f"/{DOMAIN}/card/{CARD_FILENAME}"


class LaundryCardView(HomeAssistantView):
    """Serve the card with an explicit no-store so no cache can pin a build.

    HA's static handler is fine for assets, but a Lovelace card is code that must
    change when the integration is updated. Browsers — and the mobile app's
    webview in particular — hold ES modules per URL, so a cached card keeps the
    old element registration alive no matter how many times the file is replaced.
    ``no-store`` plus a content hash in the query string makes every build a URL
    that cannot be served from a cache.
    """

    url = f"/{DOMAIN}/card/{{filename}}"
    name = f"{DOMAIN}:card"
    requires_auth = False

    def __init__(self, card: Path) -> None:
        """Bind the view to the card file on disk."""
        self._card = card

    async def get(self, request: web.Request, filename: str) -> web.Response:
        """Return the card, refusing anything but its own filename."""
        if filename != self._card.name:
            raise web.HTTPNotFound
        body = await request.app["hass"].async_add_executor_job(self._card.read_bytes)
        return web.Response(
            body=body,
            content_type="text/javascript",
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                "Pragma": "no-cache",
            },
        )


async def async_register_frontend(hass: HomeAssistant) -> None:
    """Register the card view and inject the card once per Home Assistant run."""
    if hass.data.get(DATA_FRONTEND):
        return

    www_dir = Path(__file__).parent / "www"
    card = www_dir / CARD_FILENAME
    if not card.is_file():
        _LOGGER.warning("Card file %s is missing; the dashboard card will not load", CARD_FILENAME)
        hass.data[DATA_FRONTEND] = False
        return

    if getattr(hass, "http", None) is None:
        _LOGGER.debug("HTTP component not available; skipping card registration")
        hass.data[DATA_FRONTEND] = False
        return

    try:
        # Keep the plain static path as well: HACS users install the card under
        # /local, and older dashboards may still point there.
        await hass.http.async_register_static_paths(
            [StaticPathConfig(f"/{DOMAIN}", str(www_dir), cache_headers=False)]
        )

        from homeassistant.components.frontend import add_extra_js_url

        if not hass.data.get(f"{DOMAIN}_card_view"):
            hass.http.register_view(LaundryCardView(card))
            hass.data[f"{DOMAIN}_card_view"] = True

        # Cache-bust with the *content*: the hash changes whenever the card does.
        # Any file read here is cheap (one small file, once per startup).
        digest = hashlib.sha256(card.read_bytes()).hexdigest()[:10]
        add_extra_js_url(hass, f"{CARD_PATH}?v={digest}")
        hass.data[DATA_FRONTEND] = True
        _LOGGER.debug("Laundry Hub card available at %s (v=%s)", CARD_PATH, digest)
    except Exception as err:  # never break startup over the card
        _LOGGER.debug("Could not register the Laundry Hub card: %s", err)
        hass.data[DATA_FRONTEND] = False
