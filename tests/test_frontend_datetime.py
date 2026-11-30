"""Verify the shared module is served alongside its importing Lovelace cards."""

from homeassistant.components.frontend import DATA_EXTRA_MODULE_URL
from homeassistant.setup import async_setup_component

from custom_components.laundry_hub.frontend import async_register_frontend


async def test_shared_datetime_module_is_served_but_not_injected(hass, hass_client) -> None:
    assert await async_setup_component(hass, "http", {})
    # The test environment does not install the optional frontend bundle.
    hass.data[DATA_EXTRA_MODULE_URL] = set()
    await async_register_frontend(hass)
    client = await hass_client()

    urls = hass.data[DATA_EXTRA_MODULE_URL]
    for card in ("laundry-reservations-card", "laundry-history-card"):
        url = next(url for url in urls if url.startswith(f"/laundry_hub/card/{card}.js?v="))
        response = await client.get(url)
        assert response.status == 200
        assert 'from "./laundry-date-time.js"' in await response.text()

    helper_url = "/laundry_hub/card/laundry-date-time.js"
    assert not any(url.startswith(helper_url) for url in urls)
    response = await client.get(helper_url)
    assert response.status == 200
    assert response.content_type == "text/javascript"
    assert "no-store" in response.headers["Cache-Control"]
    assert "export function laundryDateTime" in await response.text()
