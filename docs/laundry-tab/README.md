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
  - [`view.yaml`](view.yaml) — the view definition (the comment header is
    documentation only; it is not stored in HA). Paste the body into
    *Edit dashboard → Raw configuration editor* under `views:`.
  - [`mocks.yaml`](mocks.yaml) — the mock package installed on the HA box at
    `/config/packages/laundry_mocks.yaml` and included from `configuration.yaml`
    via `homeassistant: packages:`.

## What the tab shows, top to bottom

| Order | Card | Entities |
|---|---|---|
| 1 | Status tile (blue) | `sensor.laundry_wash_1_status` |
| 2 | Remaining time tile (amber) | `sensor.laundry_wash_1_remaining_time` |
| 3 | Cycle timing (started / expected finish) | `sensor.laundry_wash_1_start_time`, `sensor.laundry_wash_1_finish_time` |
| 4 | Alert: water leak, shown only while leaking | `binary_sensor.laundry_water_leak` |
| 5 | Alert: door left open, shown only while open | `binary_sensor.laundry_door` |
| 6 | "✅ No alerts." while both alerts are clear | same two binary sensors |
| 7 | History graph, last 24 h | status, power, remaining time |
| 8 | Test controls (mock only) | the five `input_*` helpers |

## Testing it

1. Open `http://192.168.87.196:8123/lovelace/laundry` (or tap **Laundry** in the tab bar).
2. **Status**: Test controls → *Laundry test status* → pick `running`, `finished`, …
   The status tile and the power history line follow (0 W unless `running`, then 1850 W).
3. **Remaining time**: drag *Laundry test remaining minutes*; the tile and the
   history line update.
4. **Timestamps**: set *Laundry test cycle start*; "Started" shows that time and
   "Expected finish" = start + remaining minutes.
5. **Alerts**: toggle *Laundry test water leak* on → the leak card appears
   immediately; toggle it off and *Laundry test door open* on → the door card
   appears. With both off the "✅ No alerts." line returns.

## Swapping the mocks for real hardware

Once a `laundry_hub` provider (or any washer integration) is configured, replace
these entities in `view.yaml` / in the dashboard UI:

| Mock today | Real equivalent |
|---|---|
| `sensor.laundry_wash_1_status` | `sensor.<venue>_<machine>_status` |
| `sensor.laundry_wash_1_remaining_time` | `sensor.<venue>_<machine>_remaining_time` |
| `sensor.laundry_wash_1_start_time` | timestamp of the cycle start (or keep `input_datetime`) |
| `sensor.laundry_wash_1_finish_time` | `sensor.<venue>_<machine>_finish_time` |
| `sensor.laundry_wash_1_power` | power sensor on a smart plug, if any |
| `binary_sensor.laundry_water_leak` | the real leak sensor |
| `binary_sensor.laundry_door` | the real door sensor |

Then delete the **Test controls** section from the view, and on the HA box remove
`homeassistant: packages: laundry_mocks:` from `configuration.yaml` plus
`/config/packages/laundry_mocks.yaml`, and restart core (`ha core restart`).

## Adding it by hand (storage-mode UI)

The dashboard cannot be version-controlled directly, so if the stored view is ever
lost:

1. Overview → pencil (Edit dashboard) → **+** next to the tabs → **Add view**.
2. Title `Laundry`, path `laundry`, icon `mdi:washing-machine`.
3. Edit dashboard → **⋮ → Raw configuration editor**, paste the entry from
   `view.yaml` into `views:` (replacing the stub view).
