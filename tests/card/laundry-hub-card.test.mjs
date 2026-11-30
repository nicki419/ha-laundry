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
  constructor(markup = "") {
    this.markup = markup;
    this.listeners = new Map();
  }

  getAttribute(name) {
    return this.markup.match(new RegExp(`\\s${name}="([^"]*)"`))?.[1] ?? null;
  }

  addEventListener(type, handler) {
    this.listeners.set(type, handler);
  }

  fire(type, event = { target: this }) {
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
    const markup = {
      ".venue-select": /<select\b[^>]* class="venue-select"[^>]*>/,
      "button[data-show-all]": /<button\b[^>]*\sdata-show-all\b[^>]*>/,
      "button[data-toggle-all]": /<button\b[^>]*\sdata-toggle-all\b[^>]*>/,
      "button[data-cancel]": /<button\b[^>]*\sdata-cancel\b[^>]*>/,
      "[data-detail]": /<div\b[^>]*\sdata-detail="[^"]*"[^>]*>/,
      ".booking": /<div\b[^>]* class="booking"[^>]*>/,
      ".booking-text": /<div\b[^>]* class="booking-text"[^>]*>/,
    }[selector]?.exec(this._html)?.[0];
    if (!markup) return null;
    if (!this._nodes.has(selector)) this._nodes.set(selector, new FakeNode(markup));
    return this._nodes.get(selector);
  }

  querySelectorAll(selector) {
    const node = this.querySelector(selector);
    return node ? [node] : [];
  }

  appendChild() {}
}


class FakeDomNode {
  constructor({ body = false } = {}) {
    this.style = { cssText: "" };
    this._html = "";
    this.children = [];
    this.parent = null;
    this.isBodyNode = body;
    this.listeners = new Map();
  }

  set innerHTML(value) {
    this._html = String(value);
    this.children = [];
  }

  get innerHTML() {
    return this._html;
  }

  appendChild(child) {
    child.parent = this;
    this.children.push(child);
    return child;
  }

  remove() {
    if (this.parent) {
      this.parent.children = this.parent.children.filter((c) => c !== this);
      this.parent = null;
    }
  }

  get isConnected() {
    return this.isBodyNode || this.parent !== null;
  }

  addEventListener(type, handler) {
    this.listeners.set(type, handler);
  }

  fire(type, event = {}) {
    const handler = this.listeners.get(type);
    if (handler) handler({ target: this, preventDefault() {}, stopPropagation() {}, ...event });
  }

  querySelector(selector) {
    if (selector === ".panel") return new FakeDomNode();
    return null;
  }

  querySelectorAll(selector) {
    if (selector === "[data-close-detail]") return [new FakeDomNode(), new FakeDomNode()];
    return [];
  }
}

class FakeElement {
  constructor() {
    this.shadowRoot = null;
    this.listeners = new Map();
  }

  addEventListener(type, handler) {
    this.listeners.set(type, handler);
  }

  fire(type, event) {
    const handler = this.listeners.get(type);
    if (handler) handler(event);
  }

  attachShadow() {
    this.shadowRoot = new FakeShadowRoot();
    return this.shadowRoot;
  }

  dispatchEvent(event) {
    const handler = this.listeners.get(event && event.type);
    if (handler) handler(event);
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

function loadCard(overrides = {}) {
  const tags = {};
  const storage = new Map();
  const windowOverrides = overrides.window || {};
  const context = vm.createContext({
    console,
    Event: overrides.Event || globalThis.Event,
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
    document: {
      body: new FakeDomNode({ body: true }),
      createElement: (tag) => (tag === "div" ? new FakeDomNode() : new FakeElement()),
      _keydown: [],
      addEventListener(type, handler) {
        if (type === "keydown") this._keydown.push(handler);
      },
      removeEventListener(type, handler) {
        if (type === "keydown") this._keydown = this._keydown.filter((h) => h !== handler);
      },
      pressEscape() {
        for (const handler of this._keydown) handler({ key: "Escape" });
      },
    },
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
      // Overrides go last so a test can inject history/location/dispatchEvent.
      ...windowOverrides,
    },
  });
  vm.runInContext(CARD_SOURCE, context, { filename: CARD_PATH });
  return { Card: tags["laundry-hub-card"], storage, document: context.document };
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

// -- running summary, all-machines link and warnings -------------------

const withAlerts = [
  ...MULTI_VENUE_STATES,
  [
    "binary_sensor.laundry_leak",
    { state: "on", attributes: { device_class: "moisture", friendly_name: "Laundry water leak" } },
  ],
  [
    `sensor.laundry_${NORDRE}_vask_2_door`,
    {
      state: "on",
      attributes: {
        venue_id: NORDRE,
        provider: "mock",
        machine_id: "vask_2",
        device_class: "door",
        friendly_name: "Vask 2 · Door",
      },
    },
  ],
];

const MY_RUNS_STATES = MULTI_VENUE_STATES.map(([entityId, state]) => [
  entityId,
  state.attributes && state.attributes.machine_id === "vask_2"
    ? { ...state, attributes: { ...state.attributes, booked_by_me: true } }
    : state,
]);

test("running_only shows just my running machines with an expand button", () => {
  const { card } = renderCard(MY_RUNS_STATES, { running_only: true });
  const html = card.shadowRoot.innerHTML;
  const ids = machineIds(html);

  assert.deepEqual(ids.sort(), ["vask_2"], `my running tiles: ${ids}`);
  assert.ok(html.includes("1 of yours running"), "chip counts my runs");
  assert.ok(!html.includes("running now"), "other people's runs are not advertised");
  assert.ok(html.includes("3 free / 8"), "free count still describes the whole room");
  assert.ok(html.includes("data-toggle-all"), "summary expands in place");
  assert.ok(html.includes("All machines"), "button should say what it does");
});

test("the expand button reveals every machine without leaving the card", () => {
  const { card } = renderCard(MY_RUNS_STATES, { running_only: true });
  assert.equal(machineIds(card.shadowRoot.innerHTML).length, 1);

  card.shadowRoot.querySelector("button[data-toggle-all]").fire("click");

  const expanded = card.shadowRoot.innerHTML;
  assert.equal(machineIds(expanded).length, 8, "expanded should show the whole room");
  assert.ok(expanded.includes("Running only"), "the button flips to collapse");
  assert.ok(expanded.includes("8 machines"), "chip switches to the room total");

  card.shadowRoot.querySelector("button[data-toggle-all]").fire("click");
  assert.equal(machineIds(card.shadowRoot.innerHTML).length, 1, "collapses again");
});

for (const bookingAvailable of [false, true]) {
  test(`machine tiles have no booking controls when booking_available is ${bookingAvailable}`, () => {
    const attributes = { booking_available: bookingAvailable };
    const runningAttrs = { ...attributes, booked_by_me: true };
    const states = [
      venueSensor("room", "Laundry room", "Mock account", 3),
      machineSensor("room", "Laundry room", "m1", "Washer 1", "available", { attributes }),
      machineSensor("room", "Laundry room", "m2", "Dryer 1", "running", { kind: "dryer", attributes: runningAttrs }),
      machineSensor("room", "Laundry room", "m3", "Ironer 1", "out_of_order", { kind: "ironer", attributes }),
    ];
    for (const runningOnly of [false, true]) {
      const { card } = renderCard(states, { running_only: runningOnly });
      const { innerHTML } = card.shadowRoot;
      assert.deepEqual(machineIds(innerHTML), runningOnly ? ["m2"] : ["m1", "m2", "m3"]);
      assert.doesNotMatch(innerHTML, /\bdata-book\b|>\s*Book\s*</i);
    }
  });
}

test("upcoming reservations leave no trace on the machine board", () => {
  const room = venueSensor("room", "Laundry room", "Mock account", 1);
  const states = [room, machineSensor("room", "Laundry room", "m1", "Washer 1", "available")];
  const { card: withoutReservations } = renderCard(states);
  const start = "2099-06-15T12:15:00Z";
  const reservationSensor = ["sensor.laundry_room_next_booking", {
    state: start,
    attributes: {
      ...room[1].attributes,
      bookings: [{
        id: "reservation-1",
        machine: "Upcoming Washer",
        start,
        end: "2099-06-15T13:15:00Z",
        can_cancel: true,
      }],
    },
  }];
  const serviceCalls = [];
  const hass = makeHass([...states, reservationSensor]);
  hass.callService = async (domain, service) => { serviceCalls.push(`${domain}/${service}`); };
  const { Card } = loadCard();
  const card = new Card();
  card.setConfig({ type: "custom:laundry-hub-card" });
  card.hass = hass;

  const root = card.shadowRoot;
  const formerCancelButton = root.querySelector("button[data-cancel]");
  for (const selector of [".booking", ".booking-text", "button[data-cancel]"]) {
    root.querySelector(selector)?.fire("click");
  }
  assert.deepEqual(serviceCalls, [], "no click in the former reservation area should call laundry_hub/cancel");
  assert.equal(formerCancelButton, null);
  assert.doesNotMatch(root.innerHTML, /\bdata-cancel\b|Upcoming Washer|next booking|upcoming reservations|>\s*reservations\s*<|>\s*cancel\s*<|release the slot|cannot be cancelled/i);
  assert.equal(root.innerHTML, withoutReservations.shadowRoot.innerHTML,
    "an upcoming reservation should not change the rendered board, including any time or heading");
});

test("washers and dryers are listed as separate groups", () => {
  const { card } = renderCard(MULTI_VENUE_STATES);
  const html = card.shadowRoot.innerHTML;
  const washerHeading = html.indexOf("Washers");
  const dryerHeading = html.indexOf("Dryers");
  assert.ok(washerHeading > -1, "a Washers heading exists");
  assert.ok(dryerHeading > -1, "a Dryers heading exists");
  assert.ok(washerHeading < dryerHeading, "washers come before dryers");

  const washersBlock = html.slice(washerHeading, dryerHeading);
  const dryersBlock = html.slice(dryerHeading);
  assert.ok(washersBlock.includes("Vask 1"), "washer tiles sit under Washers");
  assert.ok(!washersBlock.includes("Tumbler 1"), "a dryer is not in the washers block");
  assert.ok(dryersBlock.includes("Tumbler 1"), "dryer tiles sit under Dryers");
});

test("the running summary shows only my runs", () => {
  const states = [
    venueSensor("room", "Laundry room", "Mock account", 2),
    machineSensor("room", "Laundry room", "mine", "Washer 1", "running", {
      attributes: { booked_by_me: true },
    }),
    machineSensor("room", "Laundry room", "theirs", "Washer 2", "running", {
      attributes: { booked_by_me: false },
    }),
  ];
  const { card } = renderCard(states, { running_only: true });
  const html = card.shadowRoot.innerHTML;
  assert.ok(html.includes('data-machine-id="mine"'), "my run is shown");
  assert.ok(!html.includes('data-machine-id="theirs"'), "someone else's run is not");
  assert.ok(html.includes("Your runs"));
});

test("with nothing of mine running the card says so and still counts the room", () => {
  const states = [
    venueSensor("room", "Laundry room", "Mock account", 1),
    machineSensor("room", "Laundry room", "theirs", "Washer 2", "running", {
      attributes: { booked_by_me: false },
    }),
  ];
  const { card } = renderCard(states, { running_only: true });
  const html = card.shadowRoot.innerHTML;
  assert.ok(html.includes("None of your runs are active"), html.slice(0, 400));
  assert.ok(html.includes("1 machine is running in the room"));
  assert.ok(!html.includes('data-machine-id="theirs"'));
});

test("a running machine shows its programme and temperature", () => {
  const states = [
    venueSensor("room", "Laundry room", "Mock account", 1),
    machineSensor("room", "Laundry room", "m1", "Washer 1", "running", {
      attributes: { program: "Kulørt", temperature: 60, booked_by_me: true },
    }),
  ];
  const { card } = renderCard(states);
  const html = card.shadowRoot.innerHTML;
  assert.ok(html.includes("Kulørt"), "programme is on the tile");
  assert.ok(html.includes("60 °C"), "temperature is on the tile");
});

test("clicking a machine opens a dialog mounted on the page, not the card", () => {
  const states = [
    venueSensor("room", "Laundry room", "Mock account", 1),
    machineSensor("room", "Laundry room", "m1", "Vaskemaskine 2", "running", {
      attributes: {
        program: "Kulørt",
        temperature: 60,
        booked_by_me: true,
        slots: [
          { start: "2026-12-05T08:00:00+00:00", end: "2026-12-05T10:00:00+00:00", taken: false },
          { start: "2026-12-05T10:00:00+00:00", end: "2026-12-05T12:00:00+00:00", taken: true },
        ],
        history: [{ at: "2026-11-29T17:54:00+00:00", kind: "finished", label: "Vaskemaskine 2 finished" }],
      },
    }),
  ];
  const serviceCalls = [];
  const navigation = [];
  const location = { href: "/lovelace/laundry" };
  const { Card, document: doc } = loadCard({
    window: {
      history: { pushState: (...args) => navigation.push(args) },
      dispatchEvent: (event) => navigation.push(event.type),
      location,
    },
  });
  const card = new Card();
  card.setConfig({ type: "custom:laundry-hub-card" });
  const hass = makeHass(states);
  hass.callService = async (...args) => { serviceCalls.push(args); };
  card.hass = hass;

  assert.equal(doc.body.children.length, 0, "nothing is mounted before a click");

  card.shadowRoot.querySelector("[data-detail]").fire("click", { target: { closest: () => null } });
  assert.deepEqual(serviceCalls, [], "a tile click does not call any service");
  assert.deepEqual(navigation, [], "a tile click does not trigger navigation");
  assert.equal(location.href, "/lovelace/laundry");
  assert.equal(doc.body.children.length, 1, "one overlay is mounted on the page");
  const overlay = doc.body.children[0];
  assert.match(overlay.style.cssText, /position:fixed/, "the overlay is fixed to the viewport");
  assert.ok(overlay.innerHTML.includes('class="panel"'), "with the dialog panel");
  assert.ok(overlay.innerHTML.includes("Kulørt"), "programme is in the dialog");
  assert.ok(overlay.innerHTML.includes("60 °C"), "temperature is in the dialog");
  assert.ok(overlay.innerHTML.includes("Booked or free"), "schedule heading");
  assert.ok(overlay.innerHTML.includes("Booked") && overlay.innerHTML.includes("Free"), "slot states");
  assert.ok(overlay.innerHTML.includes("Your runs"), "history heading");
  assert.ok(overlay.innerHTML.includes("Vaskemaskine 2 finished"), "history entry");
  assert.ok(!card.shadowRoot.innerHTML.includes('class="panel"'), "nothing expands inside the card");

  card._toggleDetail("room:m1");
  assert.equal(doc.body.children.length, 0, "closing removes the overlay");
});

test("Escape closes the machine dialog", () => {
  const states = [
    venueSensor("room", "Laundry room", "Mock account", 1),
    machineSensor("room", "Laundry room", "m1", "Vaskemaskine 2", "running", {
      attributes: { booked_by_me: true, slots: [], history: [] },
    }),
  ];
  const { Card, document: doc } = loadCard();
  const card = new Card();
  card.setConfig({ type: "custom:laundry-hub-card" });
  card.hass = makeHass(states);
  card.connectedCallback();

  card._toggleDetail("room:m1");
  assert.equal(doc.body.children.length, 1, "dialog is open");

  doc.pressEscape();
  assert.equal(doc.body.children.length, 0, "Escape closes it");

  card.disconnectedCallback();
  assert.equal(doc._keydown.length, 0, "the listener is removed on disconnect");
});

test("the All machines link navigates to the configured view", () => {
  const pushed = [];
  const dispatched = [];
  const { Card } = loadCard({
    window: {
      dispatchEvent: (event) => dispatched.push(event.type),
      history: { pushState: (_state, _title, url) => pushed.push(url) },
      location: { href: "" },
    },
    Event: class {
      constructor(type) {
        this.type = type;
      }
    },
  });
  const card = new Card();
  card.setConfig({
    type: "custom:laundry-hub-card",
    running_only: true,
    all_machines_path: "/lovelace/laundry",
  });
  card.hass = makeHass(MULTI_VENUE_STATES);

  card._showAllMachines();

  assert.deepEqual(pushed, ["/lovelace/laundry"]);
  assert.deepEqual(dispatched, ["location-changed"], "Home Assistant listens on window");
});

test("a running room with nothing running says so instead of looking broken", () => {
  const states = [
    venueSensor(NORDRE, "Nordre Alle 12", "Mock laundromat", 2),
    machineSensor(NORDRE, "Nordre Alle 12", "vask_1", "Vask 1", "available"),
    machineSensor(NORDRE, "Nordre Alle 12", "vask_2", "Vask 2", "finished"),
  ];
  const { card } = renderCard(states, { running_only: true, all_machines_path: "/laundry" });
  const html = card.shadowRoot.innerHTML;

  assert.equal(machineIds(html).length, 0);
  assert.ok(html.includes("Nothing is running right now"));
  assert.ok(html.includes("data-show-all"));
});

test("room alerts declared in the config are shown, per-machine ones are not", () => {
  const { card } = renderCard(withAlerts, {
    alerts: [
      { entity: "binary_sensor.laundry_leak", label: "Water leak", icon: "mdi:water-alert" },
    ],
  });
  const html = card.shadowRoot.innerHTML;

  assert.ok(html.includes('class="alerts"'), "room alert banner should render");
  assert.ok(html.includes("Water leak"));
  assert.ok(
    !html.includes("Water leak</span>", "machine tile") &&
      html.indexOf('data-alert="binary_sensor.laundry_leak"') < html.indexOf('data-machine-id="vask_1"'),
    "the room alert belongs above the machine grid"
  );
  assert.ok(!html.includes('data-alert="sensor.laundry_nordre_alle_12_vask_2_door"'));
});

test("a warning that belongs to a machine is drawn on that machine's tile", () => {
  const { card } = renderCard(withAlerts, {
    alerts: [
      {
        entity: `sensor.laundry_${NORDRE}_vask_2_door`,
        label: "Door open",
        icon: "mdi:door-open",
        machine: "vask_2",
      },
    ],
  });
  const html = card.shadowRoot.innerHTML;
  const tileStart = html.indexOf('data-machine-id="vask_2"');
  const nextTile = html.indexOf('data-machine-id="vask_3"');
  const tile = html.slice(tileStart, nextTile === -1 ? undefined : nextTile);

  assert.ok(tile.includes('class="machine-alert"'), "tile should carry the warning chip");
  assert.ok(tile.includes("Door open"));
  assert.ok(!html.includes('class="alerts"'), "no room banner for a per-machine warning");
});

test("out of order shows as a warning on the machine, not as an alerts banner", () => {
  const { card } = renderCard(MULTI_VENUE_STATES);
  const html = card.shadowRoot.innerHTML;
  const tileStart = html.indexOf('data-machine-id="vask_5"');
  const tile = html.slice(tileStart, html.indexOf('data-machine-id="vask_6"'));

  assert.ok(tile.includes("Out of order"));
  assert.ok(!html.includes('class="alerts"'));
});
