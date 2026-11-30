"""Tests for the generated Laundry tab mock package.

The package in ``docs/home-assistant/laundry_mocks.yaml`` is what gets copied to
the HA box. These tests keep the generator and the checked-in YAML in sync and
verify that every mock room exposes the integration-shaped attributes the
Lovelace card uses to list all of a room's machines.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "docs" / "home-assistant" / "laundry_mocks.yaml"


def _generator():
    """Load scripts/generate_laundry_mocks.py without making it a package."""
    path = ROOT / "scripts" / "generate_laundry_mocks.py"
    spec = importlib.util.spec_from_file_location("generate_laundry_mocks", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _machine_sensors(package: dict) -> list[dict]:
    """Return every template sensor that represents an appliance."""
    sensors: list[dict] = []
    for block in package["template"]:
        for sensor in block.get("sensor", []):
            if "machine_id" in sensor.get("attributes", {}):
                sensors.append(sensor)
    return sensors


def test_checked_in_package_is_generated() -> None:
    """The YAML on disk must match the generator output exactly."""
    generator = _generator()
    assert PACKAGE.read_text(encoding="utf-8") == generator.render()


def test_every_room_lists_all_of_its_machines() -> None:
    """Nordre Alle 12 has 8 machines; Sondre Alle 4 has 3."""
    package = yaml.safe_load(PACKAGE.read_text(encoding="utf-8"))
    sensors = _machine_sensors(package)

    per_venue: dict[str, list[dict]] = {}
    for sensor in sensors:
        venue_id = sensor["attributes"]["venue_id"]
        per_venue.setdefault(venue_id, []).append(sensor)

    assert sorted(per_venue) == ["nordre_alle_12", "sondre_alle_4"]
    assert len(per_venue["nordre_alle_12"]) == 8
    assert len(per_venue["sondre_alle_4"]) == 3
    assert len(sensors) == 11


def test_machine_sensors_have_the_attributes_the_card_reads() -> None:
    """The card needs venue/machine identity, kind and bookability."""
    package = yaml.safe_load(PACKAGE.read_text(encoding="utf-8"))
    required = {"venue_id", "venue", "provider", "machine_id", "machine_name", "kind", "bookable"}

    for sensor in _machine_sensors(package):
        attributes = sensor["attributes"]
        assert required <= attributes.keys(), sensor["name"]
        assert attributes["kind"] in {"washer", "dryer"}
        assert attributes["bookable"] is True
        assert sensor["name"].endswith(" Status")

    names = [sensor["name"] for sensor in _machine_sensors(package)]
    assert len(names) == len(set(names)), "friendly names must be unique"


def test_legacy_control_entities_keep_their_entity_ids() -> None:
    """The existing wash_1 detail entities and test controls still exist."""
    package = yaml.safe_load(PACKAGE.read_text(encoding="utf-8"))
    names = {sensor["name"] for sensor in _machine_sensors(package)}

    assert "Laundry Wash 1 Status" in names  # -> sensor.laundry_wash_1_status
    assert "Laundry Wash 2 Status" in names  # -> sensor.laundry_wash_2_status
    assert "laundry_test_status" in package["input_select"]
    assert "laundry_test_remaining_minutes" in package["input_number"]

    all_sensor_names = {
        sensor["name"] for block in package["template"] for sensor in block.get("sensor", [])
    }
    assert {
        "Laundry Wash 1 Remaining Time",
        "Laundry Wash 1 Start Time",
        "Laundry Wash 1 Finish Time",
        "Laundry Wash 1 Power",
    } <= all_sensor_names
