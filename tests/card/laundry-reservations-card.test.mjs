/**
 * Unit tests for the laundry-reservations card.
 *
 * Same approach as the machine card: the real card script runs inside a
 * `node:vm` context with a tiny DOM shim, so CI needs nothing but Node.
 *
 * Run with: node --test tests/card/laundry-reservations-card.test.mjs
 */

import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";
import { calendarDayKey, dateTimeSettings, laundryDateTime } from "../../custom_components/laundry_hub/www/laundry-date-time.js";

const HERE = dirname(fileURLToPath(import.meta.url));
const CARD_PATH = join(HERE, "..", "..", "custom_components", "laundry_hub", "www", "laundry-reservations-card.js");
// The vm script harness gets the real module's imports via its sandbox.
const CARD_SOURCE = readFileSync(CARD_PATH, "utf8").replace(
  'import { calendarDayKey, dateTimeSettings, laundryDateTime } from "./laundry-date-time.js";', "",
);

class FakeNode {
  constructor(attrs = new Map()) {
    this.listeners = new Map();
    this._attrs = attrs;
  }

  getAttribute(name) {
    return this._attrs.has(name) ? this._attrs.get(name) : null;
  }

  addEventListener(type, handler) {
    this.listeners.set(type, handler);
  }

  fire(type, event) {
    const handler = this.listeners.get(type);
    if (handler && !this._tag?.includes(" disabled")) return handler(event);
  }
}

class FakeShadowRoot {
  constructor() {
    this._html = "";
    this._buttons = [];
  }

  set innerHTML(value) {
    this._html = String(value);
    this._buttons = [...this._html.matchAll(/<button\b[^>]*>/g)].map((match) => {
      const tag = match[0];
      const attrs = new Map();
      for (const attr of tag.matchAll(/([a-z-]+)="([^"]*)"/g)) attrs.set(attr[1], attr[2]);
      const node = new FakeNode(attrs);
      node._tag = tag;
      return node;
    });
  }

  get innerHTML() {
    return this._html;
  }

  _matching(selector) {
    const attr = selector.match(/^button\[(data-[\w-]+)\]$/)?.[1];
    if (!attr) return [];
    return this._buttons.filter((button) => button._attrs.has(attr));
  }

  querySelector(selector) { return this._matching(selector)[0]; }

  querySelectorAll(selector) {
    return this._matching(selector);
  }
}

class FakeBase {
  constructor() {
    this.shadowRoot = null;
    this._attrs = new Map();
  }

  attachShadow() {
    this.shadowRoot = new FakeShadowRoot();
    return this.shadowRoot;
  }

  getAttribute(name) {
    return this._attrs.get(name);
  }
}

class FakeOverlay extends FakeShadowRoot {
  style = {};
  remove() { this.parentNode.children = this.parentNode.children.filter((child) => child !== this); }
}

// node:vm uses the process timezone, not the Home Assistant fixture's.
process.env.TZ = "UTC";

function loadCard(now = "2026-11-30T12:00:00Z") {
  const tags = {};
  const document = new FakeNode();
  document.removeEventListener = (type) => document.listeners.delete(type);
  document.createElement = () => new FakeOverlay();
  document.body = { children: [], appendChild(node) { this.children.push(node); node.parentNode = this; } };
  class FakeDate extends Date {
    constructor(...args) { super(...(args.length ? args : [now])); }
    static now() { return new this().getTime(); }
  }
  const context = vm.createContext({
    console,
    Date: FakeDate, calendarDayKey, dateTimeSettings, laundryDateTime,
    Math,
    JSON,
    Map,
    Set,
    Number,
    String,
    Boolean,
    Object,
    Array,
    HTMLElement: FakeBase,
    document,
    customElements: {
      get: (name) => tags[name],
      define: (name, klass) => {
        tags[name] = klass;
      },
    },
    window: { customCards: [], setInterval: () => 1, clearInterval: () => {} },
  });
  vm.runInContext(CARD_SOURCE, context, { filename: CARD_PATH });
  return { Card: tags["laundry-reservations-card-v1"], tags, document };
}

const VENUE = "ryttervaenget_28";

function machineState(machineId, name, state, extra = {}) {
  return {
    state,
    attributes: {
      provider: "kombine_flex",
      provider_name: "e-vaskeri",
      entry_id: "entry1",
      venue_id: VENUE,
      venue: "Ryttervænget 28",
      account: "Ryttervænget 8 C I",
      machine_id: machineId,
      machine_name: name,
      kind: extra.kind || "washer",
      booking_available: extra.booking_available !== false,
      slots: extra.slots || [],
      history: [],
    },
  };
}

function quotaState(entityId, label, remaining, machineIds, extra = {}) {
  return {
    state: String(remaining),
    attributes: {
      provider: "kombine_flex",
      entry_id: "entry1",
      venue_id: VENUE,
      venue: "Ryttervænget 28",
      category: label,
      scope: "category",
      remaining,
      limit: null,
      enabled: true,
      exhausted: remaining <= 0,
      machine_ids: machineIds,
      booking_window: { from: "2026-11-30", to: "2026-12-01" },
      ...extra,
    },
  };
}

function baseStates() {
  return {
    "sensor.ryttervaenget_28_balance": {
      state: "-12.0",
      attributes: {
        provider: "kombine_flex", entry_id: "entry1", venue_id: VENUE,
        venue: "Ryttervænge​t 28", account: "Ryttervænget 8 C I",
        balance: "-12.00", balance_display: "-12.00 DKK",
      },
    },
    "sensor.ryttervaenget_28_available_machines": {
      state: "9",
      attributes: { provider: "kombine_flex", entry_id: "entry1", venue_id: VENUE, venue: "Ryttervænget 28" },
    },
    "sensor.ryttervaenget_28_machines": {
      state: "11",
      attributes: { provider: "kombine_flex", entry_id: "entry1", venue_id: VENUE, venue: "Ryttervænge​t 28" },
    },
    "sensor.ryttervaenget_28_next_booking": {
      state: "2026-12-05T10:00:00+00:00",
      attributes: {
        provider: "kombine_flex", entry_id: "entry1", venue_id: VENUE, venue: "Ryttervæn​get 28",
        bookings: [
          { id: "res-1", machine: "Vaskemaskine 3", start: "2026-12-05T10:00:00+00:00",
            end: "2026-12-05T12:00:00+00:00", can_cancel: true },
          { id: "res-2", machine: "Vaskemaskine 7", start: "2026-12-06T08:00:00+00:00",
            end: "2026-12-06T10:00:00+00:00", can_cancel: false },
        ],
      },
    },
    "sensor.ryttervaenget_28_vaskemaskine_3_status": machineState("washers-3", "Vaskemaskine 3", "available", {
      slots: [
        { start: "2099-01-01T08:00:00+00:00", end: "2099-01-01T10:00:00+00:00", taken: false },
        { start: "2099-01-01T10:00:00+00:00", end: "2099-01-01T12:00:00+00:00", taken: true },
      ],
    }),
    "sensor.ryttervaenget_28_vaskemaskine_7_status": machineState("washers-7", "Vaskemaskine 7", "running", {
      slots: [
        { start: "2099-01-02T08:00:00+00:00", end: "2099-01-02T10:00:00+00:00", taken: false },
      ],
    }),
    "sensor.ryttervaenget_28_vaskemaskine_2_6_reservations_left": quotaState(
      "sensor.ryttervaenget_28_vaskemaskine_2_6_reservations_left", "Vaskemaskine 2 - 6", 2, ["washers-3"],
    ),
    "sensor.ryttervaenget_28_vaskemaskine_7_reservations_left": quotaState(
      "sensor.ryttervaenget_28_vaskemaskine_7_reservations_left", "Vaskemaskine 7", 0, ["washers-7"],
    ),
  };
}

const TURN = "2026-11-30T16:00:00+00:00";
const turn = (start = TURN, taken = false, mine = false) => ({ start, end: start, taken, mine });

function renderCard(states = baseStates(), config = {}, mock, hass = {}, now) {
  const { Card, document } = loadCard(now);
  const card = new Card();
  const calls = [];
  let booked = false;
  card.setConfig({ type: "custom:laundry-reservations-card", ...config });
  card.hass = { ...hass, states, callService: async (domain, service, data, target, notify, returnResponse) => {
    calls.push({ domain, service, data, returnResponse });
    if (mock) return mock(service, data);
    if (service === "book") booked = true;
    if (service === "slots") return { response: {
      from: "2026-11-30", to: "2026-12-01", slots: data.date === "2026-11-30"
        ? [turn(TURN, booked, booked), turn("2026-11-30T18:00:00+00:00", true)] : [],
    } };
  } };
  const open = (id = "washers-3") => card.shadowRoot.querySelectorAll("button[data-machine]")
    .find((button) => button.getAttribute("data-machine") === id).fire("click");
  return { card, calls, document, open };
}

// -- rendering ------------------------------------------------------------
test("upcoming reservations are listed with a cancel button", () => {
  const { card } = renderCard();
  const html = card.shadowRoot.innerHTML;
  assert.ok(html.includes("Upcoming"), "heading");
  assert.ok(html.includes("Vaskemaskine 3"), "first reservation");
  assert.ok(html.includes("Vaskemaskine 7"), "second reservation");
  assert.equal((html.match(/data-cancel=/g) || []).length, 2, "one cancel per reservation");
  assert.ok(/data-cancel="res-2"[^>]*disabled/.test(html), "a reservation that cannot be cancelled is disabled");
});

const copenhagen = { config: { time_zone: "Europe/Copenhagen" }, locale: { language: "en-GB" } };

test("Odense books the pooled VASK group from the shared popup and cancels in both places", async () => {
  const venue = "afd51_bystaevnevej_25_27";
  const attrs = { provider: "payperwash", entry_id: "odense", venue_id: venue };
  const start = "2026-12-01T07:00:00+01:00";
  const end = "2026-12-01T11:00:00+01:00";
  const id = `${venue}:VASK:2026-12-01T07:00`;
  const bookings = [{ id, machine: "VASK", start, end, can_cancel: true }];
  const states = { ...baseStates(),
    [`sensor.${venue}_next_booking`]: { state: start, attributes: { ...attrs, bookings } },
    [`sensor.${venue}_vask_reservations_left`]: { state: "unknown", attributes: {
      ...attrs, category: "VASK", scope: "venue", enabled: true, exhausted: false,
      machine_ids: [], booking_group_id: "vask", booking_timezone: "Europe/Copenhagen",
    } },
  };
  let booked = true;
  const { card, calls, document, open } = renderCard(states, { venue }, (service, data) => {
    if (service === "cancel") booked = false;
    if (service === "book") booked = true;
    if (service === "slots") return { response: {
      from: "2026-12-01", to: "2026-12-06", has_next: true,
      slots: [
        { start, end, taken: booked, mine: booked, ...(booked ? { reservation_id: id } : {}) },
        { start: end, end: "2026-12-01T15:00:00+01:00", taken: true, mine: false },
      ],
    } };
  }, copenhagen, "2026-12-01T01:00:00Z");
  const html = card.shadowRoot.innerHTML;
  assert.equal(card.shadowRoot.querySelectorAll("button[data-machine]").length, 1);
  assert.doesNotMatch(html, /data-book=|reservations left|<select\b|No machines are assigned/);
  await open("vask");
  const [overlay] = document.body.children;
  assert.match(overlay.innerHTML, /role="dialog"[^>]*aria-label="VASK"/);
  assert.match(overlay.innerHTML, /Yours/);
  assert.match(overlay.innerHTML, /class="slot-state">Unavailable/);
  await overlay.querySelector("button[data-cancel]").fire("click");
  assert.match(overlay.innerHTML, /Free/);
  await overlay.querySelector("button[data-book]").fire("click");
  assert.equal(document.body.children.length, 0);
  assert.match(card.shadowRoot.innerHTML, /Reserved VASK/);
  await card.shadowRoot.querySelector("button[data-cancel]").fire("click");
  const group = { machine_id: "vask", venue_id: venue, entry_id: "odense" };
  const cancel = { reservation_id: id, venue_id: venue, entry_id: "odense" };
  assert.deepEqual(calls.filter(({ service }) => service === "book").map(({ data }) => ({ ...data })), [{ ...group, start }]);
  assert.deepEqual(calls.filter(({ service }) => service === "cancel").map(({ data }) => ({ ...data })), [cancel, cancel]);
  assert.ok(calls.filter(({ service }) => service === "slots").every(({ data }) =>
    data.machine_id === group.machine_id && data.venue_id === venue && data.entry_id === group.entry_id));
});

test("Odense's popup can advance past the first portal week and stops at the last page", async () => {
  const venue = "afd51_bystaevnevej_25_27";
  const states = { [`sensor.${venue}_vask_reservations_left`]: { state: "unknown", attributes: {
    provider: "payperwash", entry_id: "odense", venue_id: venue, category: "VASK",
    machine_ids: [], booking_group_id: "vask", booking_timezone: "Europe/Copenhagen",
  } } };
  const { calls, document, open } = renderCard(states, { venue }, (_service, data) => ({ response: {
    from: "2026-11-30", to: data.date === "2026-12-06" ? "2026-12-06" : "2026-12-07",
    has_next: data.date !== "2026-12-08",
    slots: data.date === "2026-12-08" ? [] : [turn(`${data.date}T15:00:00+01:00`)],
  } }), copenhagen, "2026-12-06T12:00:00Z");
  await open("vask");
  const [overlay] = document.body.children;
  assert.doesNotMatch(overlay.querySelector("button[data-next]")._tag, /disabled/);
  await overlay.querySelector("button[data-next]").fire("click");
  assert.match(overlay.innerHTML, /type="date" value="2026-12-07"/);
  await overlay.querySelector("button[data-next]").fire("click");
  assert.deepEqual(calls.map(({ data }) => data.date), ["2026-12-06", "2026-12-07", "2026-12-08"]);
  assert.match(overlay.innerHTML, /type="date" value="2026-12-07"/);
  assert.match(overlay.querySelector("button[data-next]")._tag, /disabled/);
  assert.match(overlay.innerHTML, /class="slot-state">Free/);
});

test("a read-only venue shows only upcoming bookings, never action controls or machine sections", () => {
  const venue = "afd51_bystaevnevej_25_27";
  const id = `sensor.${venue}_next_booking`;
  const attributes = { provider: "payperwash", entry_id: "odense", venue_id: venue,
    venue: "AFD51 Bystævnevej 25-27", account: "123456789", bookings: [] };
  const states = { ...baseStates(), [id]: { state: "unknown", attributes } };
  const config = { venue, read_only: true };
  const render = () => renderCard(states, config, undefined, copenhagen, "2026-11-30T12:00:00Z")
    .card.shadowRoot.innerHTML.replace(/<style>[\s\S]*?<\/style>/, "");
  assert.match(render(), /No upcoming reservations/);
  assert.doesNotMatch(render(), /class="quota|data-machine|data-cancel|<button\b|<select\b/);

  attributes.bookings.push({ id: "ppw", machine: "VASK", start: "2026-12-01T07:00:00Z",
    end: "2026-12-01T11:00:00Z", can_cancel: false });
  const html = render();
  assert.match(html, /class="(?:account|venue)">AFD51 Bystævnevej 25-27<\/span>/);
  assert.doesNotMatch(html, /123456789/);
  assert.match(html, /VASK[\s\S]*08:00–12:00/);
  assert.doesNotMatch(html, /Vaskemaskine 3|class="quota|data-machine|data-cancel|<button\b|<select\b/);
});

for (const [season, now, date, start, end, expected] of [
  ["winter", "2026-11-30", "2026-12-01", "16:00", "18:00", "Tue 1 Dec 17:00–19:00"],
  ["summer DST", "2026-07-13", "2026-07-14", "15:00", "17:00", "Tue 14 Jul 17:00–19:00"],
]) {
  test(`upcoming reservations use Home Assistant's timezone in ${season}`, () => {
    assert.equal(new Intl.DateTimeFormat().resolvedOptions().timeZone, "UTC");
    const states = baseStates();
    states[`sensor.${VENUE}_next_booking`].attributes.bookings = [{
      id: "local-turn", start: `${date}T${start}:00Z`, end: `${date}T${end}:00Z`,
    }];
    const { card } = renderCard(states, {}, undefined, copenhagen, `${now}T12:00:00Z`);
    assert.ok(card.shadowRoot.innerHTML.includes(`>${expected}</span>`));
  });
}

test("upcoming reservations use the local day for Today and rerender when the timezone changes", () => {
  const states = baseStates();
  states[`sensor.${VENUE}_next_booking`].attributes.bookings = [{
    id: "local-turn", start: "2026-12-01T00:00:00Z", end: "2026-12-01T02:00:00Z",
  }];
  const { card } = renderCard(states, {}, undefined, copenhagen, "2026-11-30T23:30:00Z");
  assert.match(card.shadowRoot.innerHTML, />Today 01:00–03:00<\/span>/);
  card.hass = { states, locale: copenhagen.locale };
  assert.match(card.shadowRoot.innerHTML, />Tue 1 Dec 00:00–02:00<\/span>/);
});

test("calendar displays slot times and the window label in Home Assistant's locale", async () => {
  const states = baseStates();
  states[`sensor.${VENUE}_vaskemaskine_2_6_reservations_left`].attributes.booking_timezone = "UTC";
  const start = "2026-12-01T06:00:00Z";
  const { card, document, open, calls } = renderCard(states, {}, (service, data) => ({ response: {
    from: "2026-11-30", to: "2026-12-01", slots: data.date === "2026-12-01"
      ? [{ ...turn(start), end: "2026-12-01T08:00:00Z" },
        { ...turn("2026-12-01T23:00:00Z", true), end: "2026-12-02T01:00:00Z" }] : [],
  } }), copenhagen);
  await open();
  const [overlay] = document.body.children;
  assert.equal(calls.at(-1).data.date, "2026-12-01");
  assert.match(overlay.innerHTML, /type="date" value="2026-12-01"/);
  assert.match(overlay.innerHTML, /Bookable until 1 Dec 2026/);
  assert.match(overlay.innerHTML, /class="time">07:00–09:00</);
  assert.match(overlay.innerHTML, /class="time">00:00–02:00</);
  await overlay.querySelector("button[data-book]").fire("click");
  assert.match(card.shadowRoot.innerHTML, /Reserved Vaskemaskine 3 at Tue 1 Dec 07:00\./);
});

test("quota counts appear in section headers, not in the chip row", () => {
  const { card } = renderCard();
  const html = card.shadowRoot.innerHTML;
  assert.doesNotMatch(html, /DKK|kr\.|,-/, "no currency anywhere on the card");
  assert.doesNotMatch(html, /Saldo/i, "no balance label anywhere on the card");
  const [, chips] = html.match(/<div class="chips">([\s\S]*?)<\/div>/);
  assert.match(chips, /9 free \/ 11/, "free machines chip");
  assert.doesNotMatch(chips, /Vaskemaskine 2 - 6|Vaskemaskine 7/);
  assert.equal([...chips.matchAll(/class="chip"/g)].length, 1, "only the free machines chip");

  const headers = [...html.matchAll(/<div class="quota-head">([\s\S]*?)<\/div>/g)];
  assert.equal(headers.length, 2);
  assert.match(headers[0][1], /Vaskemaskine 2 - 6<\/span>\s+<span[^>]*>2 reservations left<\/span>/);
  assert.match(headers[1][1], /Vaskemaskine 7<\/span>\s+<span[^>]*>No reservations left<\/span>/);
});

test("omits the chip row when either machine count is missing", () => {
  for (const suffix of ["available_machines", "machines"]) {
    const states = baseStates();
    delete states[`sensor.${VENUE}_${suffix}`];
    const { card } = renderCard(states);
    assert.doesNotMatch(card.shadowRoot.innerHTML, /class="chips"/, `missing ${suffix}`);
  }
});

test("each quota is its own section with its own machines", () => {
  const { card } = renderCard();
  const html = card.shadowRoot.innerHTML;
  // Machines are grouped under their quota, not in one flat list.
  const sections = [...html.matchAll(/<div class="quota">/g)].map((match) => match.index);
  const [firstQuota, secondQuota] = sections;
  assert.equal(sections.length, 2, "two sections found");
  const machine3 = html.indexOf('data-machine="washers-3"');
  const machine7 = html.indexOf('data-machine="washers-7"');
  assert.ok(machine3 > firstQuota && machine3 < secondQuota, "machine 3 sits in its own category");
  assert.ok(machine7 > secondQuota, "machine 7 sits in its own category");
});

test("one remaining reservation uses the singular", () => {
  const states = baseStates();
  states["sensor.ryttervaenget_28_vaskemaskine_2_6_reservations_left"].state = "1";
  const { card } = renderCard(states);
  assert.match(card.shadowRoot.innerHTML, /Vaskemaskine 2 - 6<\/span>\s+<span[^>]*>1 reservation left<\/span>/);
});

test("machine click opens one body overlay; slots never appear inline", async () => {
  const { card, document, open, calls } = renderCard();
  assert.doesNotMatch(card.shadowRoot.innerHTML, /data-book=/);
  assert.equal(document.body.children.length, 0);
  await open();
  assert.equal(document.body.children.length, 1);
  const [overlay] = document.body.children;
  assert.match(overlay.style.cssText, /position:fixed/);
  assert.match(overlay.innerHTML, /<style>/);
  assert.match(overlay.innerHTML, /Vaskemaskine 3/);
  assert.match(overlay.innerHTML, /class="[^"]*slot taken"[^>]*disabled/);
  assert.match(overlay.innerHTML, /Bookable until/i);
  assert.equal(calls[0].returnResponse, true);
  assert.equal(calls[0].data.date, "2026-11-30");
});

test("pages one day at a time, stops at both bounds, and Escape closes", async () => {
  const { document, open, calls } = renderCard();
  await open();
  const [overlay] = document.body.children;
  assert.match(overlay.innerHTML, /data-prev[^>]*disabled/);
  await overlay.querySelector("button[data-next]").fire("click");
  assert.match(overlay.innerHTML, /data-next[^>]*disabled/);
  assert.match(overlay.innerHTML, /No turns/);
  await overlay.querySelector("button[data-prev]").fire("click");
  assert.deepEqual(calls.map((c) => c.data.date), ["2026-11-30", "2026-12-01", "2026-11-30"]);
  assert.equal(document.body.children.length, 1);
  document.fire("keydown", { key: "Escape" });
  assert.equal(document.body.children.length, 0);
  assert.equal(document.listeners.has("keydown"), false);
});

test("opens on the first free day, beyond the sensor preview", async () => {
  const states = baseStates();
  states["sensor.ryttervaenget_28_vaskemaskine_2_6_reservations_left"].attributes.booking_window.to = "2026-12-15";
  const { document, open, calls } = renderCard(states, {}, (_, data) => ({ response: {
    from: "2026-11-30", to: "2026-12-15", slots: data.date === "2026-12-01"
      ? [turn("2026-12-10T16:00:00+00:00"), turn("2026-12-11T16:00:00+00:00")] : [],
  } }));
  await open();
  assert.deepEqual(calls.map(({data}) => [data.date, data.days]), [["2026-11-30", 1], ["2026-12-01", 14]]);
  assert.match(document.body.children[0].innerHTML, /data-start="2026-12-10T16/);
  assert.doesNotMatch(document.body.children[0].innerHTML, /data-start="2026-12-11T16/);
});

test("a running machine can still open its calendar but an exhausted quota blocks booking", async () => {
  const { card, document, open } = renderCard();
  assert.match(card.shadowRoot.innerHTML, /data-state="running"[^>]*>[\s\S]*?Vaskemaskine 7[\s\S]*?running/);
  await open("washers-7");
  const html = document.body.children[0].innerHTML;
  assert.match(html, /cancel one above to free a slot/);
  assert.match(html, /data-start=[^>]*disabled/);
});

test("the close button, backdrop, and disconnect remove the overlay", async () => {
  const { card, document, open } = renderCard();
  await open();
  document.body.children[0].querySelector("button[data-close]").fire("click");
  assert.equal(document.body.children.length, 0);
  await open();
  document.body.children[0].querySelector("button[data-backdrop]").fire("click");
  assert.equal(document.body.children.length, 0);
  await open();
  card.disconnectedCallback();
  assert.equal(document.body.children.length, 0);
});

test("a provider without booking says so instead of showing dead buttons", () => {
  const states = baseStates();
  states["sensor.ryttervaenget_28_vaskemaskine_3_status"] = machineState("washers-3", "Vaskemaskine 3", "available", {
    booking_available: false, slots: [],
  });
  const { card } = renderCard(states);
  assert.ok(card.shadowRoot.innerHTML.includes("not available from this provider"));
});

test("a single room-wide quota renders as one section", () => {
  const states = baseStates();
  delete states["sensor.ryttervaenget_28_vaskemaskine_2_6_reservations_left"];
  delete states["sensor.ryttervaenget_28_vaskemaskine_7_reservations_left"];
  states["sensor.ryttervaenget_28_room_reservations_left"] = quotaState(
    "sensor.ryttervaenget_28_room_reservations_left", "Whole room", 4, ["washers-3", "washers-7"],
    { scope: "venue" },
  );
  const { card } = renderCard(states);
  const html = card.shadowRoot.innerHTML;
  assert.equal((html.match(/class="quota"/g) || []).length, 1, "one section for a venue-wide limit");
  assert.ok(html.includes("4 reservations left"));
});

test("a quota sensor without a venue name still attaches to its venue", () => {
  // Real quota sensors carry venue_id and category but no `venue` attribute;
  // dropping them made the card render only the upcoming list.
  const states = baseStates();
  const quota = states["sensor.ryttervaenget_28_vaskemaskine_2_6_reservations_left"];
  delete quota.attributes.venue;
  const { card } = renderCard(states);
  const html = card.shadowRoot.innerHTML;
  assert.equal((html.match(/class="quota"/g) || []).length, 2, "both quotas still render");
  assert.ok(html.includes('data-machine="washers-3"'), "the machines of the category are listed");
});

// -- actions --------------------------------------------------------------
test("booking refreshes the same day to show Yours and then closes", async () => {
  const { card, calls, document, open } = renderCard();
  await open();
  const [overlay] = document.body.children;
  const nodes = overlay.querySelectorAll("button[data-book]");
  await nodes[0].fire("click");
  assert.deepEqual(calls.map((c) => c.service), ["slots", "book", "slots"]);
  assert.equal(calls[1].data.machine_id, "washers-3");
  assert.equal(calls[1].data.start, TURN);
  assert.equal(calls[1].data.venue_id, VENUE);
  assert.equal(calls[1].data.entry_id, "entry1");
  assert.equal(calls[1].returnResponse, true);
  assert.equal(calls[2].data.date, calls[0].data.date);
  assert.match(overlay.innerHTML, /Yours/);
  assert.equal(document.body.children.length, 0);
  assert.match(card.shadowRoot.innerHTML, /Reserved Vaskemaskine 3/);
});

test("cancelling a reservation calls the cancel service", async () => {
  const { card, calls } = renderCard();
  const button = card.shadowRoot.querySelectorAll("button[data-cancel]")[0];
  button._attrs = new Map([
    ["data-cancel", "res-1"], ["data-venue", VENUE], ["data-entry", "entry1"],
  ]);
  await card._cancel(button);
  assert.equal(calls[0].service, "cancel");
  assert.equal(calls[0].data.reservation_id, "res-1");
});

test("a failed booking is shown in the modal without closing it", async () => {
  const { document, open } = renderCard(baseStates(), {}, (service) => {
    if (service === "book") throw new Error("no reservations left");
    return { response: { from: "2026-11-30", to: "2026-12-01", slots: [turn()] } };
  });
  await open();
  const [overlay] = document.body.children;
  await overlay.querySelector("button[data-book]").fire("click");
  assert.match(overlay.innerHTML, /no reservations left/);
  assert.equal(document.body.children.length, 1);
});

test("an ambiguous booking response is checked against the calendar without retrying the write", async () => {
  let committed = false;
  const { card, document, open, calls } = renderCard(baseStates(), {}, (service) => {
    if (service === "book") {
      committed = true;
      throw new Error("Connection lost after sending the request");
    }
    return { response: { from: "2026-11-30", to: "2026-12-01", slots: [turn(TURN, committed, committed)] } };
  });
  await open();
  const [overlay] = document.body.children;
  await overlay.querySelector("button[data-book]").fire("click");
  assert.deepEqual(calls.map((c) => c.service), ["slots", "book", "slots"]);
  assert.match(overlay.innerHTML, /Yours/);
  assert.equal(document.body.children.length, 0);
  assert.match(card.shadowRoot.innerHTML, /Reserved Vaskemaskine 3/);
});

test("no entities means a clear message, not a blank card", () => {
  const { card } = renderCard({});
  assert.ok(card.shadowRoot.innerHTML.includes("No Laundry Hub entities found"));
});
