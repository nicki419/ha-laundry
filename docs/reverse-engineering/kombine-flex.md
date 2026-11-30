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
| 104 / 240 / 241 | cancelled / order not found / order not OK | `LaundryBookingError` |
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
| `User/BookingMore3`, `/4` | — (older bookings) |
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

## What the integration implements

Confirmed and implemented:

- `User/Login3` with username/password/guid → `Session`, or a pasted session id.
- `Location/Live4` for the machine board.
- `User/Bookings3` for reservations and the account summary.
- The envelope, `Return` handling and the `&.json` URL builder, exactly.

Deliberately **not** implemented, because the native code does not contain it:

- **Booking and cancellation.** The booking screens (calendar → pass selection →
  confirm, and the machine-group flow) are web-app code. The endpoint names are
  known (`Location/Calendar3`, `User/Booking*`, `User/Order3`) but the request
  flow and parameter semantics are not in the APK, so `capabilities.booking` and
  `capabilities.cancellation` are `False` and the service raises
  `LaundryCapabilityError` with a message pointing here.
- **Payload field names.** The web app binds response JSON client-side
  (Knockout templates), so the native binaries contain no DTOs for machines or
  bookings. The provider decodes schema-adaptively: it walks the payload for
  objects carrying a name-ish key (`Name`, `MachineName`, `Title`, …) and a
  status-ish key (`State`, `Status`, `StateText`, …), normalises the value, and
  falls back to `started/ready` timestamps when a word is unknown. Tests pin the
  behaviour against fixtures in `tests/fixtures/kombine/`.
- **Balance key.** Account summary keys are likewise not fixed (`Balance`,
  `Saldo`, `Credit`, `AccountBalance`, `Amount` are accepted). First live
  response will tell us which one is real.

### What a live account would settle

1. Exact JSON for `Location/Live4` (machine array key, id fields, time encoding).
2. Which call carries the balance (`User/Bookings3` vs `User/Statement5`).
3. The booking flow: calendar → slot → confirm, and whether it books a *pass*
   (time slot) or a *machine group* (like RCO's `SetBookMachineGroup`).
4. Whether `User/Order3` is "start the machine now" (as the name suggests) and
   whether it needs a payment URL return trip (`User/Pay1`, `PayCallback`).

Until then this provider is read-only by design, not by accident.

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

### Reservation quotas are per category

`BookNew.Foot` states how many reservations are left **for that category**, so a
laundry can allow two bookings in `Vaskemaskine 2 - 6` and two more in
`Vaskemaskine 7`. The contract carries this as `ReservationRule` with a
`ReservationScope` (`category` here); providers whose laundry has one limit for
the whole room or account set `venue` or `account` instead. `limit` stays `None`
unless the vendor states a maximum — the payload only gives what is *left*.

### Still unconfirmed

The booking write itself. `BookNew` only describes the entry point; the calendar
(`Location/Calendar4|5`) and the commit call have not been exercised, so
`capabilities.booking` stays `False`. When it is implemented: a test reservation
must be cancelled again, and the quota must be re-read afterwards because the
categories are metered separately.

## Notes on the acquisition

- The Play listing is 52.3 MB; APKPure served the XAPK with the arm64 split.
  `d.apkpure.net/b/XAPK/<pkg>?version=latest` redirects to a `data.winudf.com`
  URL with a short-lived token; fetch it immediately after the redirect.
- `d.apkpure.com` and `download.apkpure.com` are Cloudflare-gated for scripted
  clients; `d.apkpure.net` is not. `apkmirror.com` and `apkfab.com` block
  datacentre IPs outright.
- APKs are not committed to this repo. Reproduce with the version above.
