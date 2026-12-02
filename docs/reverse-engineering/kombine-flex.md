# Reverse engineering: Nortec e-vaskeri (`dk.nortec.elaundry`)

Vendor app for Danish laundry systems by **Nortec A/S**, built on the **Kombine
Flex** platform. Everything below comes from the published APK and the web
bundle the app itself ships; no account was used and no traffic was captured.

## Evidence trail

| Item | Value |
|---|---|
| Package | `dk.nortec.elaundry` ("e-vaskeri", Play Store: 100K+ installs) |
| Version analysed | 3.3.30 (published 2026-11-18) |
| Artefact | XAPK 54,859,676 B → base APK 9,951,130 B + `config.arm64_v8a.apk` 44,160,440 B + locale/density splits |
| Runtime | .NET MAUI (`Microsoft.Maui.Controls`), Mono on arm64 |
| Native libraries | `libmonodroid.so`, `libmonosgen-2.0.so`, `libassembly-store.so` (35,982,440 B), `libxamarin-app.so` |
| Managed assemblies | 403, extracted from the assembly store |
| Decompilers | `jadx 1.5.1` (dex), `ilspycmd 11.2.0.10050` on .NET SDK 10.0.115 (C#) |
| Web app | `https://e-vaskeri.dk` (Knockout + RequireJS SPA, served inside the app's WebView) |

Two dead ends worth recording:

- The Play/APKPure *base* APK is an app-bundle split and contains **no** native
  libraries — the Mono runtime and code live in `config.arm64_v8a.apk`. The base
  APK alone decompiles to framework stubs only.
- `ilspycmd` 8.2 aborts with `ArgumentException … fieldCount` on these assemblies
  because the app declares a five-component assembly version. ILSpy 11.x fixes it.

### Extracting the managed assemblies

`libassembly-store.so` is an ELF wrapper whose `payload` section holds a .NET
Android assembly store:

```
XABA header (20 B)  magic, version, entry count, index entry count, index size
index               skipped (size from the header)
descriptors         28 B each: mapping index, data offset, data size, …
name table          uint32 length + UTF-8 name, per entry
blobs               raw PE ("MZ…") or "XALZ" + uint32 index + uint32 size + LZ4 block
```

`scripts/` does not ship the extractor (it is 80 lines of throwaway), but the
format above plus `lz4.block.decompress(blob[12:], uncompressed_size=…)` is all
that is needed. Assembly names are preserved, which is how the app's own
namespaces were identified: `Kombine.Flex.Apps`, `.Apps.Shared`, `.AppBridge`,
`.Enums`, `.Apps.HybridWebView`.

## What the app actually is

A MAUI shell with a WebView. The C# code does push registration, a barcode
scanner and a native QR code; **the laundry UI itself is the mobile web app**.
Proof is in `AppSettings.cs` and `WebMessagesReceive.cs`:

```csharp
// Kombine.Flex.Apps/Kombine.Flex.Apps/AppSettings.cs
"TenantName": "Nortec",
"TenantId": 999,
"WebBaseUrl": "https://e-vaskeri.dk",
"ApiBaseUrl": "https://back-nortec.datpro2.dk",
"NotificationHubPath": "e-vaskeri"
```

```csharp
// …Handlers/WebMessagesReceive.cs
case WebMessageReceive.CurrentSessionId:
    AppSettings.WebViewCurrentSessionId = text;   // session handed over by the page
```

So the session id — not a password and not a bearer token — is the credential
every API call carries. The login form lives in the web app.

Beta settings (`appsettings.Beta.json`) point at `https://beta.e-vaskeri.dk` and
`https://back-nortec-dev.datpro2.dk`, which is how white-label installs are
likely hosted too (`back-<tenant>.datpro2.dk`).

## Transport

```csharp
// Kombine.Flex.Apps.DAL.Base/Config.cs
public readonly string BaseFormat = "&.json";

public static string BaseUrl(API method) =>
    BaseApiUrl() + method.ToString().Replace("_", "/") + "/?App=TUK&Session="
    + Instance.Session + "&";
```

Resulting request shape:

```
GET https://back-nortec.datpro2.dk/User/Login3/?App=TUK&session={session}
    &username={user}&password={pass}&language=da-DK&guid={device}
    &tick=1764490500000&native=0&.json
```

- `App=TUK` is hard-coded for this tenant.
- `tick` is a cache-buster (millisecond timestamp), `native=0` marks a browser.
- `&.json` at the end selects JSON over the legacy XML the same backend offers.

### Response envelope

```csharp
// Kombine.Flex.Apps.Dto/Root.cs
public abstract class Root {
    public int ReturnTime { get; set; }
    public ushort ServerId { get; set; }
    public string Session { get; set; }
    public ReturnTypes Return { get; set; }     // enum, see below
}
```

```json
{ "ReturnTime": 1764490500, "ServerId": 3, "Session": "…", "Return": 100, "…payload": {} }
```

`Return` is an HTTP-200 error channel. Codes that matter here:

| Code | Meaning | Integration behaviour |
|---|---|---|
| 100 / 101 / 103 | OK / OK with more / OK no data | success |
| 207 / 208 | session expired / session error | `LaundryAuthError` → reauth |
| 201 / 202 / 244 / 247 | bad password / user not found / wrong password / not a username | `LaundryAuthError` |
| 209 / 210 | location invalid / not found | `LaundryNotFoundError` |
| 104 / 106 | cancelled / booked | success for the corresponding action only |
| 240 / 241 | order not found / order not OK | `LaundryNotFoundError` / vendor error |
| 219 / 222 / 224 | authentication error / access denied / app denied | `LaundryAuthError` |

The full enum is 40+ values (`Root.ReturnTypes`); unknown codes surface as a
connection error with the number, never as a silent success.

## Endpoint surface

Recovered from the RequireJS bundle the app loads (`/common.js`, which defines
every API name and its URL template). Confirmed endpoints:

| Endpoint | Parameters (besides `App`, `session`, `tick`, `native`) |
|---|---|
| `User/Login3` | `username`, `password`, `language`, `guid` |
| `User/Logout3` | — |
| `Location/Live4`, `Location/Live5` | — (live machine board) |
| `User/Bookings3`, `/4`, `/5` | — (the user's bookings) |
| `User/BookingMore3`, `/4` | — (`/4` uses turn and per-machine action sessions on v5) |
| `User/BookingInfo1` | — |
| `Location/Calendar3`, `/4`, `/5` | `date`, `days`, `calendarid` |
| `Location/Find3`, `/4`, `/5` | `search`, `limit`, `domain` |
| `Location/OpeningHours1`, `Location/Prices1`, `Location/ChargePoints1` | — |
| `User/Statement5` | — (statement / balance history) |
| `User/Orders1`, `User/Order3`, `User/OrderReceipt3`, `User/Pay1` | `url`, … |
| `User/Code3`, `/4`, `/5`, `User/CodeSave1` | `username`, `activation`, `reason`, `type`, `code` |
| `User/Tag3`, `User/Tag4`, `User/TagNew1` | `method`, `amount`, `url`, `fullname`, `address`, `zip`, `delivery` |
| `User/Transfer3`, `/4` | `method`, `amount`, `url` |
| `User/Settings3`, `/4`, `/5` | `code`, `password`, `passwordnew1/2`, `language`, `notify*` |
| `User/ScanTag1` | `barcode` |
| `User/QrTag1`, `User/Refresh1`, `User/Hidden1`, `User/CloseAccount1` | — |
| `User/Messages1`, `User/Notifications1`, `User/Resources1` | `name`, `value`, `domain` |
| `System/Document3`, `System/Localization3` | `name`, `domain` |
| `User/StorePushNotification2` | `Token`, `Tag`, `DeviceId`, `Title`, `Body`, `TabId`, `AppIdentifier` |
| `System/PNR1` | `Token`, `Tag`, `DeviceId`, `AppIdentifier`, `Version`, `Crc` |

Push registration is the one flow that is genuinely native, and it documents
`System/PNR1` end to end, including its signature:

```csharp
Crc = Base64(HMACSHA1(ASCII(appIdentifier + token), UTF8("1805" + tag)))
```

### Personal usage and charges (`User/Statement5`)

A GET with the account session returns `Return: 100`, top-level `Currency`,
`Rate`, `Receipts`, and a `Sections` UI summary. Sanitised capture:
[`tests/fixtures/kombine/statement5.json`](../../tests/fixtures/kombine/statement5.json).

- A receipt is a daily/location group. `LocationId` matches the live board's
  location, `Title` contains a Danish date with an explicit year, and `Lines`
  holds the transactions. `LinesTotal` is the day's net charge total. Do not
  use `Payments`, `PaymentsTotal`, `Saldo` or the balance section as run charges.
- A line is `{UnitId, Time, Unit, Text, Amount, Tag, Returned}`. `Unit` is the
  machine name, `Time` is a local wall-clock charge time, `Text` is the
  programme (some dryer programmes include selected minutes), and `Amount`
  is in minor units (`1200` = `12.00 DKK`). Returned, negative, and non-machine
  lines are not runs. Compute the daily run total from accepted charges, not the
  vendor's net `LinesTotal`. Omit the run total if a run has no known price.
- There is no finish timestamp or shared run ID in a statement line. Use the
  completion notification from `User/Messages1` only when a preceding charge can
  be matched by venue, machine and time. Otherwise display the charge time and
  any programme duration without fabricating a finish. Notifications without a
  corresponding charge are unpriced.
- `User/Receipt3` and `User/Receipt4` are advertised with a `url` parameter;
  account-session requests alone returned `224` and `208`, respectively.
  `User/Orders1` returned `110`. `Location/Prices1` returned the tariff UI, not
  transaction prices. The statement is the source of personal charges.

## Initial APK-only findings

The native APK identified endpoint names and the shared envelope but did not
contain the booking UI or the payload schemas. The live observations below
supersede the initial endpoint guesses. Whether `User/Order3` starts a machine
and needs a payment return trip (`User/Pay1`, `PayCallback`) remains unconfirmed.

## Confirmed against a live account (v5 API)

The live tenant `e-vaskeri.dk` runs the **v5** API. Everything below was captured
from a real account on 2026-11-30; the fixture files in
`tests/fixtures/kombine/` are these responses with the venue and account text
replaced.

### Login is a three-step handshake

`User/Login3` answers `Return 224` for this tenant even with a correct password —
the endpoint is not enabled for the app, and a bogus password answers the same
way, which is how the endpoint itself was ruled out. The working chain is:

1. `System/App3` (no session) → anonymous session + the 67-entry `Functions` list;
2. `System/Localization3?domain=<tenant>` → same anonymous session, now bound to
   the tenant; the returned `Session` **replaces** the previous one;
3. `User/Login4?domain=<tenant>&username=…&password=…&language=da&guid=` → user
   session (`Return 100`).

Sending a placeholder `guid` (`00000000-…`) makes step 3 answer `Return 207`
(session expired), so the provider sends no `guid` at all unless it holds a real
device registration.

### Payloads are UI descriptions, not domain objects

Every data endpoint returns `Sections → Rows → Units` (or `Cells`) — the same tree
the web client renders. Names worth knowing:

| Endpoint | Shape |
| --- | --- |
| `Location/Live5` | one `Section` per room: `Name` `LiveL<locationId>`, `Title` = address; each `Row.Units[]` has `Text` (machine name), `Status` (`Fri`, `Optaget`, …), optional `Process` (`Resttid 36 minutter`) and `SVG` (`unit5/<token>`) |
| `User/Home3` | `User.Text` = account name; `Sections[]` include `Saldo` whose rows are `Columns2.Cells = [label, value]` (`"Nuværende saldo:"`, `"-12,00 kr."`), plus opening hours and the activation code |
| `User/Bookings5` | per room `Book109`: one `BookNew` row per **machine category** with `Top` (e.g. `Vaskemaskine 2 - 6`), `Foot` (`Du har 2 reservationer tilbage`), `CalendarId`, `LocationId`, `From`/`To` and `Enabled` |

The `SVG` token is the machine's stable id; the number in `Text` is what the
category labels refer to.

### The programme is only in the statement, never on the live board

`Process` is the only free-text field per machine, and for this tenant it carries
the remaining time (`Resttid 36 minutter`, `Resttid 1 time 5 minutter`) while a
machine runs and `Færdig` when it stops — no programme label at any point, for
any machine, however the run was started.

Three independent checks:

1. **The vendor client has no programme field.** The live view
   (`app/user/authenticated/app/live/live.html`) renders every section through
   `app/shared/templates/section-row.html`, whose unit tile binds exactly three
   values: `text: $data.Text` and, in the `aria-label`,
   `Text + ' ' + Status + ' ' + Process`. `common.js` (the whole SPA bundle)
   contains no other unit field, and the machine state image
   (`/download/unit5/<token>/170.svg`) is only a progress ring. So the app a
   resident uses cannot display a programme for a running machine either.
2. **`Units/*` is not a state API.** `Units/Info1`, `Info5`, `Detail1`,
   `Status1`, `Program1`, `Unit5`, `Page1` and `Show1` return SVG/PNG bytes;
   `Units/Display1` returns only `Address` and `Guid`; `Units/Live1` and
   `Units/Cmd1` an empty envelope; `Units/Action1` fails with HTTP 500
   (`Specified argument was out of the range of value`). `Location/Live4`
   answers `224` (not enabled) on this tenant. None of them describes a unit.
3. **A day of polling produced no programme.** On 2026-12-02 the integration
   polled `Location/Live5` every minute. Across 1,236 recorded samples with a
   positive remaining time (11 machines: 7 washers, 4 dryers, 35 run starts),
   the `program` sensor — fed only by `_parse_program(Process)` — was `unknown`
   in every sample, `unavailable` only during restarts. `remaining_time` counted
   down inside each run as usual.

So "programme" is not a property of the live board. Where it does exist is the
statement: every charge line's `Text` is the programme that was bought
(`Program 8, Wool, 30°C, Color, Very, Rinse`; dryers append the purchased
minutes, `Program 1, Lav, 40°C, 55 minutter`). Those lines are timestamped at
the run **start** — 2026-11-29: 18:08 charge on Vaskemaskine 3 and a
"🏁 Vaskemaskine 3 … er færdig" message at 18:54; 2026-09-25: 09:15/09:17
charges and 09:53/09:55 finish messages — which is what lets a run be matched to
a machine and to the finish notification.

`User/Statement5` is per account, so the statement labels only the account's own
runs. A neighbour's machine can never be named, and the integration must not
promise one.

### Reservation quotas are per category

`BookNew.Foot` states how many reservations are left **for that category**, so a
laundry can allow two bookings in `Vaskemaskine 2 - 6` and two more in
`Vaskemaskine 7`. The contract carries this as `ReservationRule` with a
`ReservationScope` (`category` here); providers whose laundry has one limit for
the whole room or account set `venue` or `account` instead. `limit` stays `None`
unless the vendor states a maximum — the payload only gives what is *left*.

### Booking and cancellation (verified live)

All calls are GET requests with `App=TUK&session=<token>&domain=e-vaskeri.dk&tick=<ms>&native=0&.json`.

1. With the **account session**, read `User/Bookings5` for `BookNew.CalendarId`,
   then `Location/Calendar5` with `date=YYYY-MM-DD&days=1&calendarid=<id>`.
   Match the local date/time in `Sections[].Rows[].Calendar.Days[].Turns[]`.
   Occupancy is indexed by `Calendar.Units`; `0` is free and `7` means the
   account owns that unit's turn.
2. **Multi-unit (`Type=6`):** GET `User/BookingMore4` with the turn's `Session`
   and no extra parameters. The response lists per-machine `Rows[].Book`
   actions. Select the requested machine by `Book.Infos[0]` and `Occupied=0`,
   then GET `User/BookingMore4` again with **that row's** `Book.Session`.
   The per-machine token and this endpoint were the missing pieces.
3. **Single-unit (`Type=0`):** GET `Location/Calendar5` again with the same
   `date`, `days`, and `calendarid`, replacing the API session with `Turn.Session`.
   Successful writes on both paths return **106**, not the ordinary read code 100.
4. **Cancel:** GET `User/Bookings5` with the account session. The upcoming
   reservations section has `Rows[].Book` with `Occupied=7`, a machine/time
   label, and a fresh `Book.Session`. GET `User/Bookings4` with that token and
   no extra parameters; **104** confirms cancellation. Publishing the action
   session as a reservation ID would expose it to HA, so the provider instead
   uses a stable ID derived from the venue, machine and UTC start.

No payment or app-only step was needed. A fresh `Location/Calendar4` read verifies
occupancy and `User/Bookings5` verifies the category quota.

## Notes on the acquisition

- The Play listing is 52.3 MB; APKPure served the XAPK with the arm64 split.
  `d.apkpure.net/b/XAPK/<pkg>?version=latest` redirects to a `data.winudf.com`
  URL with a short-lived token; fetch it immediately after the redirect.
- `d.apkpure.com` and `download.apkpure.com` are Cloudflare-gated for scripted
  clients; `d.apkpure.net` is not. `apkmirror.com` and `apkfab.com` block
  datacentre IPs outright.
- APKs are not committed to this repo. Reproduce with the version above.
