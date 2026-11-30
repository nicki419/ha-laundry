/**
 * Unit tests for the laundry-hub Lovelace card.
 *
 * The card is a browser script (not a module), so it is executed inside a
 * `node:vm` context with a deliberately tiny DOM shim. That keeps the test
 * dependency-free (CI only needs Node, no jsdom/npm install) while still
 * exercising the real card code: discovery, venue selection, rendering and the
 * empty/loading/error paths.
 *
 * Run with: node --test tests/card
 */

import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";
import assert from "node:assert/strict";
import vm from "node:vm";

const HERE = dirname(fileURLToPath(import.meta.url));
const CARD_PATH = join(HERE, "..", "..", "custom_components", "laundry_hub", "www", "laundry-hub-card.js");
const CARD_SOURCE = readFileSync(CARD_PATH, "utf8");

class FakeNode {
  constructor() {
    this.listeners = new Map();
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
    this._nodes = new Map();
  }

  set innerHTML(value) {
    this._html = value;
    this._nodes.clear();
  }

  get innerHTML() {
    return this._html;
  }

  querySelector(selector) {
    if (selector === ".venue-select" && this._html.includes('class="venue-select"')) {
      if (!this._nodes.has(selector)) this._nodes.set(selector, new FakeNode());
      return this._nodes.get(selector);
    }
    return null;
  }

  querySelectorAll() {
    return [];
  }

  appendChild() {}
}

class FakeElement {
  constructor() {
    this.shadowRoot = null;
  }

  attachShadow() {
    this.shadowRoot = new FakeShadowRoot();
    return this.shadowRoot;
  }

  dispatchEvent() {
    return true;
  }
}

function makeHass(states) {
  const map = {};
  for (const [entityId, state] of states) map[entityId] = state;
  return { states: map, callService: async () => ({}) };
}

function venueSensor(venue_id, venue, account, machineCount) {
  return [
    `sensor.laundry_${venue_id}_machines`,
    {
      state: String(machineCount),
      attributes: {
        venue_id,
        venue,
        provider: "mock",
        provider_name: "Laundry Hub mocks",
        entry_id: `mock_${venue_id}`,
        account,
        balance_display: "125.50 DKK",
      },
    },
  ];
}

function machineSensor(venue_id, venue, machine_id, machine_name, machine_state, extra = {}) {
  const attributes = {
    venue_id,
    venue,
    provider: "mock",
    provider_name: "Laundry Hub mocks",
    entry_id: `mock_${venue_id}`,
    account: "Mock account",
    machine_id,
    machine_name,
    kind: extra.kind || "washer",
    bookable: true,
    raw_status: machine_state,
    ...extra.attributes,
  };
  return [
    `sensor.laundry_${venue_id}_${machine_id}_status`,
    { state: machine_state, attributes },
  ];
}

function loadCard() {
  const tags = {};
  const storage = new Map();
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
    HTMLElement: FakeElement,
    document: { createElement: () => new FakeElement() },
    customElements: {
      get: (name) => tags[name],
      define: (name, klass) => {
        tags[name] = klass;
      },
    },
    window: {
      setInterval: () => 1,
      clearInterval: () => {},
      setTimeout: () => 1,
      clearTimeout: () => {},
      customCards: [],
      localStorage: {
        getItem: (key) => (storage.has(key) ? storage.get(key) : null),
        setItem: (key, value) => storage.set(key, String(value)),
        removeItem: (key) => storage.delete(key),
      },
    },
  });
  vm.runInContext(CARD_SOURCE, context, { filename: CARD_PATH });
  return { Card: tags["laundry-hub-card"], storage };
}

function renderCard(states, config = {}) {
  const { Card, storage } = loadCard();
  const card = new Card();
  card.setConfig({ type: "custom:laundry-hub-card", ...config });
  card.hass = makeHass(states);
  return { card, storage };
}

function machineIds(html) {
  return [...html.matchAll(/data-machine-id="([^"]+)"/g)].map((match) => match[1]);
}

const NORDRE = "nordre_alle_12";
const SONDRE = "sondre_alle_4";

const MULTI_VENUE_STATES = [
  venueSensor(NORDRE, "Nordre Alle 12", "Mock laundromat", 8),
  machineSensor(NORDRE, "Nordre Alle 12", "vask_1", "Vask 1", "available"),
  machineSensor(NORDRE, "Nordre Alle 12", "vask_2", "Vask 2", "running", {
    attributes: { remaining: 35, program: "Eco 40" },
  }),
  machineSensor(NORDRE, "Nordre Alle 12", "vask_3", "Vask 3", "available"),
  machineSensor(NORDRE, "Nordre Alle 12", "vask_4", "Vask 4", "finished"),
  machineSensor(NORDRE, "Nordre Alle 12", "vask_5", "Vask 5", "out_of_order"),
  machineSensor(NORDRE, "Nordre Alle 12", "vask_6", "Vask 6", "reserved"),
  machineSensor(NORDRE, "Nordre Alle 12", "tumbler_1", "Tumbler 1", "running", {
    attributes: { remaining: 50, program: "Cotton", kind: "dryer" },
  }),
  machineSensor(NORDRE, "Nordre Alle 12", "tumbler_2", "Tumbler 2", "available", {
    attributes: { kind: "dryer" },
  }),
  // Per-machine sensors that are not the status entity must not add tiles.
  [
    `sensor.laundry_${NORDRE}_vask_1_power`,
    {
      state: "0",
      attributes: {
        venue_id: NORDRE,
        venue: "Nordre Alle 12",
        provider: "mock",
        machine_id: "vask_1",
        kind: "washer",
      },
    },
  ],
  venueSensor(SONDRE, "Sondre Alle 4", "Mock laundromat", 3),
  machineSensor(SONDRE, "Sondre Alle 4", "vask_1", "Vask 1", "available"),
  machineSensor(SONDRE, "Sondre Alle 4", "vask_2", "Vask 2", "running", {
    attributes: { remaining: 20 },
  }),
  machineSensor(SONDRE, "Sondre Alle 4", "vask_3", "Vask 3", "available"),
];

test("renders every machine of the default laundry room", () => {
  const { card } = renderCard(MULTI_VENUE_STATES);
  const html = card.shadowRoot.innerHTML;
  const ids = machineIds(html);

  assert.equal(ids.length, 8, `expected 8 machine tiles, got ${ids.length}: ${ids}`);
  assert.deepEqual(new Set(ids), new Set([
    "vask_1", "vask_2", "vask_3", "vask_4", "vask_5", "vask_6", "tumbler_1", "tumbler_2",
  ]));
  assert.ok(html.includes("Nordre Alle 12"), "header should name the active room");
  assert.ok(html.includes("3 free / 8"), "chip should count the whole room");
});

test("shows a venue selector and switching rooms swaps the machine list", () => {
  const { card } = renderCard(MULTI_VENUE_STATES);
  const html = card.shadowRoot.innerHTML;

  assert.ok(html.includes('class="venue-select"'), "two venues should render a selector");
  assert.ok(html.includes('value="sondre_alle_4"'));

  const select = card.shadowRoot.querySelector(".venue-select");
  select.fire("change", { target: { value: SONDRE } });
  const switched = card.shadowRoot.innerHTML;
  const ids = machineIds(switched);

  assert.equal(ids.length, 3, `expected 3 machines after switching, got ${ids.length}`);
  assert.ok(ids.every((id) => ["vask_1", "vask_2", "vask_3"].includes(id)));
  assert.ok(switched.includes("Sondre Alle 4"));
  assert.ok(switched.includes('value="sondre_alle_4" selected'));
  assert.ok(
    !switched.includes(`data-venue-id="${NORDRE}"`),
    "inactive room must not leak into the machine grid"
  );
});

test("remembers the selected room for the next render", () => {
  const { card, storage } = renderCard(MULTI_VENUE_STATES);
  card.shadowRoot.querySelector(".venue-select").fire("change", { target: { value: SONDRE } });

  assert.equal(storage.get("laundry-hub-card.venue"), SONDRE);

  const next = new (card.constructor)();
  next.setConfig({ type: "custom:laundry-hub-card" });
  next.hass = makeHass(MULTI_VENUE_STATES);
  assert.equal(machineIds(next.shadowRoot.innerHTML).length, 3);
});

test("single-machine, single-room setup has no selector", () => {
  const states = [
    venueSensor(NORDRE, "Nordre Alle 12", "Mock laundromat", 1),
    machineSensor(NORDRE, "Nordre Alle 12", "vask_1", "Vask 1", "available"),
  ];
  const { card } = renderCard(states);
  const html = card.shadowRoot.innerHTML;

  assert.equal(machineIds(html).length, 1);
  assert.ok(!html.includes('class="venue-select"'));
  assert.ok(html.includes("1 free / 1"));
});

test("config.venue pins the card to one room", () => {
  const { card } = renderCard(MULTI_VENUE_STATES, { venue: SONDRE });
  const html = card.shadowRoot.innerHTML;

  assert.equal(machineIds(html).length, 3);
  assert.ok(!html.includes('class="venue-select"'));
  assert.ok(html.includes("Sondre Alle 4"));
});

test("a room without machines renders an explicit empty state", () => {
  const states = [venueSensor(NORDRE, "Nordre Alle 12", "Mock laundromat", 0)];
  const { card } = renderCard(states);
  const html = card.shadowRoot.innerHTML;

  assert.equal(machineIds(html).length, 0);
  assert.ok(html.includes("No machines reported for this laundry room."));
});

test("unavailable machines stay visible as offline instead of being dropped", () => {
  const states = [
    venueSensor(NORDRE, "Nordre Alle 12", "Mock laundromat", 1),
    machineSensor(NORDRE, "Nordre Alle 12", "vask_1", "Vask 1", "unavailable"),
  ];
  const { card } = renderCard(states);
  const html = card.shadowRoot.innerHTML;

  assert.equal(machineIds(html).length, 1);
  assert.ok(html.includes("Offline"));
});

test("renders a loading state before hass is available", () => {
  const { Card } = loadCard();
  const card = new Card();
  card.setConfig({ type: "custom:laundry-hub-card" });
  assert.ok(card.shadowRoot.innerHTML.includes("Loading…"));
});

test("renders a setup message when no laundry entities exist", () => {
  const { card } = renderCard([]);
  assert.ok(card.shadowRoot.innerHTML.includes("No Laundry Hub entities found."));
});

test("unknown status values render as unknown rather than disappearing", () => {
  const states = [
    venueSensor(NORDRE, "Nordre Alle 12", "Mock laundromat", 1),
    machineSensor(NORDRE, "Nordre Alle 12", "vask_1", "Vask 1", "starting"),
  ];
  const { card } = renderCard(states);
  const html = card.shadowRoot.innerHTML;

  assert.equal(machineIds(html).length, 1);
  assert.ok(html.includes("Unknown"));
});
