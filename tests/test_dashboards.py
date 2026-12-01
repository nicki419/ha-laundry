"""Contract tests for the checked-in Laundry view and README card YAML."""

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
    """Return the machine boards inside the laundromat subtabs."""
    return [
        card
        for tab in view["sections"][0]["cards"][0]["tabs"]
        for card in tab["cards"]
        if card["type"] == "custom:laundry-hub-card-v2"
    ]


def test_first_section_is_one_tabs_card_with_pinned_venue_cards() -> None:
    view = _load()
    assert view["path"] == "laundry"
    assert view["type"] == "sections"
    (tabs_card,) = view["sections"][0]["cards"]
    assert tabs_card["type"] == "custom:laundry-tabs-card"
    sonderborg, odense = tabs_card["tabs"]
    assert [sonderborg["name"], odense["name"]] == ["Sønderborg", "Odense"]
    assert [card["type"] for card in sonderborg["cards"]] == [
        "custom:laundry-balance-card-v1",
        "custom:laundry-hub-card-v2",
        "custom:laundry-reservations-card-v1",
        "custom:laundry-history-card-v1",
    ]
    for card in sonderborg["cards"][:3]:
        assert card["venue"] == "ryttervaenget_28"
    assert sonderborg["cards"][3]["entity"] == "sensor.ryttervaenget_28_next_booking"
    assert [card["type"] for card in odense["cards"]] == [
        "custom:laundry-balance-card-v1",
        "custom:laundry-reservations-card-v1",
        "custom:laundry-availability-card-v1",
    ]
    assert all(card["venue"] == "afd51_bystaevnevej_25_27" for card in odense["cards"])
    assert not odense["cards"][1].get("read_only")
    assert not odense["cards"][2].get("read_only")


def test_readme_recreates_the_first_section_card_exactly() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    _, example = readme.split("```yaml\ntype: custom:laundry-tabs-card\n", maxsplit=1)
    card = yaml.safe_load("type: custom:laundry-tabs-card\n" + example.split("```", maxsplit=1)[0])
    assert card == _load()["sections"][0]["cards"][0]


def test_machine_board_does_not_link_to_another_view_or_use_single_machine_tiles() -> None:
    view = _load()
    (board,) = _hub_cards(view)
    assert "all_machines_path" not in board
    assert not (DOCS / "laundry-machines-view.yaml").exists()
    assert "tile" not in [card["type"] for card in _cards(view)]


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
