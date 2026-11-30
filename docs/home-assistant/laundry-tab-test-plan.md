# Laundry tab — test plan and verification record

**Status:** live and verified. 2026-11-30, HA core 2026.11.3, box `192.168.87.196`.
**Design record:** `docs/home-assistant/laundry-tab-spec.md` (entity model, card list, rationale).
**Mock layer on the box:** `/config/packages/laundry_mocks.yaml` (copy in this repo beside this file).

The tab exists now and is driven entirely by mock helpers. Nothing below needs a
restart, a reinstall, or a terminal — it is all tapping on the dashboard.

---

## Where it is

- Dashboard: the default one, **Overview** (`/lovelace`). The Laundry view is the
  **second tab from the left**: `Home → Laundry → Climate → Settings`.
- URL: <https://ha.dreamsasi.de/lovelace/laundry> (or `http://192.168.87.196:8123/lovelace/laundry` on the LAN).
- Phone: open the HA app, the tab bar under the header shows the washing-machine icon.

---

## The two-minute checklist

Do it on the phone. Each step is one tap plus one look at the card.

| # | Do this (Test controls at the bottom of the tab) | Expect |
|---|---|---|
| 1 | Open the **Laundry** tab | Four blocks: *Washing machine*, *Alerts* with “✅ No alerts.”, *History*, *Test controls*. No red “Configuration error” anywhere. |
| 2 | *Laundry test status* → **running** | Status tile says `running`; History starts a running block. |
| 3 | *Laundry test remaining minutes* → **45** | Remaining tile says `45m`. |
| 4 | *Laundry test cycle start* → today, a minute ago | “Cycle timing” rows: *Started* ≈ 1 minute ago, *Expected finish* = start + remaining. |
| 5 | *Laundry test water leak* → **on**, then off | “💧 Water leak detected” appears in Alerts and the ✅ line disappears; turning it off restores ✅. |
| 6 | *Laundry door alert after* → **0**, then *Laundry test door open* → **on** | “🚪 Door left open” appears within a minute. Door off → alert clears. |

**Pass** = every row changes on screen within a second or two, without reloading
the page, and no card ever renders a red error.

**Leave it calm when you finish:** status `available`, remaining `0`, door off,
leak off, *Laundry door alert after* back to `5`.

---

## Alert rules the view actually uses

| Card | Visible when | Entity |
|---|---|---|
| 💧 Water leak detected | leak is `on` | `binary_sensor.laundry_water_leak` |
| 🚪 Door left open | door has been open **longer than** *Laundry door alert after* (watchdog re-checks every minute) | `binary_sensor.laundry_door_open_too_long` |
| ✅ No alerts. | leak `off` **and** door-not-too-long `off` | both of the above |

So a door that is merely open shows nothing; only a door left ajar past the
threshold raises the card. That is deliberate — the earlier version of the view
fired the moment the door opened, and its all-clear line then vanished while no
alert was showing.

---

## Verified on 2026-11-30 (what was actually run)

| Check | Result |
|---|---|
| `ha core check` over SSH | `Command completed successfully` (no YAML/package errors) |
| Entity references in the view | 13 distinct `entity_id`s, **13/13 resolve** in `/api/states`; none missing |
| Headless render of `/lovelace/laundry` | 4 sections, 14 cards, 3 conditional cards, **0** `hui-error-card` |
| Helper → card propagation | status `available`→`running` moved the status tile, power `0`→`1850`, remaining `0`→`45`, start/finish recomputed |
| Leak alert | leak off→on added the 💧 card; on→off removed it |
| Door alert | door open with threshold `0` → 🚪 card visible; threshold `5` with door open 2.9 min → card hidden and ✅ visible (no false alarm); threshold elapsed → card visible |
| Core logs | no `laundry` or template errors after the package loaded |

---

## Re-running the checks from a shell (optional)

```bash
haos 'ha core check'                                     # YAML/package validity
ha-api POST /api/services/input_number/set_value '{"entity_id":"input_number.laundry_test_remaining_minutes","value":45}'
ha-api POST /api/services/input_boolean/turn_on  '{"entity_id":"input_boolean.laundry_test_leak"}'
ha-api POST /api/services/template/reload                # if a template sensor looks stale after a package edit
```

The dashboard is storage-mode: save edits through the UI (**Edit dashboard**) or
the websocket `lovelace/config/save` command — never by writing
`/config/.storage/lovelace.lovelace` while core is running.

---

## Swapping the mocks for real hardware

The mock ids were named after the `laundry_hub` integration contract, so each card
is a one-line edit. Nothing else in the view changes.

| Card | Mock today | Replace with |
|---|---|---|
| Status tile | `sensor.laundry_wash_1_status` | `sensor.<venue>_<machine>_status` |
| Remaining tile | `sensor.laundry_wash_1_remaining_time` | `sensor.<venue>_<machine>_remaining_time` |
| Cycle timing – Started | `sensor.laundry_wash_1_start_time` | machine/booking start timestamp |
| Cycle timing – Expected finish | `sensor.laundry_wash_1_finish_time` | `sensor.<venue>_<machine>_finish_time` |
| History graph | `sensor.laundry_wash_1_power` | real plug/energy sensor (best-effort; any power sensor works) |
| 💧 Water leak | `binary_sensor.laundry_water_leak` | the real leak sensor |
| 🚪 Door left open | `binary_sensor.laundry_door_open_too_long` | same watchdog, fed by the real door sensor (see step 3) |

Order of work on swap day:

1. Bind the real entities on the cards above (**Edit dashboard** → edit card).
2. In `/config/packages/laundry_mocks.yaml`, point the watchdog's triggers at the
   real door entity (`binary_sensor.laundry_door` in that file is the mock) and keep
   `input_number.laundry_door_alert_minutes` as the threshold.
3. Delete the **Test controls** section from the view.
4. Delete `laundry_mocks.yaml` and its `homeassistant: packages:` entry, then
   `ha core check` and `ha core restart`.

---

## If something looks wrong

| Symptom | Likely cause |
|---|---|
| Red “Configuration error” card | the card config was edited badly (bad key or card type), not a missing entity |
| Alerts block only shows the heading | the ✅ all-clear card was deleted, or one condition entity no longer exists |
| Values frozen after a package edit | `ha-api POST /api/services/template/reload`, then `input_number.reload` |
| Tab missing on one device only | that client cached the dashboard — pull to refresh / reload the app |
