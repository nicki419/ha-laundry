"""Consistency tests for the deployed laundry dashboard view.

``docs/home-assistant/laundry-tab-view.yaml`` is exported from the live
dashboard, so it describes what the HA box actually runs. These tests keep it
honest: the tab opens with a running summary that expands in place (no second
tab, no dead-end link), and warnings stay scoped to what they are about.

Nothing here talks to Home Assistant — the file is the contract.
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs" / "home-assistant"
VIEW = DOCS / "laundry-tab-view.yaml"
MOCKS = DOCS / "laundry_mocks.yaml"


def _load(path: Path = VIEW) -> dict:
    """Load the view YAML (comment header + view mapping)."""
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _cards(view: dict) -> list[dict]:
    """Return every card of a view, whether it uses sections or a flat list."""
    cards = list(view.get("cards", []))
    for section in view.get("sections", []):
        cards.extend(section.get("cards", []))
    return cards


def _hub_cards(view: dict) -> list[dict]:
    """Return the laundry-hub cards in a view."""
    return [card for card in _cards(view) if card.get("type") == "custom:laundry-hub-card"]


def test_laundry_tab_leads_with_the_running_summary() -> None:
    """The tab opens with one summary card, not a wall of tiles."""
    view = _load()
    assert view["path"] == "laundry"
    first_card = _cards(view)[0]
    assert first_card["type"] == "custom:laundry-hub-card", "summary must be the first card"
    assert first_card["running_only"] is True


def test_summary_expands_in_place_instead_of_linking_away() -> None:
    """No second view: the card grows into the full room on the same screen."""
    summary = _hub_cards(_load())[0]
    assert "all_machines_path" not in summary, (
        "expansion is the behaviour now; a view path would send the user to another tab"
    )
    assert not (DOCS / "laundry-machines-view.yaml").exists(), (
        "the separate All machines view was removed on request"
    )


def test_laundry_tab_has_no_single_machine_tiles() -> None:
    """A per-entity tile list is what made the tab show one machine; it is gone."""
    types = [card.get("type") for card in _cards(_load())]
    assert "tile" not in types, "the old single-machine tiles must not come back"
    assert types.count("custom:laundry-hub-card") == 1


def test_alerts_are_scoped_by_the_machine_key() -> None:
    """Room alerts carry no machine; machine warnings name one."""
    for card in _hub_cards(_load()):
        alerts = card.get("alerts", [])
        assert alerts, "the summary card should declare its alerts"
        room = [alert for alert in alerts if "machine" not in alert]
        machine = [alert for alert in alerts if "machine" in alert]
        assert room, "at least the room-level leak alert belongs here"
        assert all(alert["entity"].startswith("binary_sensor.") for alert in room)
        assert all(alert.get("label") for alert in alerts), "every alert needs a label"
        assert all(alert["machine"] for alert in machine), "machine alerts must name the machine"


def test_machine_alert_targets_a_real_mock_sensor() -> None:
    """The per-machine warning in the view exists in the generated mock package."""
    package = yaml.safe_load(MOCKS.read_text(encoding="utf-8"))
    sensors = [sensor for block in package["template"] for sensor in block.get("sensor", [])]
    machines = {
        sensor["attributes"]["machine_id"]
        for sensor in sensors
        if "machine_id" in sensor.get("attributes", {})
    }

    for card in _hub_cards(_load()):
        for alert in card.get("alerts", []):
            machine = alert.get("machine")
            if machine:
                assert machine in machines, f"no mock sensor for machine {machine}"
                assert alert["entity"].startswith("sensor."), alert["entity"]
