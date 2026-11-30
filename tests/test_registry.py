"""Tests for provider discovery and the plugin registry."""

from __future__ import annotations

from pathlib import Path

import pytest

from custom_components.laundry_hub.provider import (
    LaundryProvider,
    Machine,
    ProviderLoadError,
    ProviderNotFoundError,
    create_provider,
    discover,
    get_provider_class,
    provider_choices,
    registry,
)

DROPIN = '''
"""A drop-in provider defined entirely inside a test."""

from custom_components.laundry_hub.provider import (
    LaundryProvider, ProviderCapabilities, Snapshot, Venue,
)


class DropInProvider(LaundryProvider):
    provider_id = "dropin"
    display_name = "Drop-in laundry"
    capabilities = ProviderCapabilities(balance=True)

    async def async_connect(self) -> None:
        self.connected = True

    async def async_fetch_snapshot(self) -> Snapshot:
        return Snapshot(provider_id=self.provider_id, fetched_at=__import__("datetime").datetime.now(),
                        venues=(Venue(id="v", name="V", provider_id="dropin"),))


PROVIDER_CLASS = DropInProvider
'''


def test_builtin_providers_are_registered() -> None:
    """Both shipped providers are discoverable without importing them eagerly."""
    found = discover()
    assert "kombine_flex" in found
    assert "rco_vision" in found
    assert found["rco_vision"].source == "builtin"


def test_provider_metadata_comes_from_the_class() -> None:
    """Discovery enriches the entry with the provider's declared name."""
    found = discover()
    assert found["rco_vision"].name == "RCO VisionMobile (Electrolux Vision)"
    assert found["kombine_flex"].name == "Nortec e-vaskeri (Kombine Flex)"


def test_provider_classes_are_laundry_providers() -> None:
    """get_provider_class returns a concrete LaundryProvider subclass."""
    for provider_id in ("kombine_flex", "rco_vision"):
        cls = get_provider_class(provider_id)
        assert issubclass(cls, LaundryProvider)
        assert cls.provider_id == provider_id
        assert cls.config_fields, f"{provider_id} must declare config fields"


def test_unknown_provider_raises() -> None:
    """An unknown id is a clear error, not an ImportError."""
    with pytest.raises(ProviderNotFoundError):
        get_provider_class("does_not_exist")


def test_dropin_provider_is_discovered(tmp_path: Path) -> None:
    """A .py file in the providers directory becomes a provider."""
    (tmp_path / "dropin.py").write_text(DROPIN, encoding="utf-8")
    found = discover(dropin_dir=tmp_path)
    assert found["dropin"].source == "dropin"

    cls = get_provider_class("dropin", dropin_dir=tmp_path)
    assert cls.display_name == "Drop-in laundry"

    provider = create_provider("dropin", {}, dropin_dir=tmp_path)
    assert provider.provider_id == "dropin"


def test_broken_dropin_is_reported(tmp_path: Path) -> None:
    """A drop-in that raises on import produces ProviderLoadError."""
    (tmp_path / "broken.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")
    with pytest.raises(ProviderLoadError):
        get_provider_class("broken", dropin_dir=tmp_path)


def test_entry_point_discovery(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Entry points from installed distributions show up as providers."""

    class FakeEntryPoint:
        name = "entry_provider"
        value = "fake_module:FakeProvider"

    monkeypatch.setattr(registry, "_iter_entry_points", lambda: [FakeEntryPoint()])
    found = discover(dropin_dir=tmp_path)
    assert found["entry_provider"].source == "entry_point"


def test_provider_choices_are_sorted(tmp_path: Path) -> None:
    """The config flow gets a sorted id/label list."""
    choices = provider_choices(dropin_dir=tmp_path)
    labels = [label for _pid, label in choices]
    assert labels == sorted(labels, key=str.lower)
    assert any(pid == "kombine_flex" for pid, _label in choices)


def test_dropin_does_not_override_builtin(tmp_path: Path) -> None:
    """A local file cannot silently replace a bundled provider id."""
    (tmp_path / "rco_vision.py").write_text("PROVIDER_CLASS = None\n", encoding="utf-8")
    found = discover(dropin_dir=tmp_path)
    assert found["rco_vision"].source == "builtin"


def test_create_provider_passes_session_and_options() -> None:
    """Instantiating a provider forwards the session and options."""
    marker: list[Machine] = []
    provider = create_provider(
        "kombine_flex", {"username": "u", "password": "p"}, session="SESSION", options={"x": 1}
    )
    assert provider.session == "SESSION"
    assert provider.options["x"] == 1
    assert marker == []
