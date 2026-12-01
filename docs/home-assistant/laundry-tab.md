# Laundry tab (home screen dashboard)

The **Laundry** tab lives on the default Overview dashboard of Nick's Home Assistant
box (`192.168.87.196`), between **Home** and **Climate**. The checked-in view
uses two configured venues. Its lower history graph and test controls still
reference mock entities.

- Dashboard: Overview (`lovelace`), **storage mode** — the view is stored in
  `.storage/lovelace.lovelace` and was applied with the websocket command
  `lovelace/config/save`, not by editing YAML files on the HA box.
- View: `path: laundry`, `title: Laundry`, `icon: mdi:washing-machine`,
  `type: sections` (matches the Climate and Settings views).
- Files here:
  - [`laundry-tab-view.yaml`](laundry-tab-view.yaml) — the view definition (the
    comment header is documentation only; it is not stored in HA). Paste the body
    into *Edit dashboard → Raw configuration editor* under `views:`.
  - [`laundry_mocks.yaml`](laundry_mocks.yaml) — the mock package installed on the
    HA box at `/config/packages/laundry_mocks.yaml` and included from
    `configuration.yaml` via `homeassistant: packages:`.
  - [`laundry-tab-spec.md`](laundry-tab-spec.md) — the design record (dashboard
    mode, entity model, card list, swap path, known gaps).

## What the tab shows, top to bottom

| Section | Contents |
|---|---|
| Laundry rooms | Sønderborg: balance, machine board, reservations, and personal history. Odense: balance, reservations with cancellation, and the VASK grid with booking. |
| History | Existing mock history graph for the last 24 hours |
| Test controls | Existing mock helpers |

## Testing it

1. Open `/lovelace/laundry` (or tap **Laundry**).
2. Switch between **Sønderborg** and **Odense**. Only the active room’s cards
   should be visible. Refresh and check that the room stays selected.
3. Check that the Sønderborg machine board opens machine details, and that
   Odense shows no booking or cancellation controls.
4. The **Test controls** helpers still drive the mock sensors behind the lower
   **History** graph; they do not drive the real venue cards.

## Replacing the remaining mock graph

The venue cards already point to real Laundry Hub entities. To swap the mock
**History** graph for real data, use the relevant entity IDs in the dashboard:

| Mock today | Real equivalent |
|---|---|
| `sensor.laundry_wash_1_status` | `sensor.<venue>_<machine>_status` |
| `sensor.laundry_wash_1_remaining_time` | `sensor.<venue>_<machine>_remaining_time` |
| `sensor.laundry_wash_1_start_time` | timestamp of the cycle start (or keep `input_datetime`) |
| `sensor.laundry_wash_1_finish_time` | `sensor.<venue>_<machine>_finish_time` |
| `sensor.laundry_wash_1_power` | power sensor on a smart plug, if any |
| `binary_sensor.laundry_water_leak` | the real leak sensor |
| `binary_sensor.laundry_door_open_too_long` | keep as is — it works off any door sensor |

`binary_sensor.laundry_door` itself stays a plain door state; the alert intentionally
waits for the threshold so a door opened to load the machine does not shout.

Then delete the **Test controls** section from the view, and on the HA box remove
`homeassistant: packages: laundry_mocks:` from `configuration.yaml` plus
`/config/packages/laundry_mocks.yaml`, and restart core (`ha core restart`).

## Adding it by hand (storage-mode UI)

The dashboard cannot be version-controlled directly, so if the stored view is ever
lost:

1. Overview → pencil (Edit dashboard) → **+** next to the tabs → **Add view**.
2. Title `Laundry`, path `laundry`, icon `mdi:washing-machine`.
3. Edit dashboard → **⋮ → Raw configuration editor**, paste the entry from
   `laundry-tab-view.yaml` into `views:` (replacing the stub view).

## How the subtabs fit into the Laundry view

A single `custom:laundry-tabs-card` in the first section hosts the two room
stacks. Set the machine board’s `venue` in the card config; if more than one
room exists and no venue is configured, the card lists the rooms without a
selector. The history graph and mock test controls remain below the stack.

Warnings are scoped, because they answer different questions:

| Warning | Where it appears | Why |
|---|---|---|
| Door left open on a machine | chip **on that machine's tile** | it is that machine's problem; the tile is where you act |
| Machine fault (`out_of_order`) | the tile's state line | already a per-machine state |
| Water leak / room-level door | banner at the top of the card | it is a property of the room, not a machine |

The machine board scopes alerts by their config:

```yaml
type: custom:laundry-hub-card-v2
venue: ryttervaenget_28
alerts:
  - entity: binary_sensor.laundry_water_leak   # no `machine:` => room banner
    label: Water leak
    icon: mdi:water-alert
  - entity: sensor.vask_1_door_open_too_long
    machine: vask_1                            # => chip on Vask 1's tile
    label: Door open
    icon: mdi:door-open
```

## The machine board shows every machine in the configured room

The card lists machines that publish a status sensor carrying `venue_id`,
`machine_id`, `kind` and `provider` attributes. It reads a single venue; room
switching belongs to the enclosing tabs card.

Two consequences worth knowing:

- Adding a machine to a room needs no dashboard edit: a new status sensor with
  the right attributes appears in the board on the next render.
- A machine that goes offline or reports an unknown status stays visible (as
  `offline` / `unknown`) rather than disappearing, so a gap in the room is never
  mistaken for a missing tile.

The mock package behind the board is generated, not hand-written:

```bash
python3 scripts/generate_laundry_mocks.py          # rewrite laundry_mocks.yaml
python3 scripts/generate_laundry_mocks.py --check  # fail if it is stale (CI does this)
```
