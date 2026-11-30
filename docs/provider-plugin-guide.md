# Writing a provider plugin

A provider plugin teaches Laundry Hub how to talk to one vendor. It is one
Python class. If it declares its config fields and capabilities, the config
flow, entities, services, calendar and notifications all work without a line of
Home Assistant code.

The contract lives in `custom_components/laundry_hub/provider/` and has **no
Home Assistant imports** — a plugin and its tests run in plain Python.

## 1. The minimum

```python
from custom_components.laundry_hub.provider import (
    Account,
    LaundryProvider,
    Machine,
    MachineKind,
    MachineState,
    ProviderCapabilities,
    Snapshot,
    Venue,
)
from datetime import UTC, datetime, timedelta


class MyVendorProvider(LaundryProvider):
    provider_id = "my_vendor"  # stable, lowercase, underscores
    display_name = "My Vendor Laundry"
    version = "0.1.0"
    capabilities = ProviderCapabilities(
        live_status=True,
        balance=True,
        booking=False,
        cancellation=False,
    )
    config_fields = (
        {
            "key": "base_url",
            "type": "url",
            "required": True,
            "label": "Server address",
            "default": "",
        },
        {"key": "username", "type": "text", "required": True, "label": "Username"},
        {"key": "password", "type": "password", "required": True, "label": "Password"},
    )

    async def async_connect(self) -> None:
        # log in; raise LaundryAuthError on bad credentials
        ...

    async def async_fetch_snapshot(self) -> Snapshot:
        return Snapshot(
            provider_id=self.provider_id,
            fetched_at=datetime.now(UTC),
            account=Account(name="Nick", balance=None),
            venues=(Venue(id="room_a", name="Room A", provider_id=self.provider_id),),
            machines=(
                Machine(
                    id="w1",
                    name="Washer 1",
                    venue_id="room_a",
                    kind=MachineKind.WASHER,
                    state=MachineState.AVAILABLE,
                ),
            ),
            reservations=(),
        )

    async def async_close(self) -> None:
        # optional; the shared aiohttp session is not yours to close
        return None


PROVIDER_CLASS = MyVendorProvider
```

`provider_id` must be unique. `Snapshot` is a single immutable read: venues,
machines, reservations, account. The coordinator polls it on the entry's
interval, diffs machine states, and fires events + notifications.

For calendars that show group availability but not individual machine status,
leave `machines` empty and `live_status` disabled. Put the booking windows in
`Snapshot.availability` as `AvailabilityGroup` records keyed by `venue_id`;
`AvailabilitySlot` carries local, timezone-aware `start` and `end` plus `free`.
The venue's next-booking sensor exposes these groups even without a reservation.
Set `requires_private_http_session` for cookie-based authentication. Home
Assistant injects an isolated session at entry setup; a provider with this flag
must also support creating and closing its own session when config validation
passes `session=None`.

## 2. Load it — pick one

### Drop-in file (fastest)

Save the class as `config/custom_components/laundry_hub/providers/my_vendor.py`.
The registry picks up any `*.py` there (files starting with `_` are ignored) and
looks for `PROVIDER_CLASS`. No restart of Home Assistant needed beyond the
integration reload.

### Entry point package (for distribution)

Publish a wheel whose module exposes the class and register it:

```toml
[project.entry-points."laundry_hub.providers"]
my_vendor = "my_vendor_provider:MyVendorProvider"
```

`pip install` it into the Home Assistant environment and restart. Entry points
win over drop-in files, drop-ins win over bundled providers — so a site can
override a bundled provider with a local build.

### Bundled

Add the module under `custom_components/laundry_hub/providers/` and one line to
`BUILTIN_PROVIDERS` in `provider/registry.py`, plus tests. This is what the two
shipped providers do.

## 3. Declaring config fields

`config_fields` drives the config flow form and the reauth form. Supported
types:

| `type` | Rendered as | Notes |
|---|---|---|
| `text` | text field | default: `""` |
| `password` | password field | never stored outside the config entry |
| `url` | URL field | |
| `integer` | number box | optional `min`/`max` |
| `boolean` | toggle | |
| `select` | dropdown | requires `"options": [[value, label], …]` |

`required: False` makes the field optional; `default` pre-fills it; `help` is
shown as the field description. Keys are passed verbatim into the provider
constructor as `self.config`.

Keep secrets out of options — options are for polling interval, currency,
notification target and venue selection, and they are user-visible.

## 4. Capabilities

Entities and buttons are built from these flags. A provider that cannot book
must not claim it — the service would then fail at runtime instead of the
button simply not existing.

| Flag | Unlocks |
|---|---|
| `live_status` | machine sensors and binary sensors |
| `balance` | balance sensor |
| `booking` | `button.book`, `laundry_hub.book` |
| `cancellation` | `button.cancel_next_booking`, `laundry_hub.cancel` |
| `reservations_included_in_snapshot` | calendar entity, `next_booking` sensor |
| `machine_programs` | program sensor |
| `statement` | reserved for the statement service |
| `push_notifications` | reserved for vendor push |

## 5. Errors are the interface

Raise the specific exception; Home Assistant does the right thing with it.

| Exception | When | Home Assistant reaction |
|---|---|---|
| `LaundryAuthError` | bad credentials, expired session | one transparent re-login, then the reauth flow |
| `LaundryConnectionError` | unreachable, HTTP error, malformed body | `UpdateFailed`, entry retries |
| `LaundryCapabilityError` | operation not supported | `HomeAssistantError` to the caller |
| `LaundryNotFoundError` | unknown venue/machine/reservation | `HomeAssistantError` |
| `LaundryBookingError` | vendor refused the booking | `HomeAssistantError`, `code` preserved |

Never raise bare `Exception` from a provider, and never swallow an auth failure
into an empty snapshot — a silent empty board looks like "all machines free",
which is worse than an error.

## 6. Time, ids and stability

- **Time**: store aware UTC `datetime`s. If the vendor reports venue-local
  wall-clock time (many do), take a `timezone` field and convert in the provider.
- **Ids** must be stable across polls and across restarts; they become entity
  unique ids. Slugify vendor names (use `slugify()` from the provider package,
  which transliterates Nordic characters instead of dropping them), and
  disambiguate duplicates with a counter, never with an index that can shift.
- **Trailing state**: if a machine disappears from the API, omit it from the
  snapshot; the entity goes unavailable rather than fake-unknown.

## 7. Test it like the bundled providers

Tests must not touch the network. The shipped pattern is a fake session object
with `get`/`post` returning an object exposing `status`, `text()` and `json()`:

```python
class FakeResponse:
    def __init__(self, body, status=200): ...
    async def text(self): ...
    async def json(self): ...


class FakeSession:
    async def get(self, url, headers=None): ...
    async def post(self, url, data="", headers=None): ...
```

Then assert on the recorded calls:

```python
async def test_login_sends_credentials():
    session = FakeSession({"User/Login3": load_json("kombine/login.json")})
    provider = MyProvider(CONFIG, session=session)
    await provider.async_connect()
    assert "password=secret" in session.calls[0]["url"]
```

Cover at least: URL/envelope shape (golden test), auth success + failure, one
full snapshot mapping, every error code you can produce, and any date/amount
parsing quirk. See `tests/test_rco_vision.py` and `tests/test_kombine_flex.py`.

## 8. Adding a provider to this repo

1. `custom_components/laundry_hub/providers/<name>.py`
2. register it in `BUILTIN_PROVIDERS`
3. `tests/test_<name>.py` + `tests/fixtures/<name>/`
4. a dossier in `docs/reverse-engineering/<name>.md` — evidence, endpoints,
   error codes, and **what is unknown**
5. update the provider status table in `README.md`

If a feature cannot be confirmed from the vendor app, ship it disabled with a
capability flag and say so. A provider that refuses cleanly is useful; one that
guesses is a support burden.

## 9. Versioning

`PROVIDER_API_VERSION` in `provider/base.py` is bumped when the contract
changes incompatibly. Adding a dataclass field with a default, a new capability
flag, or a new optional method does not need a bump. Changing a method
signature, removing a field, or changing enum values does.
