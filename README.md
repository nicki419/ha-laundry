# Laundry Hub

A Home Assistant integration for **communal laundries** — the shared laundry room
in your building, the laundromat down the street, the "vaskeri" your landlord
contracted. One integration, a pile of provider plugins, no server in between.

The integration itself knows nothing about any particular vendor. It defines an
object-oriented provider contract (venues, machines, states, reservations,
balance), builds Home Assistant entities and services from the provider's
declared capabilities. It ships two providers mapped from Android apps and a
provider for the Electrolux PayPerWash portal.

```
Home Assistant  ──►  laundry_hub (core)  ──►  provider plugin  ──►  vendor API
                     models, coordinator,      e-vaskeri (Kombine Flex)
                     entities, services,       Electrolux Vision (RCO)
                     card, notifications       PayPerWash (Vision Web)
```

## What you get

- **Machine status as sensors** — per machine: `status` (enum), `remaining_time`,
  `finish_time`, `program`, plus binary sensors `in_use`, `available`,
  `finished`, `needs_attention`.
- **Account balance** as a monetary sensor, with the raw provider string kept in
  the attributes.
- **Reservations** — a calendar entity per laundry room, a `next_booking`
  timestamp sensor, and `laundry_hub.book` / `laundry_hub.cancel` services with
  service responses.
- **Notifications** — cycle finished, machine became free, booking starting
  soon. Routed to any `notify.*` service, falling back to a persistent
  notification so nothing is silently lost.
- **Dashboard cards** — the machine board shows live machine status and room
  alerts; tap a tile for details. The separate balance card shows the
  account balance and current calendar month’s runs. Use the Reservations card
  to book or cancel where supported.
- **No server, no cloud account of ours** — the integration talks to the same
  endpoints the vendor app talks to, from Home Assistant.

## Install

Home Assistant 2025.1 or newer. No extra Python packages.

**With HACS** — Integrations → ⋮ → **Custom repositories**, add
`https://github.com/nicki419/ha-laundry` with category **Integration**, install
**Laundry Hub**, then restart Home Assistant. HACS installs the
`laundry_hub.zip` asset from the latest
[release](https://github.com/nicki419/ha-laundry/releases/latest).

**Manually** — copy `custom_components/laundry_hub` into your Home Assistant
`config/custom_components/` directory and restart.

Then: Settings → Devices & services → Add integration → **Laundry Hub**. Pick a
provider, enter your credentials, choose the laundry rooms you care about.

The Lovelace card is served automatically at
`/laundry_hub/laundry-hub-card.js` once the integration is set up. Add it to a
dashboard as `type: custom:laundry-hub-card`, or add the resource manually if
you prefer:

```yaml
resources:
  - url: /laundry_hub/laundry-hub-card.js
    type: module
```

### Two laundromats in one Laundry view

In the existing `laundry` view, replace `sections[0].cards` with **one** manual
card using the YAML below. Leave the view path and other sections unchanged.
The two subtabs are the only room switcher. A standalone machine board with
several rooms available must set `venue` too; it no longer picks one for you.

```yaml
type: custom:laundry-tabs-card
title: Laundry rooms
default_tab: Sønderborg
tabs:
  - name: Sønderborg
    cards:
      - type: custom:laundry-balance-card-v1
        venue: ryttervaenget_28
        entity: sensor.ryttervaenget_28_next_booking
      - type: custom:laundry-hub-card-v2
        venue: ryttervaenget_28
        title: Ryttervænget 28
        alerts:
          - entity: binary_sensor.laundry_water_leak
            label: Water leak
            icon: mdi:water-alert
          - entity: sensor.vask_1_door_open_too_long
            machine: vask_1
            label: Door open
            icon: mdi:door-open
      - type: custom:laundry-reservations-card-v1
        venue: ryttervaenget_28
      - type: custom:laundry-history-card-v1
        entity: sensor.ryttervaenget_28_next_booking
  - name: Odense
    cards:
      - type: custom:laundry-balance-card-v1
        venue: afd51_bystaevnevej_25_27
        entity: sensor.afd51_bystaevnevej_25_27_next_booking
      - type: custom:laundry-reservations-card-v1
        venue: afd51_bystaevnevej_25_27
```

`default_tab` accepts the tab name or a zero-based index. A remembered tab wins
on reload, scoped to the dashboard path and card title. Use a unique `storage_key`
for each container if you reuse the same title on a view.

The balance card accepts `venue`, `entity` (balance or next-booking sensor), or
`entry_id`; pin the venue or sensor if the entry has several rooms. It reads the
matching balance sensor and shows only runs in Home Assistant’s current calendar
month from the up-to-30 runs the provider publishes. There is no month selector;
`history_periods` are statement totals, not additional runs. In Odense, select
**VASK** on the Reservations card, then choose a free slot in the popup.
Cancel your booking from the popup or the upcoming list. The portal does not
report a remaining booking count; it enforces its own limit and the card shows
its refusal message. An unavailable slot is not necessarily occupied. To hide
booking and cancellation controls, set `read_only: true` on the Reservations
card.

### Personal laundry history (e-vaskeri)

Add the **Laundry History** card in the card picker, or add:

```yaml
type: custom:laundry-history-card-v1
# Optional when there's only one Laundry Hub history sensor:
# entity: sensor.my_laundry_next_booking
# title: Laundry history
# height: 400
```

`height` sets the scrollable run list's height (default `400px`). Use a number
in pixels or a simple CSS length such as `340px`, `22rem`, or `50vh`. The
resulting height is limited to 160–800px, and invalid values fall back to
`400px`. The title, summary note (when shown), and version footer stay outside
the list. If there are no runs, the card shows the empty message without the
fixed-height list.

The integration automatically injects a content-hashed module URL; don't add
another Lovelace resource. The card shows up to 30 personal runs for the selected
laundry, newest month first, with per-run charges and monthly subtotals for the
rows shown. It never displays the account balance. A charge can have a programme
and start time without a finish notification; unmatched notifications show
“Price unavailable” instead of an estimated price. Configure `entity` to the
room's **Next booking** sensor if you have multiple history sources. A sensor
with no upcoming bookings still carries history.

The sensor exposes `history` (machine, machine ID, appliance kind, local ISO start
and finish, duration in minutes, programme, price and currency),
`history_prices`, `history_truncated`, and `history_periods` (daily statement
`period_label`, `period_total` and `currency` for represented days). Daily
statement totals may include adjustments not shown as runs.

## Provider status — read this before trusting a feature

| Feature | e-vaskeri (Kombine Flex) | Electrolux Vision (RCO) |
|---|---|---|
| Machine status | ✅ endpoints + envelope confirmed | ✅ confirmed, all fields |
| Balance | ✅ parsed from the account payload | ✅ confirmed |
| Bookings (read) | ✅ parsed | ✅ confirmed |
| Personal history and run prices | ✅ charges from the live account statement | — not available |
| Book a machine | ✅ verified live (multi-unit and single-unit turn) | ✅ group flow, plus calendar pass slots when `start` is given |
| Cancel a booking | ✅ verified live | ✅ `DelBookUserBookings` |
| Notifications | ✅ derived locally from state changes | ✅ derived locally |

The clients were initially mapped from the published APKs; the e-vaskeri
read and write paths have since been checked against a live account. Details and open
questions: [`docs/reverse-engineering/`](docs/reverse-engineering/).

### Electrolux PayPerWash (Vision Web)

Select **Electrolux PayPerWash (Vision Web)** for a PayPerWash account whose
terminal is available in the web portal. Enter the tenant's HTTPS base URL
(e.g. `https://web.payperwash.com/PPW0160/`), portal username/password, and the
exact terminal label (e.g. `AFD51 Bystævnevej 25-27`) or its one-based position
in the terminal list. Times default to `Europe/Copenhagen`. The provider
selects the terminal after signing in; logging in alone does not scope the data.

This provider supplies a DKK balance sensor, next-booking sensor, bookings
calendar, refresh button, and a button to cancel the next booking. The
next-booking sensor also carries recent posted
transactions as `history` and the portal's current week as `groups`, a list of
`{name, slots: [{start, end, free}]}` with timezone-aware ISO timestamps.
`free: false` means the portal will not offer that slot; it does not prove a
machine is occupied. The saved portal shows a VASK grid, without a dryer-group
selector. No separate dryer grid is published without evidence of its calendar.
Live machine status and per-machine programmes are not supported. Booking uses
`laundry_hub.book` with the group name (e.g. `machine_id: VASK`) and the exact slot
start; the portal sets the slot length. Cancellation uses `laundry_hub.cancel`
with the reservation ID.

## Entities

Devices are created per laundry room, and per machine beneath it, so the UI
groups naturally and areas/automations work per machine.

| Entity | Example |
|---|---|
| `sensor.<venue>_balance` | `125.50` |
| `sensor.<venue>_available_machines` | `2` |
| `sensor.<venue>_next_booking` | timestamp |
| `sensor.<venue>_<machine>_status` | `running` |
| `sensor.<venue>_<machine>_remaining_time` | minutes |
| `sensor.<venue>_<machine>_finish_time` | timestamp |
| `binary_sensor.<venue>_<machine>_in_use` | on/off |
| `button.<venue>_<machine>_book` | provider-dependent |
| `button.<venue>_refresh` | always |
| `button.<venue>_cancel_next_booking` | provider-dependent |
| `calendar.<venue>_bookings` | your reservations |

### Subscribe to reservations in another calendar

1. In Home Assistant, open **Developer Tools → States** and find the laundry
   room's **Next booking** sensor (`sensor.<venue>_next_booking`). Copy its
   `calendar_url` attribute.
2. In your calendar app, choose **Subscribe by URL** (not a one-time import)
   and paste the URL. Each room for the same provider account points to the
   same feed, which includes reservations for all rooms on that account.

The URL uses Home Assistant's configured **external** URL first, then its
**internal** URL. If neither is configured, the attribute is the relative path
`/api/laundry_hub/calendar/<token>.ics`; prepend a Home Assistant base URL
reachable from your calendar app. Use HTTPS for subscriptions outside your home.

The URL itself is a private credential: anyone with it can read the feed
without signing in to Home Assistant. Don't post it publicly or include it in
screenshots or shared logs. The feed includes upcoming and in-progress bookings,
not ended ones, and retains the last good data if the provider goes offline.
Cancelled upcoming bookings are marked cancelled until their original end time
or 60 days after detection, whichever is sooner. The feed suggests a 15-minute
refresh interval, but your calendar app controls when it polls and how it
handles cancelled entries.

## Services

```yaml
# Book the next free slot
service: laundry_hub.book
data:
  machine_id: vask_2      # from the status sensor attributes
  venue_id: nordre_alle_12
  duration: 120           # minutes, optional
response_variable: booking

# Browse a machine or pooled group's calendar (read-only; supported providers only)
service: laundry_hub.slots
data:
  machine_id: vask_2      # or vask for Odense's VASK pool
  venue_id: nordre_alle_12
  date: "2026-12-15"     # local date at the laundry
  days: 1                # optional, 1–14 inclusive
response_variable: availability

# Cancel
service: laundry_hub.cancel
data:
  reservation_id: "3"

# Poll now
service: laundry_hub.refresh
```

`laundry_hub.slots` returns `machine_id`, `machine_name`, the provider's
`from` and `to` booking dates, and `slots` (`start`, `end`, `taken`, `mine`).
The reservations card reads this service on demand, so the machine sensor's
short slot preview doesn't limit the card's calendar.

## Events

Every provider state change is on the event bus, so you can build your own
automations without polling:

- `laundry_hub_machine_state_changed` — `machine`, `previous`, `state`
- `laundry_hub_cycle_finished`
- `laundry_hub_machine_available`
- `laundry_hub_booking_created` / `laundry_hub_booking_cancelled`

## Polling and rate limits

Neither vendor publishes a rate limit, so the integration assumes a conservative
one and enforces it itself: **60 requests per minute and a 20-request burst per
upstream host**, shared by every account that points at that host. Polls default
to every **120 s** (configurable per account, 30–3600 s) with ±10 % jitter and a
start-up stagger, so several accounts do not align.

On `429`/`403` the client backs off exponentially (honouring `Retry-After` when
present, capped at 15 min), logs at warning level, and the account's poll
interval stretches to at most one poll per hour until a poll succeeds again.
`502/503/504` are retried the same way and then reported as a normal connection
error. Nothing ever retries without at least a one-second delay.

| Knob | Where | Default |
|---|---|---|
| `scan_interval` | options flow / `LAUNDRY_HUB_SCAN_INTERVAL` | 120 s |
| `requests_per_minute` | options flow / `LAUNDRY_HUB_REQUESTS_PER_MINUTE` | 60 |
| `request_timeout` | options flow / `LAUNDRY_HUB_REQUEST_TIMEOUT` | 20 s |
| burst, retries, jitter, pacing | environment | 20, 2, 0.10, on |

The audit (every loop, its interval, the upstream limit it is compared against
and the worst-case request math) is in
[`docs/rate-limiting.md`](docs/rate-limiting.md).

## Writing a provider

A provider is one class. No Home Assistant code is required — the config flow,
entities and services are generated from what the class declares:

```python
from custom_components.laundry_hub.provider import (
    LaundryProvider,
    MachineState,
    ProviderCapabilities,
    Snapshot,
    Venue,
)


class MyLaundryProvider(LaundryProvider):
    provider_id = "my_laundry"
    display_name = "My Laundry Co"
    capabilities = ProviderCapabilities(live_status=True, balance=True)
    config_fields = (
        {"key": "username", "type": "text", "required": True, "label": "Username"},
        {"key": "password", "type": "password", "required": True, "label": "Password"},
    )

    async def async_connect(self) -> None: ...
    async def async_fetch_snapshot(self) -> Snapshot: ...


PROVIDER_CLASS = MyLaundryProvider
```

Three ways to load it, in increasing order of ceremony: drop a `.py` file into
`custom_components/laundry_hub/providers/`, publish a package exposing the
`laundry_hub.providers` entry point, or open a PR against this repo.

Full contract and pitfalls: [`docs/provider-plugin-guide.md`](docs/provider-plugin-guide.md).

## Architecture

```
custom_components/laundry_hub/
  provider/
    base.py         # public API: models, enums, capabilities, LaundryProvider ABC
    registry.py     # discovery: built-in, entry points, drop-in files
  providers/
    kombine_flex.py # Nortec e-vaskeri (dk.nortec.elaundry)
    rco_vision.py   # Electrolux Vision Mobile (com.electrolux.visionmobile)
  transport.py      # pacing, retries and backoff shared by every provider
    payperwash.py   # Electrolux PayPerWash (Vision Web)
  coordinator.py    # polling, state-transition detection, notifications
  config_flow.py    # provider-driven forms, reauth, options
  sensor.py binary_sensor.py button.py calendar.py
  services.py       # book / cancel / refresh
  frontend.py www/  # the Lovelace card
```

The provider layer has **no Home Assistant imports**, so provider plugins and
their tests run in plain Python. That is deliberate: it keeps the vendor-facing
code testable against recorded fixtures.

## Development

```bash
python -m venv .venv
.venv/bin/pip install -e ".[test]"

.venv/bin/python -m pytest tests/       # 261 tests, no network
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/python scripts/validate_integration.py
```

Every provider has fixture-based tests in `tests/fixtures/<provider>/`; no test
makes a network call. `scripts/validate_integration.py` is the local stand-in
for hassfest and checks the manifest, platform modules, translation key parity,
the `services.yaml` ↔ `services.py` contract and source hygiene.

## Legal

Unofficial. Not affiliated with Nortec, Kombine, Electrolux or RCO. The
providers speak the same APIs the vendor apps speak, using credentials you
provide for an account you own, from your own Home Assistant. Use at your own
risk; a vendor may change their API at any time, and the integration will then
fail loudly rather than silently.

MIT licensed.
