"""Pytest configuration for the Laundry Hub test-suite."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parent
REPO = ROOT.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(REPO))

pytest_plugins = ["pytest_homeassistant_custom_component"]


@pytest.fixture
def provider():
    """Return a new fake provider for each test that needs one."""
    from fake_provider import FakeProvider

    return FakeProvider({})


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Let Home Assistant load ``custom_components.laundry_hub`` in every test."""
    return enable_custom_integrations


@pytest.fixture(autouse=True)
def expected_lingering_timers():
    """The card and the coordinator both use timers; allow them in tests."""
    return True


@pytest.fixture(autouse=True)
def instant_http_transport(monkeypatch):
    """Keep the suite offline and fast.

    Client-side pacing and retries protect the real vendors; against recorded
    fixtures they would only add wall-clock delays (two seconds per request at
    the default budget). The backoff logic itself is covered in
    ``tests/test_transport.py`` with an injected clock and sleep.
    """
    from custom_components.laundry_hub.coordinator import reset_startup_stagger
    from custom_components.laundry_hub.transport import reset_pacers

    monkeypatch.setenv("LAUNDRY_HUB_HTTP_PACING", "off")
    monkeypatch.setenv("LAUNDRY_HUB_MAX_RETRIES", "0")
    reset_pacers()
    reset_startup_stagger()
    yield
    reset_pacers()
    reset_startup_stagger()
