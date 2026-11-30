"""Frontend registration keeps card file I/O and hashing off the HA loop."""

from hashlib import sha256
from pathlib import Path
from threading import get_ident
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.core import HomeAssistant

from custom_components.laundry_hub import frontend


async def test_frontend_card_digest_runs_in_executor(hass: HomeAssistant) -> None:
    """The versioned URL uses the actual content read and hashed by a worker."""
    loop_thread = get_ident()
    read_threads = []
    hash_threads = []
    read_bytes = Path.read_bytes
    body = (Path(frontend.__file__).parent / "www" / frontend.CARD_FILENAME).read_bytes()
    digest = sha256(body).hexdigest()[:10]

    def tracked_read(path):
        read_threads.append(get_ident())
        return read_bytes(path)

    def tracked_hash(content):
        hash_threads.append(get_ident())
        return sha256(content)

    http = Mock(async_register_static_paths=AsyncMock())
    with (
        patch.object(hass, "http", http, create=True),
        patch.object(frontend, "CARDS", ((frontend.CARD_FILENAME, True),)),
        patch("homeassistant.components.frontend.add_extra_js_url") as add_url,
        patch.object(Path, "read_bytes", tracked_read),
        patch.object(frontend.hashlib, "sha256", tracked_hash),
        patch.object(hass, "async_add_executor_job", wraps=hass.async_add_executor_job) as executor,
    ):
        await frontend.async_register_frontend(hass)

    executor.assert_called()
    assert len(read_threads) == len(hash_threads) == 1
    assert read_threads == hash_threads
    assert read_threads[0] != loop_thread
    add_url.assert_called_once_with(hass, f"{frontend.CARD_PATH}?v={digest}")
