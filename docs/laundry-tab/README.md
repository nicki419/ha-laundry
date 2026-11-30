# Laundry tab (home screen dashboard)

The **Laundry** tab lives on the default Overview dashboard of Nick's Home Assistant
box (`192.168.87.196`), between **Home** and **Climate**. It runs on mock entities so
it is testable today, before any laundry provider is configured.

- Dashboard: Overview (`lovelace`), **storage mode** — the view is stored in
  `.storage/lovelace.lovelace` and was applied with the websocket command
  `lovelace/config/save`, not by editing YAML files on the HA box.
- View: `path: laundry`, `title: Laundry`, `icon: mdi:washing-machine`,
  `type: sections` (matches the Climate and Settings views).
- Machine board: `custom:laundry-hub-card` (source in this repo at
  `custom_components/laundry_hub/www/laundry-hub-card.js`; served on the box from
  `/local/community/laundry-hub-card/laundry-hub-card.js` and registered under
  Settings → Dashboards → Resources).
- Files here:
  - [`view.yaml`](view.yaml) — the view definition (the comment header is
    documentation only; it is not stored in HA). Paste the body into
    *Edit dashboard → Raw configuration editor* under `views:`.
  - `../home-assistant/laundry_mocks.yaml` — the generated mock package installed
    on the HA box at `/config/packages/laundry_mocks.yaml` and included from
    `configuration.yaml` via `homeassistant: packages:`. Regenerate it with
    `python3 scripts/generate_laundry_mocks.py`; do not hand-edit it.

## What the tab shows, top to bottom

| Order | Card | Content |
|---|---|---|
| 1 | Laundry Hub machine board | every machine in the selected room (Nordre Alle 12: 6 washers + 2 dryers; Sondre Alle 4: 3 washers), a laundry-room selector, free/total count, balance and the next booking |
| 2 | Alerts | water leak, door left open past the threshold, or "✅ No alerts." |
| 3 | History | last 24 h of every mock status plus the Vask 1 power/remaining pair |
| 4 | Test controls (mock only) | the `input_*` helpers; status/remaining drive Vask 1 |

The board reads Home Assistant states, not the mock package directly: any status
sensor that carries `venue_id`, `machine_id`, `kind` and `provider` attributes is
listed under its room. The mock status sensors publish exactly the attributes the
`laundry_hub` integration publishes, so swapping mocks for real entities needs no
card change.

## Testing it

1. Open `http://192.168.87.196:8123/lovelace/laundry` (or tap **Laundry** in the tab bar).
2. **All machines**: the board lists 8 tiles for Nordre Alle 12. Use the
   **Laundry room** selector to switch to Sondre Alle 4 — the board becomes its
   3 washers.
3. **Status**: Test controls → *Laundry test status* changes Vask 1 in the board
   (the other machines keep their fixed mock states). The power history line
   follows (0 W unless `running`, then 1850 W).
4. **Remaining time**: drag *Laundry test remaining minutes*; Vask 1's countdown
   and the history line update.
5. **Alerts**: toggle *Laundry test water leak* on → the leak card appears
   immediately. Toggle it off, set *Laundry door alert after* to `0` and turn
   *Laundry test door open* on → the door card appears after the next minute
   tick. With both clear the "✅ No alerts." line returns.

## Swapping the mocks for real hardware

Once a `laundry_hub` provider (or any washer integration) is configured, the
machine board keeps working as long as the status sensors carry the provider
attributes. The remaining mock-only cards map as follows:

| Mock today | Real equivalent |
|---|---|
| `sensor.laundry_wash_1_remaining_time` | `sensor.<venue>_<machine>_remaining_time` |
| `sensor.laundry_wash_1_start_time` | timestamp of the cycle start (or keep `input_datetime`) |
| `sensor.laundry_wash_1_finish_time` | `sensor.<venue>_<machine>_finish_time` |
| `sensor.laundry_wash_1_power` | power sensor on a smart plug, if any |
| `binary_sensor.laundry_water_leak` | the real leak sensor |
| `binary_sensor.laundry_door` | the real door sensor |
| `binary_sensor.laundry_door_open_too_long` | keep the template, fed by the real door sensor |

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
4. Settings → Dashboards → Resources → add
   `/local/community/laundry-hub-card/laundry-hub-card.js` as a JavaScript module.
