#!/usr/bin/env python3
"""Generate the Laundry tab mock package from one machine inventory.

The Home Assistant package ``docs/home-assistant/laundry_mocks.yaml`` is copied
verbatim to ``/config/packages/laundry_mocks.yaml`` on the HA box. Editing 30+
template sensors by hand is how the previous single-machine mock ended up with
exactly one washer; this script makes the inventory the source of truth:

    python3 scripts/generate_laundry_mocks.py            # rewrite the YAML
    python3 scripts/generate_laundry_mocks.py --check    # fail if it is stale

Every machine becomes one status template sensor shaped like the real
``laundry_hub`` entities (``venue_id``, ``machine_id``, ``kind``, ``provider`` …)
so the ``custom:laundry-hub-card`` can discover and render the whole room. The
first washer keeps the legacy ``sensor.laundry_wash_1_*`` detail entities and is
still driven by the test helpers, so the old test path keeps working.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs" / "home-assistant" / "laundry_mocks.yaml"

HEADER = """\
# Laundry tab mocks — test-only stand-ins for the Laundry dashboard view.
#
# GENERATED FILE: edit scripts/generate_laundry_mocks.py and re-run
#   python3 scripts/generate_laundry_mocks.py
# rather than hand-editing this YAML.
#
# Why: no laundry_hub provider is configured on this HA instance yet, so the
# Laundry view binds to these template sensors instead of real machine entities.
# The status sensors carry the same attributes the integration publishes
# (venue_id, venue, machine_id, machine_name, kind, bookable, remaining…), which
# is what lets custom:laundry-hub-card list every machine in the active room.
#
# Rooms and machines are listed in VENUES below. sensor.laundry_wash_1_* is
# still the helper-driven "control" machine; the remaining machines have fixed
# states so the tab always shows a realistic, varied room.
#
# The input_* helpers are the test controls (Laundry tab -> "Test controls").
# Delete this file and its `homeassistant: packages:` entry once real hardware
# is in. Full design record: docs/home-assistant/laundry-tab-spec.md.
"""


@dataclass(frozen=True)
class Machine:
    """One mock appliance."""

    name: str
    machine_id: str
    kind: str = "washer"
    state: str = "available"
    remaining: int | None = None
    program: str | None = None
    control: bool = False
    """True for the machine driven by input_select.laundry_test_status."""
    entity_key: str = ""
    """Stem of the legacy sensor ids; only set for the control machine."""


@dataclass(frozen=True)
class Venue:
    """One mock laundry room."""

    id: str
    name: str
    short_name: str
    account: str
    balance: str
    machines: tuple[Machine, ...] = field(default_factory=tuple)

    @property
    def balance_amount(self) -> str:
        """Return the numeric part of the display balance."""
        return self.balance.split(" ", 1)[0]


VENUES: tuple[Venue, ...] = (
    Venue(
        id="nordre_alle_12",
        name="Nordre Alle 12",
        short_name="Nordre",
        account="Mock laundromat",
        balance="125.50 DKK",
        machines=(
            Machine(
                name="Vask 1",
                machine_id="vask_1",
                state="available",
                control=True,
                entity_key="wash_1",
            ),
            Machine(
                name="Vask 2",
                machine_id="vask_2",
                state="running",
                remaining=35,
                program="Eco 40",
            ),
            Machine(name="Vask 3", machine_id="vask_3"),
            Machine(name="Vask 4", machine_id="vask_4", state="finished"),
            Machine(name="Vask 5", machine_id="vask_5", state="out_of_order"),
            Machine(name="Vask 6", machine_id="vask_6", state="reserved"),
            Machine(
                name="Tumbler 1",
                machine_id="tumbler_1",
                kind="dryer",
                state="running",
                remaining=50,
                program="Cotton",
            ),
            Machine(name="Tumbler 2", machine_id="tumbler_2", kind="dryer"),
        ),
    ),
    Venue(
        id="sondre_alle_4",
        name="Sondre Alle 4",
        short_name="Sondre",
        account="Mock laundromat",
        balance="75.00 DKK",
        machines=(
            Machine(name="Vask 1", machine_id="vask_1"),
            Machine(
                name="Vask 2",
                machine_id="vask_2",
                state="running",
                remaining=20,
                program="Quick 30",
            ),
            Machine(name="Vask 3", machine_id="vask_3", state="finished"),
        ),
    ),
)


def _sensor_label(machine: Machine) -> str:
    """Return the English label that keeps the legacy entity ids stable."""
    if machine.machine_id.startswith("vask_"):
        return f"Wash {machine.machine_id.removeprefix('vask_')}"
    if machine.machine_id.startswith("tumbler_"):
        return f"Tumbler {machine.machine_id.removeprefix('tumbler_')}"
    return machine.name


def _slug(value: str) -> str:
    """Return a sensor-id stem without depending on Home Assistant's slugify."""
    return re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")


def _friendly(venue: Venue, machine: Machine, suffix: str) -> str:
    """Return a unique friendly name (and therefore a predictable entity id)."""
    label = _sensor_label(machine)
    if venue.id == "nordre_alle_12":
        return f"Laundry {label} {suffix}"
    return f"Laundry {venue.short_name} {label} {suffix}"


def _machine_attributes(venue: Venue, machine: Machine) -> dict[str, object]:
    """Return the integration-shaped attributes the card reads."""
    attributes: dict[str, object] = {
        "venue_id": venue.id,
        "venue": venue.name,
        "provider": "mock",
        "provider_name": "Laundry Hub mocks",
        "entry_id": f"mock_{venue.id}",
        "account": venue.account,
        "machine_id": machine.machine_id,
        "machine_name": machine.name,
        "kind": machine.kind,
        "bookable": True,
    }
    if machine.control:
        attributes["raw_status"] = "{{ states('input_select.laundry_test_status') }}"
        attributes["remaining"] = (
            "{{ states('input_number.laundry_test_remaining_minutes') | int(0) "
            "if is_state('input_select.laundry_test_status', 'running') else 0 }}"
        )
        attributes["program"] = (
            "{{ 'Eco 40' if is_state('input_select.laundry_test_status', 'running') else none }}"
        )
    else:
        attributes["raw_status"] = machine.state
        if machine.remaining:
            attributes["remaining"] = machine.remaining
        if machine.program:
            attributes["program"] = machine.program
    return attributes


def _machine_sensor(venue: Venue, machine: Machine) -> dict[str, object]:
    """Return one status template sensor."""
    unique_stem = _slug(_friendly(venue, machine, "").removeprefix("Laundry ").strip())
    sensor: dict[str, object] = {
        "name": _friendly(venue, machine, "Status"),
        "unique_id": f"laundry_mock_{unique_stem}_status",
        "icon": "mdi:washing-machine" if machine.kind == "washer" else "mdi:tumble-dryer",
        "state": (
            "{{ states('input_select.laundry_test_status') }}" if machine.control else machine.state
        ),
        "attributes": _machine_attributes(venue, machine),
    }
    return sensor


def _venue_sensor(venue: Venue) -> dict[str, object]:
    """Return the per-room discovery/count sensor."""
    return {
        "name": f"Laundry {venue.name} Machines",
        "unique_id": f"laundry_mock_{venue.id}_machines",
        "icon": "mdi:washing-machine",
        "state": len(venue.machines),
        "attributes": {
            "venue_id": venue.id,
            "venue": venue.name,
            "provider": "mock",
            "provider_name": "Laundry Hub mocks",
            "entry_id": f"mock_{venue.id}",
            "account": venue.account,
            "balance": venue.balance_amount,
            "balance_display": venue.balance,
        },
    }


def _legacy_wash_1_sensors() -> list[dict[str, object]]:
    """Keep the original detail sensors that the old test path exercises."""
    return [
        {
            "name": "Laundry Wash 1 Remaining Time",
            "unique_id": "laundry_mock_wash_1_remaining_time",
            "unit_of_measurement": "min",
            "device_class": "duration",
            "state_class": "measurement",
            "icon": "mdi:timer-sand",
            "state": "{{ states('input_number.laundry_test_remaining_minutes') | int(0) }}",
        },
        {
            "name": "Laundry Wash 1 Start Time",
            "unique_id": "laundry_mock_wash_1_start_time",
            "device_class": "timestamp",
            "icon": "mdi:clock-start",
            "availability": (
                "{{ states('input_datetime.laundry_test_start_time') "
                "not in ('unknown', 'unavailable', '') }}"
            ),
            "state": (
                "{% set start = as_datetime(states('input_datetime.laundry_test_start_time')) %}"
                "{{ start.replace(tzinfo=now().tzinfo).isoformat() }}"
            ),
        },
        {
            "name": "Laundry Wash 1 Finish Time",
            "unique_id": "laundry_mock_wash_1_finish_time",
            "device_class": "timestamp",
            "icon": "mdi:clock-end",
            "availability": (
                "{{ states('input_datetime.laundry_test_start_time') "
                "not in ('unknown', 'unavailable', '') }}"
            ),
            "state": (
                "{% set start = as_datetime(states('input_datetime.laundry_test_start_time')).replace(tzinfo=now().tzinfo) %}"
                "{% set minutes = states('input_number.laundry_test_remaining_minutes') | int(0) %}"
                "{{ (start + timedelta(minutes=minutes)).isoformat() }}"
            ),
        },
        {
            "name": "Laundry Wash 1 Power",
            "unique_id": "laundry_mock_wash_1_power",
            "unit_of_measurement": "W",
            "device_class": "power",
            "state_class": "measurement",
            "icon": "mdi:flash",
            "state": "{{ 1850 if is_state('input_select.laundry_test_status', 'running') else 0 }}",
        },
    ]


def _control_venue() -> Venue:
    """Return the venue that owns the helper-driven control machine."""
    return next(venue for venue in VENUES if any(m.control for m in venue.machines))


def _control_machine() -> Machine:
    """Return the helper-driven control machine."""
    return next(m for venue in VENUES for m in venue.machines if m.control)


def build_package() -> dict[str, object]:
    """Return the package as a plain mapping ready for YAML dumping."""
    control_venue = _control_venue()
    control_machine = _control_machine()
    machine_sensors: list[dict[str, object]] = []
    for venue in VENUES:
        machine_sensors.append(_venue_sensor(venue))
        machine_sensors.extend(_machine_sensor(venue, machine) for machine in venue.machines)
    machine_sensors.extend(_legacy_wash_1_sensors())

    binary_sensors: list[dict[str, object]] = [
        {
            "name": "Laundry Water Leak",
            "unique_id": "laundry_mock_water_leak",
            "device_class": "moisture",
            "icon": "mdi:water-alert",
            "state": "{{ states('input_boolean.laundry_test_leak') }}",
        },
        {
            "name": "Laundry Door",
            "unique_id": "laundry_mock_door",
            "device_class": "door",
            "icon": "mdi:door",
            "state": "{{ states('input_boolean.laundry_test_door_open') }}",
        },
        {
            "name": "Laundry Wash 1 In Use",
            "unique_id": "laundry_mock_wash_1_in_use",
            "device_class": "running",
            "icon": "mdi:washing-machine",
            "state": "{{ is_state('input_select.laundry_test_status', 'running') }}",
        },
    ]

    return {
        "input_select": {
            "laundry_test_status": {
                "name": "Laundry test status",
                "options": ["available", "running", "finished", "out_of_order"],
                "icon": "mdi:washing-machine",
            }
        },
        "input_number": {
            "laundry_test_remaining_minutes": {
                "name": "Laundry test remaining minutes",
                "min": 0,
                "max": 180,
                "step": 5,
                "unit_of_measurement": "min",
                "icon": "mdi:timer-sand",
                "mode": "slider",
            },
            "laundry_door_alert_minutes": {
                "name": "Laundry door alert after",
                "min": 0,
                "max": 120,
                "step": 1,
                "unit_of_measurement": "min",
                "icon": "mdi:door-open",
                "mode": "box",
                "initial": 5,
            },
        },
        "input_datetime": {
            "laundry_test_start_time": {
                "name": "Laundry test cycle start",
                "has_date": True,
                "has_time": True,
                "icon": "mdi:calendar-clock",
            }
        },
        "input_boolean": {
            "laundry_test_leak": {
                "name": "Laundry test water leak",
                "icon": "mdi:water-alert",
            },
            "laundry_test_door_open": {
                "name": "Laundry test door open",
                "icon": "mdi:door-open",
            },
        },
        "template": [
            {"sensor": machine_sensors},
            {"binary_sensor": binary_sensors},
            {
                "triggers": [
                    {"trigger": "time_pattern", "minutes": "/1"},
                    {
                        "trigger": "state",
                        "entity_id": [
                            "binary_sensor.laundry_door",
                            "input_number.laundry_door_alert_minutes",
                        ],
                    },
                ],
                "binary_sensor": [
                    {
                        "name": "Laundry Door Open Too Long",
                        "unique_id": "laundry_mock_door_open_too_long",
                        "device_class": "problem",
                        "icon": "mdi:door-open",
                        "state": (
                            "{% set limit = states('input_number.laundry_door_alert_minutes') | float(5) %}"
                            "{% if is_state('binary_sensor.laundry_door', 'on') %}"
                            "{{ (now() - states.binary_sensor.laundry_door.last_changed).total_seconds() >= limit * 60 }}"
                            "{% else %}false{% endif %}"
                        ),
                    }
                ],
                # Same warning, attributed to a machine: the card draws this on
                # Vask 1's tile instead of as a room-wide banner. It carries the
                # attributes the card uses to bind a warning to a machine.
                "sensor": [
                    {
                        "name": "Vask 1 Door Open Too Long",
                        "unique_id": "laundry_mock_wash_1_door_open_too_long",
                        "icon": "mdi:door-open",
                        "availability": "{{ has_value('binary_sensor.laundry_door') }}",
                        "attributes": {
                            "venue_id": control_venue.id,
                            "venue": control_venue.name,
                            "provider": "mock",
                            "provider_name": "Laundry Hub mocks",
                            "entry_id": f"mock_{control_venue.id}",
                            "account": "Mock laundromat",
                            "machine_id": control_machine.machine_id,
                            "machine_name": control_machine.name,
                            "kind": control_machine.kind,
                        },
                        "state": "{{ 'on' if is_state('binary_sensor.laundry_door_open_too_long', 'on') else 'off' }}",
                    }
                ],
            },
        ],
    }


def render() -> str:
    """Return the complete package YAML text."""
    body = yaml.safe_dump(
        build_package(),
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
        width=1000,
    )
    return HEADER + "\n" + body


def main() -> int:
    """Write or check the generated package."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit 1 when the checked-in YAML differs from the generator output",
    )
    args = parser.parse_args()

    text = render()
    if args.check:
        current = OUTPUT.read_text(encoding="utf-8") if OUTPUT.exists() else ""
        if current != text:
            print(f"{OUTPUT} is stale; run scripts/generate_laundry_mocks.py", file=sys.stderr)
            return 1
        print(f"{OUTPUT} is up to date")
        return 0

    OUTPUT.write_text(text, encoding="utf-8")
    machines = sum(len(venue.machines) for venue in VENUES)
    print(f"wrote {OUTPUT} ({len(VENUES)} rooms, {machines} machines)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
