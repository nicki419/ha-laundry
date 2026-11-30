# Reverse engineering: Electrolux Vision Mobile (`com.electrolux.visionmobile`)

A Java/Kotlin Android app for booking and monitoring laundry rooms. Its network
layer is a small SOAP client against an ASP.NET (`.asmx`) endpoint that each
laundry runs itself. This is the cleanest of the two targets: the decompiled
code keeps meaningful class and method names, so the API is documented end to
end.

## Evidence trail

| Item | Value |
|---|---|
| Package | `com.electrolux.visionmobile` |
| Artefact | single APK, 21,876,893 B (no app-bundle splits) |
| Code | one `classes.dex`, 6,324,796 B → 2,382 Java files |
| Extras | `libpdfium` (PDFium bindings, used to render receipts), `assets/html-*` (help pages in 8 languages) |
| Decompiler | `jadx 1.5.1` |
| Entry points | `network/ServerApi.java` (flows), `network/M5FunctionMap.java` (transport + operations), `network/SoapObject.java` (envelope), `utility/Xml*Parser.java` (response shapes) |

The service namespace hints at the actual vendor behind it: the SOAP namespace
is `http://www.rco.se/Api/Mobile` — **RCO**, a Swedish access-control and
laundry-booking vendor. "Electrolux Vision" is the branded front end.

## Transport

```java
// network/M5FunctionMap.java
public static String soapService = "http://www.rco.se/Api/Mobile";
...
HttpPost httpPost = new HttpPost(webPost);           // SystemConfiguration.postAdress
if (!webPost.toUpperCase().endsWith("/api/mobile/VisionMobile.asmx".toUpperCase()))
    throw new IllegalArgumentException();
stringEntity.setContentType("text/xml; charset=utf-8");
httpPost.addHeader("Cache-Control", "no-cache");
```

- HTTP **POST** of a SOAP 1.1 envelope to the per-laundry address, which must end
  with `/api/mobile/VisionMobile.asmx`.
- Timeout 30 s. The response is read line by line and then `fixBadString()`d —
  everything before the first `<` is stripped, which is how the app survives a
  BOM or stray output from the IIS host.
- The address is user-supplied (`SystemConfiguration.postAdress`), so the same
  integration works for any laundry running VisionMobile.

### Envelope

Built by string concatenation in `SoapObject.toString()`, with `xsi:type`
annotations per argument (`xsd:string`, `xsd:long`, `xsd:int`, `xsd:bool`):

```xml
<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
               xmlns:xsd="http://www.w3.org/2001/XMLSchema"
               xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
  <soap:Body>
    <Login xmlns="http://www.rco.se/Api/Mobile" >
      <systemname xsi:type="xsd:string">Nordre Alle Vaskeri</systemname>
      <username xsi:type="xsd:string">nick</username>
      <Password xsi:type="xsd:string">secret</Password>
    </Login>
  </soap:Body>
</soap:Envelope>
```

Note the casing: `Password` is capitalised, `systemname` and `username` are not.
`GetMachineGroups` also differs — it takes `loginGuid`, not `loginguid`. The
provider copies the vendor's exact spelling per operation; a golden test asserts
it.

## Operations

| Operation | Arguments | Returns |
|---|---|---|
| `GetSystemName` | — | system name string |
| `Login` | `systemname`, `username`, `Password` | `loginguid` (GUID string) |
| `ApiVersion` | `apiMin`, `apiMax`, `deviceType`, `appVersion` | version check |
| `GetUserData` | `loginguid` | units (`MobileUnit` → `Name`, `Index`) + pre-choices |
| `GetBookUnits` | `loginguid` | bookable units |
| `ConnectToUnit` | `loginguid`, `unitindex` | status code (selects the active unit) |
| `GetSystemDate` | `loginguid` | `yyyy-MM-dd'T'HH:mm:ss` (venue local time) |
| `GetMachineGroups` | `loginGuid` | machine groups + live status |
| `GetBookPrechoices` | `loginguid` | pre-choice list |
| `SetBookPrechoises` | `loginguid`, `prechoiseindex` | status code |
| `GetBookingCalendarDays` | `loginguid`, `startDate`, `endDate` | calendar days with passes |
| `GetBookPassStartTimes` / `GetBookPassEndTimes` / `GetBookPassFree` / `GetPassesNotBookable` | `loginguid`, `SystemDate` (deprecated) | arrays |
| `SetBookPass` | `loginguid`, `SystemDate`, `passindex` | booking row |
| `GetBookMachineGroupTypes` | `loginguid` | group types |
| `SetBookMachineGroupTypes` | `loginguid`, `typeindex` | status code |
| `GetNextBookMachineGroups` | `loginguid` | group names |
| `GetBookMachineGroupsFree` | `loginguid` | `"1"`/`"0"` per group |
| `GetCardgroupNameBookMachineGroupsFree` | `loginguid` | who booked each group |
| `GetBookMachineGroupsCountersLeft` | `loginguid` | `[bookingsLeft, totalLeft]` |
| `SetBookMachineGroup` | `loginguid`, `machinegroupindex` | `[date, name, start, end]` |
| `GetBookUserBookingCount` | `loginguid` | count |
| `GetBookUserBookings` | `loginguid`, `bookindex` | row of 5 strings |
| `DelBookUserBookings` | `loginguid`, `bookindex` | status code |
| `GetUserBalance` | `loginguid` | amount string |
| `GetBookUserInfo` | `loginguid` | free-text message lines |
| `GetAllTerminalMessageLite`, `GetOneTerminalMessageLite`, `GetTerminalMessageImage` | `loginguid`, `messageId`, `isHeaderImage` | messages / base64 image |
| `GetInformetricUrl` | `loginguid` | consumption portal URL |

## Error channel

Every `*Result` element is either data or an integer code. The app branches on
it in `ServerApi.errorParse*`:

| Code | Meaning | Integration behaviour |
|---|---|---|
| `0` | OK | success |
| `-1` | undefined error | connection error |
| `-2` | not logged in | `LaundryAuthError`, one transparent re-login, then reauth |
| `-3` | no bookings left | `LaundryBookingError(code=-3)` |
| `-4` | pass already booked | `LaundryBookingError(code=-4)` |
| `-5` | group bookable at the terminal only | `LaundryBookingError(code=-5)` |
| `-7` | unit offline | unit skipped, poll continues |

Important subtlety the tests pin: an operation may legitimately return a
**positive** integer (`GetBookUserBookingCount` → `1`). Only negatives are
errors.

## Response shapes

`GetMachineGroups` (status board) — parsed in `XmlStatusParser`:

```xml
<GetMachineGroupsResult>
  <SelectionObjectsAndObjectStatus>
    <Selection><Name>Nordre Alle 12</Name><SymbolId>1</SymbolId></Selection>
    <BookObjects>
      <BookableObjects>
        <BookObject><Name>Vask 1</Name><BookedByMe>false</BookedByMe><GroupStatus>0</GroupStatus></BookObject>
        <MachineStatus>
          <Machine>
            <MachineName>Vask 1</MachineName>
            <Status>Upptagen</Status>
            <StartTime>2026-11-30T09:00:00</StartTime>
            <ReadyTime>2026-11-30T10:30:00</ReadyTime>
          </Machine>
        </MachineStatus>
      </BookableObjects>
    </BookObjects>
  </SelectionObjectsAndObjectStatus>
</GetMachineGroupsResult>
```

Status semantics, taken from `view/utility/RowStatus.java`:

- `ReadyTime == "-"` → the machine is **started**, shown with `StartTime`.
- `ReadyTime < now` → **ended** ("finished", waiting to be emptied).
- `ReadyTime > now` → **ready in** a countdown.

The provider maps the vendor's status words first (`Ledig`/`Free` → available,
`Upptagen`/`Busy` → running, `Fel`/`Error` → out of order, plus Danish and
English equivalents) and falls back to exactly the timestamp logic above for
unknown words, so a Swedish, Danish or English installation all normalise the
same way.

`GetUserData` (units) — parsed in `XmlGetUserInfoParser`:
`MobileUnits → MobileUnit{ Name, Index, WebbAccess, ShowBooked, HasInformetric,
PreChoises → MobilePreChoise{ Name, Index } }`. `Index` is the `unitindex` for
`ConnectToUnit`.

`GetBookUserBookings` (reservations) — parsed in `BookedPass`:

```
[ "2026-11-30", "Vask 2", "18:00", "21:00", "true" ]
    date         name     start    end      mayUnbook
```

`createFromWebDataAllBookings` also accepts a one-character first field (`"1"`,
`"2"` = active now; `"3"`, `"4"` = ended) and a `"30 Nov 2026"` date form, which
the provider handles via its date/time combiner.

`GetUserBalance` → a plain amount string (`"125,50"`). Both decimal conventions
are parsed.

Times: the server returns wall-clock venue time with **no timezone**
(`yyyy-MM-dd'T'HH:mm:ss`). The provider takes a `timezone` option (default
`Europe/Copenhagen`), attaches it, and stores UTC in the model.

## Booking flow (as implemented)

Two booking models exist in this API, and the integration supports both. The
choice is driven by whether the caller asked for a specific time:

- **`start` given** → calendar/pass flow (below).
- **`start` omitted** → machine-group flow (the one the app's status screen
  drives), which books "the next free slot" for the group.

The machine-group flow:

```
GetMachineGroupTypes → SetBookMachineGroupTypes(typeindex)
GetNextBookMachineGroups + GetBookMachineGroupsFree   → per-group availability
SetBookMachineGroup(machinegroupindex)                → [date, name, start, end]
DelBookUserBookings(bookindex)                        → cancel
```

The machine group index is captured per machine in the snapshot
(`Machine.extra["group_index"]`), which is why the provider can book by the
`machine_id` a Home Assistant entity exposes.

The *pass* (time-slot) flow, used when a caller asks for a specific start time:

```
GetBookingCalendarDays(startDate, endDate)   → BookDay{ BookDate, BookPasses }
BookDayPass{ PassIndex, StartTime, EndTime, PassAvailability/Availability }
    Availability{ IsFree, IsBookable, HasAnythingBooked }
SetBookPass(SystemDate, passindex)           → status code
```

Selection rules, all enforced in code and covered by tests:

1. Only passes with `IsFree=true` **and** `IsBookable=true` are candidates.
2. If the caller supplied `duration`, candidates whose length matches are
   preferred; if none match, the remaining candidates are still allowed.
3. An exact start-time match is booked. Otherwise the nearest candidate within
   15 minutes is used; beyond that the call fails with
   `LaundryBookingError(code=-3)` rather than silently booking the wrong hour.
4. `SystemDate` is sent as venue-local `yyyy-MM-dd'T'HH:mm:ss`, and the returned
   reservation carries the slot's real start/end (UTC internally).

This matters because a "free" pass can still be unbookable (reserved for the
terminal), and because a caller who asks for 07:00 must not be handed 13:07.

## Unknowns

1. **Status vocabulary per install.** Word lists differ by locale and version;
   the timestamp fallback covers it, but a real response would let the mapping be
   exact instead of heuristic.
2. **`GroupStatus` semantics.** `0/1/2` presumably maps to free/booked/blocked;
   not used by the provider (the `BookedByMe` flag and timestamps are enough).
3. **Whether booking is enabled.** Servers can reserve all bookings for the
   terminal (`-5`); the button exists but the call can be refused, which the
   service surfaces as an error rather than retrying.
4. **`GetInformetricUrl`** (consumption dashboard) is documented but unused.
5. **Auth hardening.** Some installs may require `ApiVersion` before `Login`;
   the current provider succeeds without it on the documented path.

## Reproducing

```bash
curl -sL -o vision.apk "https://d.apkpure.net/b/APK/com.electrolux.visionmobile?version=latest"
jadx -d out/vision --no-res vision.apk
```

Fixtures in `tests/fixtures/rco/` are hand-built from the parsers above
(element names, nesting, and value shapes come from the code, not from a live
server) and are clearly synthetic: no real machine names, account numbers or
balances.
