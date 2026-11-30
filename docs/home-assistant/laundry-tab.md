# Laundry tab (home screen dashboard)

The **Laundry** tab lives on the default Overview dashboard of Nick's Home Assistant
box (`192.168.87.196`), between **Home** and **Climate**. It runs on mock entities so
it is testable today, before any laundry provider is configured.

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

| Order | Card | Entities |
|---|---|---|
| 1 | Status tile (blue) | `sensor.laundry_wash_1_status` |
| 2 | Remaining time tile (amber) | `sensor.laundry_wash_1_remaining_time` |
| 3 | Cycle timing (started / expected finish) | `sensor.laundry_wash_1_start_time`, `sensor.laundry_wash_1_finish_time` |
| 4 | Alert: water leak, shown only while leaking | `binary_sensor.laundry_water_leak` |
| 5 | Alert: door left open, shown once the door has stood open past the threshold | `binary_sensor.laundry_door_open_too_long` |
| 6 | "✅ No alerts." while both alerts are clear | leak + door-open-too-long |
| 7 | History graph, last 24 h | status, power, remaining time |
| 8 | Test controls (mock only) | the six `input_*` helpers |

## Testing it

1. Open `http://192.168.87.196:8123/lovelace/laundry` (or tap **Laundry** in the tab bar).
2. **Status**: Test controls → *Laundry test status* → pick `running`, `finished`, …
   The status tile and the power history line follow (0 W unless `running`, then 1850 W).
3. **Remaining time**: drag *Laundry test remaining minutes*; the tile and the
   history line update.
4. **Timestamps**: set *Laundry test cycle start*; "Started" shows that time and
   "Expected finish" = start + remaining minutes.
5. **Leak alert**: toggle *Laundry test water leak* on → the leak card appears
   immediately; off → it goes and the "✅ No alerts." line returns.
6. **Door alert**: set *Laundry door alert after* to `0`, then toggle *Laundry test
   door open* on → the door card appears within a minute (the watchdog runs on a
   one-minute tick). Door off → the alert clears. With a non-zero threshold the
   alert only fires once the door has been open that many minutes.

## Swapping the mocks for real hardware

Once a `laundry_hub` provider (or any washer integration) is configured, replace
these entities in `laundry-tab-view.yaml` / in the dashboard UI:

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

## How the two laundry views fit together

The **Laundry** tab is the landing screen, and it opens with a single card:

- only machines that are *actually running* (plus a `3 running now` /
  `2 free / 8` summary and the room selector);
- an **All machines** button that opens the second view, *All machines*
  (`/lovelace/laundry-machines`), which carries the full board for the room.

Below the summary card the tab keeps history and the mock test controls, so a
quick check of "is anything free?" costs one glance and nothing else.

Warnings are scoped, because they answer different questions:

| Warning | Where it appears | Why |
|---|---|---|
| Door left open on a machine | chip **on that machine's tile** | it is that machine's problem; the tile is where you act |
| Machine fault (`out_of_order`) | the tile's state line | already a per-machine state |
| Water leak / room-level door | banner at the top of the card | it is a property of the room, not a machine |

Both cards take the same config, so the scoping is decided by the alert entry
itself:

```yaml
type: custom:laundry-hub-card
running_only: true                        # landing summary (omit for the full board)
all_machines_path: /lovelace/laundry-machines
alerts:
  - entity: binary_sensor.laundry_water_leak   # no `machine:` => room banner
    label: Water leak
    icon: mdi:water-alert
  - entity: sensor.vask_1_door_open_too_long
    machine: vask_1                            # => chip on Vask 1's tile
    label: Door open
    icon: mdi:door-open
```

Files: [`laundry-tab-view.yaml`](laundry-tab-view.yaml) (landing tab) and
[`laundry-machines-view.yaml`](laundry-machines-view.yaml) (full board). Both
are generated from the live dashboard, so they describe what the box actually
runs rather than an aspiration.

## The machine board shows every machine in the room

Section 1 of the view is `custom:laundry-hub-card`, not a set of hand-written
tiles. The card lists every machine that publishes a status sensor carrying
`venue_id`, `machine_id`, `kind` and `provider` attributes, and shows a laundry
room selector when the account sees more than one room (the last picked room is
remembered in the browser). With the mock package that is 8 machines for Nordre
Alle 12 and 3 for Sondre Alle 4.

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
