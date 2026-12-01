# Laundry Hub

A Home Assistant integration for **communal laundries** — the shared laundry room
in your building, the laundromat down the street, the "vaskeri" your landlord
contracted. One integration, a pile of provider plugins, no server in between.

The integration itself knows nothing about any particular vendor. It defines an
object-oriented provider contract (venues, machines, states, reservations,
balance), builds Home Assistant entities and services from the provider's
declared capabilities, and ships two providers reverse-engineered from the
vendors' own Android apps.

```
Home Assistant  ──►  laundry_hub (core)  ──►  provider plugin  ──►  vendor API
                     models, coordinator,      e-vaskeri (Kombine Flex)
                     entities, services,       Electrolux Vision (RCO)
                     card, notifications       …yours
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
- **A dashboard card** — a dependency-free Lovelace card showing the machine
  board, balance and next booking, with book/cancel buttons.
- **No server, no cloud account of ours** — the integration talks to the same
  endpoints the vendor app talks to, from Home Assistant.

## Install

HACS → custom repository, or copy manually:

1. Copy `custom_components/laundry_hub` into your Home Assistant
   `config/custom_components/` directory.
2. Restart Home Assistant.
3. Settings → Devices & services → Add integration → **Laundry Hub**.
4. Pick a provider, enter your credentials, choose the laundry rooms you care
   about.

The Lovelace card is served automatically at
`/laundry_hub/laundry-hub-card.js` once the integration is set up. Add it to a
dashboard as `type: custom:laundry-hub-card`, or add the resource manually if
you prefer:

```yaml
resources:
  - url: /laundry_hub/laundry-hub-card.js
    type: module
```

## Provider status — read this before trusting a feature

| Feature | e-vaskeri (Kombine Flex) | Electrolux Vision (RCO) |
|---|---|---|
| Machine status | ✅ endpoints + envelope confirmed | ✅ confirmed, all fields |
| Balance | ✅ parsed from the account payload | ✅ confirmed |
| Bookings (read) | ✅ parsed | ✅ confirmed |
| Book a machine | ❌ not mapped — capability disabled | ✅ group flow, plus calendar pass slots when `start` is given |
| Cancel a booking | ❌ not mapped — capability disabled | ✅ `DelBookUserBookings` |
| Notifications | ✅ derived locally from state changes | ✅ derived locally |

Both clients were built by **static analysis only** of the published APKs — no
accounts, no traffic capture. Where the native code does not contain a request
flow (Kombine's webview does the booking screens), the provider says so and
refuses the action instead of guessing. Details and everything still unknown:
[`docs/reverse-engineering/`](docs/reverse-engineering/).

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

## Services

```yaml
# Book the next free slot
service: laundry_hub.book
data:
  machine_id: vask_2      # from the status sensor attributes
  venue_id: nordre_alle_12
  duration: 120           # minutes, optional
response_variable: booking

# Cancel
service: laundry_hub.cancel
data:
  reservation_id: "3"

# Poll now
service: laundry_hub.refresh
```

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

.venv/bin/python -m pytest tests/       # 92 tests, no network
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
