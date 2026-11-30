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
