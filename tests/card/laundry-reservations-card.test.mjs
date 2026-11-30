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

const HERE = dirname(fileURLToPath(import.meta.url));
const CARD_PATH = join(HERE, "..", "..", "custom_components", "laundry_hub", "www", "laundry-reservations-card.js");
const CARD_SOURCE = readFileSync(CARD_PATH, "utf8");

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
    if (handler) handler(event);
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
    const attr = {
      "button[data-book]": "data-book=",
      "button[data-cancel]": "data-cancel=",
      "button[data-machine]": "data-machine=",
    }[selector];
    if (!attr) return [];
    return this._buttons.filter((button) => button._tag.includes(attr));
  }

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

const FakeElement = FakeBase;

function loadCard() {
  const tags = {};
  const context = vm.createContext({
    console,
    Date,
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
    document: { createElement: () => new FakeElement() },
    customElements: {
      get: (name) => tags[name],
      define: (name, klass) => {
        tags[name] = klass;
      },
    },
    window: { customCards: [], setInterval: () => 1, clearInterval: () => {} },
  });
  vm.runInContext(CARD_SOURCE, context, { filename: CARD_PATH });
  return { Card: tags["laundry-reservations-card-v1"], tags };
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

function renderCard(states = baseStates(), config = {}) {
  const { Card } = loadCard();
  const card = new Card();
  const calls = [];
  card.setConfig({ type: "custom:laundry-reservations-card", ...config });
  card.hass = { states, callService: async (domain, service, data) => calls.push({ domain, service, data }) };
  return { card, calls };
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

test("chips show balance, free machines and every quota", () => {
  const { card } = renderCard();
  const html = card.shadowRoot.innerHTML;
  assert.ok(html.includes("-12.00 DKK"), "balance chip");
  assert.ok(html.includes("9 free / 11"), "free machines chip");
  assert.ok(html.includes("Vaskemaskine 2 - 6: 2 bookings left"), "quota chip");
  assert.ok(html.includes("Vaskemaskine 7: 0 bookings left"), "second quota chip");
});

test("each quota is its own section with its own machines", () => {
  const { card } = renderCard();
  const html = card.shadowRoot.innerHTML;
  assert.equal((html.match(/class="quota"/g) || []).length, 2, "two quota sections");
  assert.ok(html.includes("2 left · can book 2 more"), "quota text");
  assert.ok(html.includes("none left"), "an exhausted quota says so");
  // Machines are grouped under their quota, not in one flat list. Locate the
  // section containers themselves (the chips above also mention the labels).
  const sections = [...html.matchAll(/<div class="quota">/g)].map((match) => match.index);
  const [firstQuota, secondQuota] = sections;
  assert.equal(sections.length, 2, "two sections found");
  const machine3 = html.indexOf('data-machine="washers-3"');
  const machine7 = html.indexOf('data-machine="washers-7"');
  assert.ok(machine3 > firstQuota && machine3 < secondQuota, "machine 3 sits in its own category");
  assert.ok(machine7 > secondQuota, "machine 7 sits in its own category");
});

test("slots of the selected machine are offered, taken ones not", () => {
  const { card } = renderCard();
  const html = card.shadowRoot.innerHTML;
  assert.ok(html.includes('data-start="2099-01-01T08:00:00+00:00"'), "free slot");
  assert.ok(/class="slot taken"[^>]*disabled/.test(html), "a taken slot is disabled");
});

test("each category keeps its own selected machine", () => {
  // Two selected chips at once was confusing: selecting inside one category must
  // not move the selection in another.
  const { card } = renderCard();
  card._selected = { "sensor.ryttervaenget_28_vaskemaskine_2_6_reservations_left": "washers-3" };
  card._render();
  const html = card.shadowRoot.innerHTML;
  const selected = (html.match(/class="machine selected"/g) || []).length;
  assert.equal(selected, 2, "one selection per category (the second falls back to its own default)");
});

test("running machines do not offer slots", () => {
  const { card } = renderCard();
  card._selectedMachine = "washers-7";
  card._render();
  const html = card.shadowRoot.innerHTML;
  assert.ok(html.includes("Vaskemaskine 7 is running now"), html.slice(0, 400));
});

test("an exhausted quota blocks booking in that category only", () => {
  const states = baseStates();
  states["sensor.ryttervaenget_28_vaskemaskine_7_reservations_left"] = quotaState(
    "sensor.ryttervaenget_28_vaskemaskine_7_reservations_left", "Vaskemaskine 7", 0, ["washers-3"],
  );
  const { card } = renderCard(states);
  const html = card.shadowRoot.innerHTML;
  assert.ok(html.includes("cancel one above to free a slot"), "explains how to unblock");
  assert.ok(/data-book="washers-3"[^>]*disabled/.test(html), "booking is disabled while exhausted");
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
  assert.ok(html.includes("4 left · can book 4 more"));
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
test("booking a slot calls the book service with machine and start", async () => {
  const { card, calls } = renderCard();
  const button = card.shadowRoot.querySelectorAll("button[data-book]")[0];
  button._attrs = new Map([
    ["data-book", "washers-3"], ["data-start", "2099-01-01T08:00:00+00:00"],
    ["data-venue", VENUE], ["data-entry", "entry1"],
  ]);
  await card._book(button);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].domain, "laundry_hub");
  assert.equal(calls[0].service, "book");
  assert.equal(calls[0].data.machine_id, "washers-3");
  assert.equal(calls[0].data.start, "2099-01-01T08:00:00+00:00");
  assert.equal(calls[0].data.entry_id, "entry1");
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

test("a failed booking is reported, not swallowed", async () => {
  const { Card } = loadCard();
  const card = new Card();
  card.setConfig({ type: "custom:laundry-reservations-card" });
  card.hass = {
    states: baseStates(),
    callService: async () => {
      throw new Error("no reservations left");
    },
  };
  const button = card.shadowRoot.querySelectorAll("button[data-book]")[0];
  button._attrs = new Map([["data-book", "washers-3"], ["data-start", "2099-01-01T08:00:00+00:00"]]);
  await card._book(button);
  assert.ok(card.shadowRoot.innerHTML.includes("no reservations left"), "the reason is shown to the user");
});

test("no entities means a clear message, not a blank card", () => {
  const { card } = renderCard({});
  assert.ok(card.shadowRoot.innerHTML.includes("No Laundry Hub entities found"));
});
