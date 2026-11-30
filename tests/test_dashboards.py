"""Consistency tests for the two deployed laundry dashboard views.

The view YAMLs in ``docs/home-assistant/`` are exported from the live dashboard,
so they describe what the HA box actually runs. These tests keep the pair
coherent: the landing tab is a *summary* that links to a full board, the link
target exists in the other file, and warnings are scoped correctly.

Nothing here talks to Home Assistant — the files are the contract.
"""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs" / "home-assistant"

LANDING = DOCS / "laundry-tab-view.yaml"
BOARD = DOCS / "laundry-machines-view.yaml"
MOCKS = DOCS / "laundry_mocks.yaml"


def _load(path: Path) -> dict:
    """Load a view YAML (comment header + view mapping)."""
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


def test_landing_tab_leads_with_the_running_summary() -> None:
    """The Laundry tab opens with one summary card, not a wall of tiles."""
    view = _load(LANDING)
    assert view["path"] == "laundry"
    first_card = _cards(view)[0]
    assert first_card["type"] == "custom:laundry-hub-card", "summary must be the first card"
    assert first_card["running_only"] is True
    assert first_card["all_machines_path"] == "/lovelace/laundry-machines"


def test_landing_tab_has_no_single_machine_tiles() -> None:
    """A per-entity tile list is what made the tab show one machine; it is gone."""
    view = _load(LANDING)
    types = [card.get("type") for card in _cards(view)]
    assert "tile" not in types, "the old single-machine tiles must not come back"
    assert types.count("custom:laundry-hub-card") == 1


def test_all_machines_view_exists_and_shows_the_full_board() -> None:
    """The summary's button target is a real view with the unfiltered board."""
    view = _load(BOARD)
    assert view["path"] == "laundry-machines"
    hub_cards = _hub_cards(view)
    assert len(hub_cards) == 1
    assert not hub_cards[0].get("running_only"), "the board must show every machine"


def test_summary_link_target_matches_the_board_view_path() -> None:
    """The two files agree on the path, so the button cannot dead-end."""
    landing_view_path = _load(LANDING)["path"]
    board_path = _load(BOARD)["path"]
    summary = _hub_cards(_load(LANDING))[0]

    target = summary["all_machines_path"]
    assert target == f"/lovelace/{board_path}"
    assert landing_view_path != board_path, "summary and board must be different screens"


def test_alerts_are_scoped_by_the_machine_key() -> None:
    """Room alerts carry no machine; machine warnings name one."""
    for path in (LANDING, BOARD):
        for card in _hub_cards(_load(path)):
            alerts = card.get("alerts", [])
            assert alerts, f"{path.name} should declare its alerts"
            room = [a for a in alerts if "machine" not in a]
            machine = [a for a in alerts if "machine" in a]
            assert any(a["entity"].startswith("binary_sensor.") for a in room), (
                "room-level alerts point at room sensors"
            )
            assert all(a.get("label") for a in alerts), "every alert needs a label"
            for alert in machine:
                assert alert["machine"], "machine alerts must name the machine"


def test_machine_alert_targets_a_real_mock_sensor() -> None:
    """The per-machine warning in the view exists in the generated mock package."""
    package = yaml.safe_load(MOCKS.read_text(encoding="utf-8"))
    sensors = [s for block in package["template"] for s in block.get("sensor", [])]
    with_machine = {
        s["attributes"]["machine_id"]: s["name"]
        for s in sensors
        if "machine_id" in s.get("attributes", {})
    }

    summary = _hub_cards(_load(LANDING))[0]
    for alert in summary["alerts"]:
        machine = alert.get("machine")
        if machine:
            assert machine in with_machine, f"no mock sensor for machine {machine}"
            # The warning sensor must be the same family the card reads.
            assert alert["entity"].startswith("sensor."), alert["entity"]
