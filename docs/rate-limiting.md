# Polling, rate limits and backoff

This is the audit behind the default poll interval and the request budget. It
lists every recurring loop in the integration, the upstream it talks to, the
limit it is compared against, and the worst-case request rate the current
deployment can produce.

## 1. Every recurring loop

The integration is a Home Assistant custom component: one process (the Home
Assistant core), no scheduler of its own, no cron, no background worker. The
only recurring upstream traffic comes from the coordinator's poll timer and the
transport's retry loop.

| # | Loop | Where | Target | Interval | Scope |
|---|---|---|---|---|---|
| 1 | Coordinator poll (`DataUpdateCoordinator.update_interval`) | `coordinator.py:165` (`_async_update_data`), scheduled from `coordinator.py:131` (`_next_interval`) | `provider.async_fetch_snapshot()` → vendor API | `scan_interval` option, default **120 s**, min 30 s, max 3600 s; env `LAUNDRY_HUB_SCAN_INTERVAL`; ±10 % jitter per poll | per config entry (one provider account), i.e. per user; every entry in the process runs its own timer |
| 2 | Vendor session re-login | `coordinator.py:165` (one retry after `LaundryAuthError`) | Login endpoint (`User/Login4`, SOAP `Login`, portal `Default.aspx`) | at most **once per failed poll**, never on a timer | per config entry |
| 3 | Request pacer (token bucket) | `transport.py:329` (`RequestPacer.acquire`), used by `transport.py:446` (`HttpTransport.async_request`) | every upstream host | sustained **60 req/min**, burst **20**, at most **2** requests in flight; env `LAUNDRY_HUB_REQUESTS_PER_MINUTE` / `…_REQUEST_BURST` / `…_MAX_CONCURRENCY` | per **upstream host**, process-wide — two entries that share a vendor host share one bucket |
| 4 | Retry/backoff loop | `transport.py:446`, delay from `transport.py:429` (`backoff_delay`) | any upstream | up to **2 retries** per request; 2 s → 4 s exponential, capped at 60 s, `Retry-After` honoured (cap 900 s), floor 1 s | per request |
| 5 | Per-booking reservation reads | `providers/rco_vision.py:508` (`_fetch_reservations`) | `GetBookUserBookingCount`, then `GetBookUserBookings` once per booking | inside each poll | per poll, per venue |
| 6 | Kombine snapshot reads | `providers/kombine_flex.py:428` (`async_fetch_snapshot`) → `_get` at `kombine_flex.py:298` | `Location/Live5` + `User/Bookings5` | inside each poll | per poll |
| 7 | RCO snapshot reads | `providers/rco_vision.py:365` | `GetSystemDate`, `GetUserBalance`, `GetUserData`, then `ConnectToUnit` + `GetMachineGroups` (+ the booking reads above) per venue | inside each poll | per poll |
| 8 | Booking action burst | `providers/rco_vision.py:548` (`async_book`) → snapshot + `SetBookMachineGroup` **or** `GetBookingCalendarDays` + `SetBookPass`, then the coordinator's `async_request_refresh` | vendor API | user-initiated, not periodic | per user action, paced by #3 |
| 9 | Lovelace card ticker | `www/laundry-hub-card.js:176` | none — re-renders the countdown locally | 1 s | per browser tab |
| 10 | PayPerWash snapshot navigation | `providers/payperwash.py:198` (`_fetch_snapshot`) → `providers/payperwash_portal.py:465` (`PortalClient._request`) | `BookingMain.aspx`, `LoadBalance.aspx` (+ up to 5 statement pages), `BookingCalendar.aspx` | inside each poll; each page may cost one extra request per redirect | per poll |
| 11 | PayPerWash login + postbacks | `payperwash_portal.py:519` (`connect`), `_postback` at `:541` | `Default.aspx`, `TerminalSelector.aspx`, `Portal.aspx` | session open (once per poll failure) and on user actions | per config entry / per user action |

Loop 9 is listed for completeness: it is a UI repaint of cached state and sends
no request. There is no websocket reconnect loop in this repository — the
vendor sessions are plain request/response and are re-established on demand
(#2); Home Assistant owns the browser websocket.

## 2. Documented upstream limits

**Neither vendor documents a rate limit.** The evidence dossiers
(`docs/reverse-engineering/kombine-flex.md`,
`docs/reverse-engineering/rco-visionmobile.md`) were built from the shipped
APKs and the web bundle; neither contains a quota, a 429 handler, or a
`Retry-After` consumer, and the vendors publish no developer documentation for
these private mobile APIs. The same is true of the endpoints' own error
vocabularies: Kombine signals errors with a JSON `Return` code, RCO with a
SOAP `*Result` integer — HTTP 429/403 are not part of either contract.

Because there is nothing to read, the integration states its **assumption** and
enforces it client-side:

* **Assumption:** an account may sustain **60 requests per minute** (1 req/s)
  and absorb a **20-request burst** from one IP without being throttled or
  blocked. That is roughly an order of magnitude below what a phone app hits
  while a human taps through screens, and roughly two orders below typical
  per-IP WAF thresholds.
* **Safety margin:** every periodic loop must stay under **70 % of that
  assumption (42 req/min)** in its worst case.
* **HTTP semantics used when the vendor does answer with an error status:**
  `429` = slow down, `403` = block page/WAF, `502`/`503`/`504` = transient.
  `Retry-After` is honoured in both its delta-seconds and HTTP-date forms.
  A `5xx` is **not** replayed by default, because these vendors mint
  single-use booking tokens and a replay could book twice; it is logged at
  warn level, the bucket is parked for the backoff delay, and the poll
  interval supplies the retry. `LAUNDRY_HUB_RETRY_SERVER_ERRORS=1` opts into
  transport-level 5xx retries for a read-only deployment.
  Any rate limit an operator discovers in practice is entered as
  `LAUNDRY_HUB_REQUESTS_PER_MINUTE` without a code change.

## 3. Worst-case requests per minute

Prices per poll (every request costs one token):

* Kombine: `2` snapshot requests, `+1` if the session had expired → **3**.
* RCO: `3` fixed (`GetSystemDate`, `GetUserBalance`, `GetUserData`) plus, per
  venue, `ConnectToUnit` + `GetMachineGroups` + `GetBookUserBookingCount` +
  one `GetBookUserBookings` per booking → **3 + V·(3 + B)**.
* PayPerWash: a WebForms portal, so each "read" is a page postback:
  `BookingMain.aspx` + `LoadBalance.aspx` + up to `5` statement pages +
  `BookingCalendar.aspx` → **8**, plus one request per redirect the portal
  follows (normally zero, at most six per navigation).

Current deployment: one Home Assistant instance, one or two config entries
(one account each), two venues, at most four bookings per venue.

| Provider | Polls/min at 120 s | Requests/poll (V=2, B=4) | **req/min per entry** | % of 60 | Verdict |
|---|---|---|---|---|---|
| Kombine | 0.5 | 2–3 | **1.5** | 2.5 % | safe |
| RCO | 0.5 | 17 | **8.5** | 14 % | safe |
| PayPerWash | 0.5 | 8 (13 with a redirect each) | **4** (6.5) | 7 % (11 %) | safe |

Scaling the RCO entry (worst case, `B = 4`):

| Venues V | Requests/poll | At 120 s (default) | At 60 s | At 30 s (minimum) |
|---|---|---|---|---|
| 1 | 10 | 5.0 req/min (8 %) | 10 (17 %) | 20 (33 %) |
| 2 | 17 | 8.5 (14 %) | 17 (28 %) | 34 (57 %) |
| 3 | 24 | 12 (20 %) | 24 (40 %) | 48 (80 %) ⚠ |
| 4 | 31 | 15.5 (26 %) | 31 (52 %) | 62 (103 %) ⚠ |

⚠ rows exceed the 70 % line (42 req/min). They can only be reached by
*choosing* a 30 s interval for an account that sees three or more laundry
rooms — the default never gets there — and even then the token bucket caps the
real traffic at 60 req/min, so the vendor never sees the unthrottled number.
The bucket's 60 req/min is the hard ceiling (the stated assumption itself);
42 req/min is the design target for periodic loops, and the shipped defaults
sit far below it. A booking burst (snapshot 17 + 1–2 booking calls + refresh
17 ≈ 35 requests) fits inside the 20-token burst plus ~15 s of pacing.

### Several Home Assistant instances

The bucket is **per process**: two entries inside one instance share it, but two
separate installations (two hosts, or a second copy on the same NAT address) do
not coordinate. With the default RCO shape above (8.5 req/min per instance),
N independent instances sharing one vendor account and one public IP produce:

| Instances N | Combined req/min | % of 60 | Verdict |
|---|---|---|---|
| 1 | 8.5 | 14 % | safe |
| 2 | 17 | 28 % | safe |
| 3 | 25.5 | 42 % | safe |
| 4 | 34 | 57 % | safe |
| 5 | 42.5 | 71 % | ⚠ over the 70 % line |

So the default deployment is safe up to four independent instances per vendor
account/IP. Beyond that, set `LAUNDRY_HUB_REQUESTS_PER_MINUTE=60/N` on each
instance (or give each instance its own account), which is exactly why the knob
is per process rather than a constant.

## 4. What was changed

`custom_components/laundry_hub/transport.py` (new, no Home Assistant imports)
is now the only path to the network for all three providers — Kombine, RCO and
the PayPerWash WebForms portal:

* **Configurable budget and concurrency** — token bucket per upstream host,
  process-wide, plus a per-host cap on requests in flight (default 2). Polls,
  logins, page postbacks, booking calls and retries all draw from it, so a
  booking cannot outrun the poll budget and a portal navigation cannot slip
  past it.
* **Configurable intervals** — `scan_interval` (options flow),
  `requests_per_minute` and `request_timeout` (options flow), plus
  environment overrides for the whole installation.
* **Jitter** — every poll interval is spread by ±10 %
  (`LAUNDRY_HUB_POLL_JITTER`), so instances that started together drift apart.
* **Start-up stagger** — entries loaded by the same process get distinct
  start-up slots (`STARTUP_STAGGER_SLOTS` × 5 % of the interval), applied to
  each entry's first *timer-driven* poll, so periodic polls from several
  accounts do not share one tick. The initial refresh at setup is still
  immediate (Home Assistant convention); that one burst is what the shared
  bucket paces, so even a cold start never sends a herd to the vendor.
* **Backoff** — `429`/`403` raise `LaundryRateLimitedError`; both use
  exponential backoff (`2 s · 2^n`, jittered ±25 %, capped at 60 s),
  `Retry-After` honoured (capped at 900 s), and a 1 s floor so a broken
  upstream can never be tight-looped. A rate limit parks the shared bucket for
  the computed delay; the coordinator also stretches `update_interval` (warn
  log, capped at `MAX_SCAN_INTERVAL` = 1 h) and returns to the configured
  interval on the next success.
* **5xx is not replayed** — a booking postback token is good exactly once, so a
  `502/503/504` is logged at warn, parks the bucket for the backoff delay and
  is handed back to the provider (which raises `LaundryConnectionError`, and
  the poll interval supplies the retry). `LAUNDRY_HUB_RETRY_SERVER_ERRORS=1`
  opts in when the deployment is read-only.
* **Portal 403 vs block page** — `HttpTransport` takes the set of statuses that
  mean "blocked". The portal passes an empty set, because a 403 there is an
  expired session (`LaundryAuthError`), not a WAF.
* **30 s minimum interval** — `MIN_SCAN_INTERVAL` raised from 15 s to 30 s and
  the default from 60 s to 120 s.

### Knobs

| Option (UI) | Env override | Default | Range |
|---|---|---|---|
| `scan_interval` | `LAUNDRY_HUB_SCAN_INTERVAL` | 120 s | 30–3600 s |
| `requests_per_minute` | `LAUNDRY_HUB_REQUESTS_PER_MINUTE` | 60 | 1–600 |
| `request_timeout` | `LAUNDRY_HUB_REQUEST_TIMEOUT` | 20 s | 5–120 s |
| — | `LAUNDRY_HUB_REQUEST_BURST` | 20 | 1–120 |
| — | `LAUNDRY_HUB_MAX_CONCURRENCY` | 2 | 1–8 |
| — | `LAUNDRY_HUB_MAX_RETRIES` | 2 | 0–5 |
| — | `LAUNDRY_HUB_POLL_JITTER` | 0.10 | 0–0.5 |
| — | `LAUNDRY_HUB_HTTP_PACING` | on | on/off |
| — | `LAUNDRY_HUB_RETRY_SERVER_ERRORS` | off | on/off |

An option set in the UI is the per-entry value; an environment variable wins
over it, so an operator can tighten a whole installation without editing every
entry. `LAUNDRY_HUB_HTTP_PACING=off` disables waiting entirely and exists for
the test-suite and local debugging only.

## 5. Response handling

| Upstream answer | Behaviour |
|---|---|
| `429`, `403` | warn log, exponential backoff honouring `Retry-After`, retried up to `max_retries`; then `LaundryRateLimitedError` → coordinator warn log + stretched interval. The last snapshot stays in the coordinator; entities report unavailable until a poll succeeds again. |
| `502`, `503`, `504` | warn log, bucket parked for the backoff delay, **not replayed**; the provider raises `LaundryConnectionError` → `UpdateFailed` and the configured poll interval supplies the retry. `LAUNDRY_HUB_RETRY_SERVER_ERRORS=1` retries inside the transport instead. |
| Portal `403` | PayPerWash only: mapped to `LaundryAuthError`, triggering one transparent re-login (never counted as a block). |
| Other `4xx` | `LaundryConnectionError`, no retry (a 404/400 will not get better) |
| Timeout / DNS / TLS | `LaundryConnectionError`, no retry inside the transport |
| Empty body / bad JSON / bad XML | `LaundryConnectionError`, no retry |

No path logs at debug-only while failing, and no transport-level retry happens
without a delay of at least one second. The one exception is Kombine's own
account-read loop (two attempts, 0.5 s and 1.5 s) which exists for the vendor's
empty-200 quirk; it is skipped entirely for session-override and booking calls,
so a mutation is never replayed.

## 6. Tests

* `tests/test_transport.py` — Retry-After parsing (seconds and HTTP-date),
  exponential backoff and its cap, jitter bounds, 429/403 handling, the
  minimum-delay floor, 5xx being surfaced instead of replayed (and opt-in
  replay), burst vs. pacing behaviour, shared per-host buckets, settings
  clamping and env precedence, the PayPerWash portal drawing from the same
  bucket (429 → rate limit with backoff, 403 → auth error), and the JSON
  providers mapping 429/403 to `LaundryRateLimitedError` (all with an injected
  clock, no real sleeps).
* `tests/test_kombine_flex.py` — a booking postback that answers 5xx is not
  replayed and its single-use token never reaches a log line; account reads do
  still retry once.
* `tests/test_coordinator_limits.py` — interval defaults/clamping, env
  override, start-up stagger, jitter band, rate-limit backoff (with and without
  `Retry-After`, capped), recovery after the vendor answers again, and a 429
  during the transparent re-login not being misread as an auth failure.

## 7. Residual risk

If a vendor does throttle us, the sequence is: transport warns, parks the
bucket, coordinator warns and drops to at most one poll per hour, entities fall
back to their last snapshot. The remaining exposure is a shared IP with other
software using the same vendor API, which this process cannot account for —
`LAUNDRY_HUB_REQUESTS_PER_MINUTE` is the knob for that case.
