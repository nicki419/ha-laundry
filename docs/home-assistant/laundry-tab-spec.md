# Laundry tab — requirements, entity model, and card layout

**Status:** specification. This document is the design record for the Laundry tab
on Nick's Home Assistant home screen. The view itself is implemented by the
sibling task `t_ea89b590` (it landed while this spec was being written, see §4.3
for the one card that still needs changing); the mock entity layer described in
§3 is live on the box.

**Inspection date:** 2026-11-30, HA core 2026.11.x, box `192.168.87.196`.

---

## 0. What the inspection established

| Question | Answer | How verified |
|---|---|---|
| Which dashboard is the home screen? | The **default dashboard**, `title: Overview`, `url_path: /lovelace`. Its first view (`default_view`, title "Home") is what the phone opens on. Views of that dashboard are the tabs at the top. | `GET /api/config` → `lovelace` dashboard; `/config/.storage/lovelace_dashboards` lists exactly two dashboards: `lovelace` (Overview) and `map` (Map). |
| YAML-mode or storage-mode? | **Storage mode.** No `lovelace:` key in `configuration.yaml`, no `ui-lovelace.yaml`, no `dashboards/*.yaml`. Config lives in `/config/.storage/lovelace.lovelace`. | `cat /config/configuration.yaml`; `ls /config` (no lovelace yaml); `.storage/lovelace.lovelace` (9.8 kB, `key: lovelace.lovelace`). |
| Where does a new view go? | Appended to `data.config.views[]` of that store — **not** a new file on disk, and not a new sidebar dashboard. | see §1 |
| Are there any real laundry entities? | **No.** Zero washer/dryer/leak/door/remaining-time entities exist. | `GET /api/states` (511 entities) filtered for laundry/wash/dry/vask/leak/door/vibration/power/energ/plug/outlet/machine/remaining/cycle: the only hits are heating (`*_climate_heating_power`), light scene (`script.cycle_light_brightness`), and the fairy-light smart plug (`sensor.fairy_lights_power`, `switch.fairy_lights`). |
| Is the `laundry_hub` integration installed? | **No.** Nothing in `/config/custom_components/` matches it (bambu_lab, better_thermostat, localtuya, plant_diary, scheduler, techniclor_cga, technicolor_cga). | `ls /config/custom_components`; no `laundry_hub` config entry in `/api/config/config_entries`/`.storage/core.config_entries`. |
| Existing helpers that could be reused? | None laundry-related. `input_boolean.{guest_home,party_mode,winter}`, five comfort temperatures, `input_number.brightness_level_bedroom`. | `.storage/input_boolean`, `.storage/input_number`, `.storage/input_datetime` (empty). |

Consequence: the tab cannot bind to hardware today. It binds to a mock layer
that is shaped like the `laundry_hub` entity contract (this repo), so swapping in
real entities later is a card-by-card substitution, not a redesign.

---

## 1. (a) Dashboard location and view key

**File:** `/config/.storage/lovelace.lovelace` — key `lovelace.lovelace`,
`data.config.views[]`. Storage mode, so **never edit that file while core is
running** (core holds the dashboard in memory and writes over the file). Save
through the websocket API or the UI.

**View to add (already present):**

| Property | Value |
|---|---|
| `path` | `laundry` → URL `https://ha.dreamsasi.de/lovelace/laundry` |
| `title` | `Laundry` (exact string, becomes the tab label) |
| `icon` | `mdi:washing-machine` |
| `type` | `sections`, `max_columns: 3` — matches the Climate and Settings tabs, both `sections`; only the Home tab is masonry |
| Position in `views[]` | index 1, directly after `default_view` (second tab from the left) |

Current tab order: `Home` → `Laundry` → `Climate` → `Settings`.

**How to save it (storage mode):**

- websocket: `{"type": "lovelace/config/save", "config": {...}}` with the
  *complete* config object (all views); `url_path` is omitted for the default
  dashboard. The command sends a full replace, not a patch. One-shot client:
  `~/.hermes/skills/devops/homeassistant-admin/scripts/ha_ws.py`.
- UI alternative: open `/lovelace` → **Edit dashboard** → **+** (Add view) →
  paste the view YAML into the raw editor. Note the dashboard is in storage mode,
  so a `ui-lovelace.yaml` file would be ignored — do not create one, and do not
  switch the dashboard to YAML mode.

---

## 2. (b) Entity inventory — `entity_id` → label → source

All fifteen live entities are **mock** (source = `template`/`input_*` helpers in
package `laundry_mocks`). Column "replaced by" is the swap target.

### 2.1 Machine state (what the cards read)

| entity_id | Label | Source | Replaced by |
|---|---|---|---|
| `sensor.laundry_wash_1_status` | Laundry Wash 1 Status | mock — template ← `input_select.laundry_test_status` | `sensor.<venue>_<machine>_status` (enum, `laundry_hub`) |
| `sensor.laundry_wash_1_remaining_time` | Laundry Wash 1 Remaining Time (min, `duration`) | mock — template ← `input_number.laundry_test_remaining_minutes` | `sensor.<venue>_<machine>_remaining_time` |
| `sensor.laundry_wash_1_start_time` | Laundry Wash 1 Start Time (`timestamp`) | mock — template ← `input_datetime.laundry_test_start_time` | machine/plug `started_at` (or integration attribute) |
| `sensor.laundry_wash_1_finish_time` | Laundry Wash 1 Finish Time (`timestamp`) | mock — template = start + remaining | `sensor.<venue>_<machine>_finish_time` |
| `sensor.laundry_wash_1_power` | Laundry Wash 1 Power (W, `power`) | mock — 1850 while status `running`, else 0 | smart-plug power sensor, e.g. `sensor.washer_plug_power` |
| `binary_sensor.laundry_wash_1_in_use` | Laundry Wash 1 In Use (`running`) | mock — status == `running` | `binary_sensor.<venue>_<machine>_in_use` |

### 2.2 Safety / alerts

| entity_id | Label | Source | Replaced by |
|---|---|---|---|
| `binary_sensor.laundry_water_leak` | Laundry Water Leak (`moisture`) | mock — template ← `input_boolean.laundry_test_leak` | Zigbee water-leak sensor (none paired today) |
| `binary_sensor.laundry_door` | Laundry Door (`door`) | mock — template ← `input_boolean.laundry_test_door_open` | Zigbee contact sensor on the washer door |
| `binary_sensor.laundry_door_open_too_long` | Laundry Door Open Too Long (`problem`) | mock — trigger-based template: door open for longer than `input_number.laundry_door_alert_minutes` | same template, fed by the real door sensor — keeps working unchanged |

### 2.3 Test controls (mock-only, delete when hardware lands)

| entity_id | Label | Range / options | Purpose |
|---|---|---|---|
| `input_select.laundry_test_status` | Laundry test status | `available`, `running`, `finished`, `out_of_order` | drives status, in-use, power |
| `input_number.laundry_test_remaining_minutes` | Laundry test remaining minutes | 0–180, step 5, min | drives remaining time and hence finish time |
| `input_datetime.laundry_test_start_time` | Laundry test cycle start | date + time | "started at" value |
| `input_number.laundry_door_alert_minutes` | Laundry door alert after | 0–120, step 1, min, initial 5 | door-open alert threshold; 0 = fire immediately |
| `input_boolean.laundry_test_leak` | Laundry test water leak | on/off | leak alert |
| `input_boolean.laundry_test_door_open` | Laundry test door open | on/off | door state and door-open alert |

### 2.4 State vocabulary

The mock `input_select` offers four of the seven states in
`laundry_hub.provider.base.MachineState`:

```
available · reserved · running · finished · out_of_order · offline · unknown
```

`reserved`, `offline` and `unknown` are not in the mock options. They are not
needed for the tab to work, but on swap day extend the `input_select` options to
all seven so the status tile and the history graph can be previewed in every
state the integration can produce.

---

## 3. (c) Exact YAML for the mock layer

### 3.1 `configuration.yaml` — the only edit outside the package

```yaml
# Laundry tab mocks (test-only stand-ins, see packages/laundry_mocks.yaml).
# Remove this block and the package file once real laundry entities exist.
homeassistant:
  packages:
    laundry_mocks: !include packages/laundry_mocks.yaml
```

This is a new top-level `homeassistant:` key, so loading it needed one
`ha core restart`. Afterwards, edits inside the package reload without a restart
(`input_number.reload`, `template.reload` — both confirmed to re-read the file).

### 3.2 `/config/packages/laundry_mocks.yaml` (verbatim, as deployed)

```yaml
# Laundry tab mocks — test-only stand-ins for the Laundry dashboard view.
#
# Why: no laundry_hub provider is configured on this HA instance yet, so the
# Laundry view binds to these template sensors instead of real machine entities.
# They follow the laundry_hub entity naming (sensor.<venue>_<machine>_*) so the
# swap is a one-line-per-card edit:
#
#   sensor.laundry_wash_1_status          -> sensor.<venue>_<machine>_status
#   sensor.laundry_wash_1_remaining_time  -> sensor.<venue>_<machine>_remaining_time
#   sensor.laundry_wash_1_start_time      -> input_datetime / sensor from your machine
#   sensor.laundry_wash_1_finish_time     -> sensor.<venue>_<machine>_finish_time
#   sensor.laundry_wash_1_power           -> sensor.<machine>_power (real plug)
#   binary_sensor.laundry_water_leak      -> your leak sensor
#   binary_sensor.laundry_door            -> your door sensor
#
# The input_* helpers below are the test controls (Laundry tab -> "Test controls").
# Delete this file and its `homeassistant: packages:` entry once real hardware is in.

input_select:
  laundry_test_status:
    name: Laundry test status
    options:
      - available
      - running
      - finished
      - out_of_order
    icon: mdi:washing-machine

input_number:
  laundry_test_remaining_minutes:
    name: Laundry test remaining minutes
    min: 0
    max: 180
    step: 5
    unit_of_measurement: min
    icon: mdi:timer-sand
    mode: slider

  # How long the door may stand open before the "door left open" alert fires.
  # Set it to 0 while testing to make the alert trip immediately.
  laundry_door_alert_minutes:
    name: Laundry door alert after
    min: 0
    max: 120
    step: 1
    unit_of_measurement: min
    icon: mdi:door-open
    mode: box
    initial: 5

input_datetime:
  laundry_test_start_time:
    name: Laundry test cycle start
    has_date: true
    has_time: true
    icon: mdi:calendar-clock

input_boolean:
  laundry_test_leak:
    name: Laundry test water leak
    icon: mdi:water-alert
  laundry_test_door_open:
    name: Laundry test door open
    icon: mdi:door-open

template:
  - sensor:
      - name: Laundry Wash 1 Status
        unique_id: laundry_mock_wash_1_status
        icon: mdi:washing-machine
        state: "{{ states('input_select.laundry_test_status') }}"

      - name: Laundry Wash 1 Remaining Time
        unique_id: laundry_mock_wash_1_remaining_time
        unit_of_measurement: min
        device_class: duration
        state_class: measurement
        icon: mdi:timer-sand
        state: "{{ states('input_number.laundry_test_remaining_minutes') | int(0) }}"

      - name: Laundry Wash 1 Start Time
        unique_id: laundry_mock_wash_1_start_time
        device_class: timestamp
        icon: mdi:clock-start
        availability: >-
          {{ states('input_datetime.laundry_test_start_time')
             not in ('unknown', 'unavailable', '') }}
        state: >-
          {% set start = as_datetime(states('input_datetime.laundry_test_start_time')) %}
          {{ start.replace(tzinfo=now().tzinfo).isoformat() }}

      - name: Laundry Wash 1 Finish Time
        unique_id: laundry_mock_wash_1_finish_time
        device_class: timestamp
        icon: mdi:clock-end
        availability: >-
          {{ states('input_datetime.laundry_test_start_time')
             not in ('unknown', 'unavailable', '') }}
        state: >-
          {% set start = as_datetime(states('input_datetime.laundry_test_start_time')).replace(tzinfo=now().tzinfo) %}
          {% set minutes = states('input_number.laundry_test_remaining_minutes') | int(0) %}
          {{ (start + timedelta(minutes=minutes)).isoformat() }}

      - name: Laundry Wash 1 Power
        unique_id: laundry_mock_wash_1_power
        unit_of_measurement: W
        device_class: power
        state_class: measurement
        icon: mdi:flash
        state: "{{ 1850 if is_state('input_select.laundry_test_status', 'running') else 0 }}"

  - binary_sensor:
      - name: Laundry Water Leak
        unique_id: laundry_mock_water_leak
        device_class: moisture
        icon: mdi:water-alert
        state: "{{ states('input_boolean.laundry_test_leak') }}"

      - name: Laundry Door
        unique_id: laundry_mock_door
        device_class: door
        icon: mdi:door
        state: "{{ states('input_boolean.laundry_test_door_open') }}"

      - name: Laundry Wash 1 In Use
        unique_id: laundry_mock_wash_1_in_use
        device_class: running
        icon: mdi:washing-machine
        state: "{{ is_state('input_select.laundry_test_status', 'running') }}"

  # "Door left open" needs elapsed time, so this one is trigger-based: it is
  # re-evaluated every minute and whenever the door or the threshold changes.
  - triggers:
      - trigger: time_pattern
        minutes: "/1"
      - trigger: state
        entity_id:
          - binary_sensor.laundry_door
          - input_number.laundry_door_alert_minutes
    binary_sensor:
      - name: Laundry Door Open Too Long
        unique_id: laundry_mock_door_open_too_long
        device_class: problem
        icon: mdi:door-open
        state: >-
          {% set limit = states('input_number.laundry_door_alert_minutes') | float(5) %}
          {% if is_state('binary_sensor.laundry_door', 'on') %}
            {{ (now() - states.binary_sensor.laundry_door.last_changed).total_seconds() >= limit * 60 }}
          {% else %}
            false
          {% endif %}
```

Design notes:

- **No `now()`-only sensors.** The state templates are pure functions of helper
  values, so they never need a ticker. Only the door-open watchdog is
  trigger-based, because "how long has it been open" needs the clock; it uses a
  one-minute `time_pattern` plus state triggers on the door and the threshold.
- **Timestamps carry a timezone.** `input_datetime` is naive local time; both
  timestamp sensors attach `now().tzinfo` before emitting ISO 8601, otherwise HA
  logs the timestamp as 1 h off in winter (Copenhagen is UTC+1).
- **`unique_id` on every template entity**, so the entity registry keeps the
  entity through reloads and the ids do not drift.
- **State vocabulary** is copied from `MachineState` in
  `custom_components/laundry_hub/provider/base.py` (which is why the mock says
  `available`, not `idle`).

---

## 4. (d) Ordered card list

View `laundry`, `type: sections`, `max_columns: 3`, four grid sections. Order is
top to bottom on the phone; the first section is what the tab opens on.

### 4.1 Intended content

| # | Section | Card | Binds to | Purpose |
|---|---|---|---|---|
| 1 | Washing machine | `heading` "Washing machine" (`heading_style: title`, `mdi:washing-machine`) | — | section title |
| 2 | Washing machine | `tile` "Status" (`color: blue`) | `sensor.laundry_wash_1_status` | current machine state at a glance |
| 3 | Washing machine | `tile` "Remaining" (`color: amber`) | `sensor.laundry_wash_1_remaining_time` | minutes left |
| 4 | Washing machine | `entities` "Cycle timing" | `sensor.laundry_wash_1_start_time` (Started), `sensor.laundry_wash_1_finish_time` (Expected finish) | start / finish timestamps |
| 5 | Alerts | `heading` "Alerts" (`mdi:alert-outline`) | — | section title |
| 6 | Alerts | `conditional` → `markdown` "💧 Water leak detected" | `binary_sensor.laundry_water_leak` = `on` | leak alarm, hidden when dry |
| 7 | Alerts | `conditional` → `markdown` "🚪 Door left open" | `binary_sensor.laundry_door_open_too_long` = `on` | door-left-open alarm, hidden until the threshold elapses |
| 8 | Alerts | `conditional` → `markdown` "✅ No alerts." | leak = `off` **and** door-open-too-long = `off` | explicit all-clear, so a quiet tab never looks broken |
| 9 | History | `heading` "History" (`mdi:chart-timeline-variant`) | — | section title |
| 10 | History | `history-graph`, `hours_to_show: 24` | `sensor.laundry_wash_1_status`, `sensor.laundry_wash_1_power`, `sensor.laundry_wash_1_remaining_time` | 24 h of state, power and countdown |
| 11 | Test controls | `heading` "Test controls" (`mdi:cog-play`) | — | section title |
| 12 | Test controls | `markdown` note | — | says the helpers drive the cards and the package file is the source |
| 13 | Test controls | `entities` | `input_select.laundry_test_status`, `input_number.laundry_test_remaining_minutes`, `input_datetime.laundry_test_start_time`, `input_number.laundry_door_alert_minutes`, `input_boolean.laundry_test_leak`, `input_boolean.laundry_test_door_open` | the five/six knobs used to exercise every card |

### 4.2 Layout rationale

- Status first, then time, then timestamps: the question "can I put washing in?"
  is answered by card 2 in under a second.
- Alerts above history but below status: an alarm must be visible without
  scrolling, but the tab must still open on the appliance, not on an empty alert
  block.
- `conditional` cards render nothing at all when false, so the Alerts section
  collapses to just its heading plus the ✅ line in the normal case.
- History last-but-one, test controls last: test controls are a development aid
  and get deleted on swap day, and nothing above them may depend on them.

### 4.3 The one card that does not yet match this spec

Card 7 currently binds `binary_sensor.laundry_door`, so it fires the instant the
door opens. It must bind `binary_sensor.laundry_door_open_too_long`:

```yaml
- type: conditional
  conditions:
    - condition: state
      entity: binary_sensor.laundry_door_open_too_long
      state: "on"
  card:
    type: markdown
    content: "## 🚪 Door left open\nClose the washing machine door."
```

and card 8's conditions must test the same entity, not `binary_sensor.laundry_door`.
Card 13 should also list `input_number.laundry_door_alert_minutes`; it was added
with the watchdog.

---

## 5. Swap path: mock → real

**Prerequisites for the integration route** (nothing of this exists on the box yet):

1. Copy `custom_components/laundry_hub` from this repo into `/config/custom_components/`
   on the HA box, restart core, and add the integration with a provider account
   (e-Kombine Flex or RCO/Electrolux Vision) — that needs credentials Nick has to
   supply through the config flow, not through chat.
2. The integration only creates entities for venues/machines the account can see;
   the machine ids come from the provider, so the final ids are
   `sensor.<venue>_<machine>_*` with the provider's slugs.

**Substitution table** (edit the card YAML, nothing else):

| Mock | Real |
|---|---|
| `sensor.laundry_wash_1_status` | `sensor.<venue>_<machine>_status` |
| `sensor.laundry_wash_1_remaining_time` | `sensor.<venue>_<machine>_remaining_time` |
| `sensor.laundry_wash_1_finish_time` | `sensor.<venue>_<machine>_finish_time` |
| `sensor.laundry_wash_1_start_time` | plug/appliance `started_at`, or keep an `input_datetime` written by an automation |
| `sensor.laundry_wash_1_power` | the smart plug's power sensor |
| `binary_sensor.laundry_wash_1_in_use` | `binary_sensor.<venue>_<machine>_in_use` |
| `binary_sensor.laundry_water_leak` | Zigbee leak sensor (`device_class: moisture`) |
| `binary_sensor.laundry_door` | Zigbee contact sensor (`device_class: door`) |
| `binary_sensor.laundry_door_open_too_long` | keep as is — the template works off any door sensor |

Delete the mock `input_*` helpers, the test-controls section, and the
`homeassistant.packages` entry in the same change, then restart core once.

Note on the repo's own card: `custom:laundry-hub-card` (served at
`/laundry_hub/laundry-hub-card.js`) renders the integration's machine board and
book/cancel buttons. It is *not* a drop-in replacement for this tab — it needs
integration entities — but once `laundry_hub` is installed it can replace cards
2–4 and the history graph as one card.

---

## 6. Test script (under two minutes)

1. Open `/lovelace/laundry` (tab **Laundry**). Status tile says `available`, remaining `0`, alerts show "✅ No alerts.".
2. Test controls → status `running`, remaining `45`. Status tile → `running`, remaining → `45`, Expected finish = start + 45 min, power graph starts a 1850 W block.
3. Test controls → leak **on**. "💧 Water leak detected" appears; ✅ line disappears. Leak **off** → reverses.
4. Test controls → door alert threshold `0`, door open **on**. Within a minute "🚪 Door left open" appears. Door **off** → alert clears.
5. History card shows the state/power steps from 2–4.
6. Reset: status `available`, remaining `0`, leak/door off, threshold back to `5`.

---

## 7. Verification performed for this spec

- `ha core check` → `Command completed successfully.` after the package change.
- Loaded with `input_number.reload` + `template.reload` (no restart); both new
  entities appeared: `input_number.laundry_door_alert_minutes` = `5.0`,
  `binary_sensor.laundry_door_open_too_long` = `off`.
- Full chain exercised through the REST API: status `running` + remaining `45` →
  `binary_sensor.laundry_wash_1_in_use` `on`, power `1850`,
  start `2026-11-30T10:58:52+00:00`, finish `2026-11-30T11:43:52+00:00`
  (= local 11:58:52 + 45 min, correct timezone); leak mock `on` →
  `binary_sensor.laundry_water_leak` `on`; threshold `0` + door `on` →
  `binary_sensor.laundry_door_open_too_long` `on` within one tick; everything
  reset to the idle state afterwards.
- Dashboard store read back after the sibling task saved it: views are
  `default_view`, `laundry` (`type: sections`), `climate`, `settings`.

---

## 8. Known gaps (accepted for a mock, in priority order)

1. **Remaining time is a manual slider**, and finish time is *derived* from it, so
   dragging the slider moves the expected finish. A real machine fixes both ends;
   for the mock this is the only way to test any remaining value on demand.
2. **No notification path.** The leak card only shouts if the tab is open. A real
   install wants an `automation` on `binary_sensor.laundry_water_leak` →
   `notify.*`. Out of scope here (the tab is the deliverable), one automation away.
3. **One machine only.** No dryer. Adding one means copying the `wash_1` block
   with `wash_2`/`dryer` ids and a second section; the ids are the only thing that
   changes.
4. **Power is a flat 1850 W** while running — the mock has no load curve, so the
   history graph is a step, not a curve.
5. **Status sensor has no `device_class: enum` / `options`.** The tile shows the
   raw string (`available`) rather than a translated label. Optional upgrade:
   add `device_class: enum` and the seven `MachineState` options.
6. **Test controls are visible on the tab.** Intentional while testing; delete
   section 4 on swap day.
