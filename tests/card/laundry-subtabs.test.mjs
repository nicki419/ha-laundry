import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import { dateTimeSettings, laundryDateTime } from "../../custom_components/laundry_hub/www/laundry-date-time.js";
import * as cardData from "../../custom_components/laundry_hub/www/laundry-card-data.js";

process.env.TZ = "UTC";
const now = Date.parse("2026-10-31T23:15:00Z"); // November 1 in Copenhagen
class FixedDate extends Date { static now() { return now; } }

class Node {
  children = [];
  attrs = {};
  setAttribute(name, val) { this.attrs[name] = String(val); }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) {
    this.children.forEach((child) => child.disconnectedCallback?.());
    this.children = children;
  }
  click() { this.onclick?.(); }
  addEventListener(name, callback) { this[`on${name}`] = callback; }
}

function load(type, storage = new Map(), overrides = {}) {
  class Element extends Node { attachShadow() { this.shadowRoot = new Node(); } }
  const tags = new Map();
  const document = { createElement: (tag) => {
    const element = tags.has(tag) ? new (tags.get(tag))() : new Node();
    element.tag = tag;
    return element;
  } };
  const window = {
    location: { pathname: "/lovelace/laundry" },
    localStorage: {
      getItem: (key) => storage.get(key), setItem: (key, value) => storage.set(key, value),
    },
    setTimeout, clearTimeout, ...overrides,
  };
  const source = readFileSync(new URL(`../../custom_components/laundry_hub/www/${type}.js`, import.meta.url),
    "utf8").replace(/^import .* from ".*";\n/gm, "");
  vm.runInNewContext(source, {
    window, document, Date: FixedDate, HTMLElement: Element, dateTimeSettings, laundryDateTime, ...cardData,
    customElements: { get: (name) => tags.get(name), define: (name, ctor) => tags.set(name, ctor) },
  });
  assert.notEqual(tags.get(type), tags.get(`${type}-v1`));
  assert.ok(window.customCards.some((entry) => entry.type === `${type}-v1`));
  return { card: new (tags.get(type))(), tags };
}

function find(node, attr, value) {
  if (node.attrs[attr] === value) return node;
  return node.children.map((child) => find(child, attr, value)).find(Boolean);
}

const tabsConfig = { title: "Laundry rooms", tabs: [
  { name: "Sønderborg", cards: [{ type: "custom:test-card", title: "Board" }] },
  { name: "Odense", icon: "mdi:washing-machine", cards: [
    { type: "custom:test-card", title: "Availability" }, { type: "custom:test-card", title: "Balance" },
  ] },
] };

function makeTabs(storage, config = tabsConfig, window) {
  const { card, tags } = load("laundry-tabs-card", storage, window);
  class Child extends Node {
    setConfig(config) { this.config = config; }
    set hass(value) { assert.ok(this.config); this.state = value; }
    disconnectedCallback() { this.disconnected = true; }
  }
  tags.set("test-card", Child);
  card.setConfig(config);
  card.connectedCallback();
  return { card, root: card.shadowRoot };
}

test("the tab bar switches active children, forwards hass, and cleans up on detach", () => {
  const { card, root } = makeTabs();
  const bar = find(root, "role", "tablist");
  const [first, second] = bar.children;
  assert.equal(first.textContent, "Sønderborg");
  assert.equal(second.textContent, "Odense");
  const panel = find(root, "role", "tabpanel");
  const state = { states: { first: true } };
  card.hass = state;
  assert.equal(panel.children.length, 1);
  const [board] = panel.children.map((slot) => slot.children[0]);
  assert.equal(board.config.title, "Board");
  assert.equal(board.state, state);
  second.click();
  assert.equal(first.attrs["aria-selected"], "false");
  assert.equal(second.attrs["aria-selected"], "true");
  assert.ok(board.disconnected);
  assert.equal(panel.children.length, 2);
  const [availability, balance] = panel.children.map((slot) => slot.children[0]);
  assert.equal(availability.config.title, "Availability");
  assert.equal(balance.config.title, "Balance");
  assert.equal(availability.state, state);
  assert.equal(balance.state, state);
  const updated = { states: { second: true } };
  card.hass = updated;
  assert.equal(panel.children[0].children[0], availability);
  assert.equal(availability.state, updated);
  assert.equal(balance.state, updated);
  card.disconnectedCallback();
  assert.ok(availability.disconnected);
  assert.ok(balance.disconnected);
  assert.equal(panel.children.length, 0);
  card.connectedCallback();
  assert.equal(find(root, "role", "tabpanel").children[0].children[0].state, updated);
});

test("the config accepts a default name or index and a click persists by dashboard and title", () => {
  for (const default_tab of ["Odense", 1]) {
    const storage = new Map();
    const { root } = makeTabs(storage, { ...tabsConfig, default_tab });
    assert.equal(find(root, "role", "tabpanel").children[0].children[0].config.title, "Availability");
    find(root, "role", "tablist").children[0].click();
    const reloaded = makeTabs(storage, { ...tabsConfig, default_tab, tabs: [...tabsConfig.tabs].reverse() });
    assert.equal(find(reloaded.root, "role", "tabpanel").children[0].children[0].config.title, "Board");
    const other = makeTabs(storage, { ...tabsConfig, title: "Other", default_tab });
    assert.equal(find(other.root, "role", "tabpanel").children[0].children[0].config.title, "Availability");
  }
});

test("lazy child retries are cancelled on both switch and disconnect", () => {
  const pending = new Map();
  let id = 0;
  const { card, root } = makeTabs(undefined, { tabs: [
    { name: "First", cards: [{ type: "custom:pending-1" }] },
    { name: "Second", cards: [{ type: "custom:pending-2" }] },
  ] }, {
    setTimeout: (callback) => (pending.set(++id, callback), id),
    clearTimeout: (id) => pending.delete(id),
  });
  assert.deepEqual([...pending.keys()], [1]);
  find(root, "role", "tablist").children[1].click();
  assert.deepEqual([...pending.keys()], [2]);
  card.disconnectedCallback();
  assert.equal(pending.size, 0);
});

const odense = "afd51_bystaevnevej_25_27";
const sonderborg = "ryttervaenget_28";
const entity = (venue, key) => `sensor.${venue}_${key}`;
const state = (venue, entry_id, value, attrs) => ({ state: value,
  attributes: { venue_id: venue, entry_id, provider: venue === odense ? "payperwash" : "kombine_flex", ...attrs } });
const states = {
  [entity(odense, "balance")]: state(odense, "odense", "60.71", { unit_of_measurement: "DKK" }),
  [entity(odense, "next_booking")]: state(odense, "odense", "unknown", {
    history: [
      { machine: "Older wash", started: "2026-10-31T22:55:00Z", price: 99, currency: "DKK" },
      { machine: "Washer 2", started: "2026-11-01T10:00:00+01:00", duration_min: 37, price: 15, currency: "DKK" },
      { machine: "Dryer 3", finished: "2026-11-03T11:00:00+01:00" },
      { machine: "Midnight wash", started: "2026-10-31T23:10:00Z", price: 8, currency: "DKK" },
    ],
    history_periods: [{ period_label: "2026-11-01", period_total: 15, currency: "DKK" }],
  }),
  [entity(sonderborg, "balance")]: state(sonderborg, "sonderborg", "-12", { unit_of_measurement: "DKK" }),
  [entity(sonderborg, "next_booking")]: state(sonderborg, "sonderborg", "unknown", { history: [] }),
};
const hass = { config: { time_zone: "Europe/Copenhagen" }, locale: { language: "en-GB" }, states };
function sensorCard(type, config, updates = {}) {
  const { card } = load(type);
  card.setConfig(config);
  card.hass = { ...hass, ...updates };
  return card.shadowRoot.innerHTML.replace(/<style>[\s\S]*?<\/style>/, "");
}

test("balance shows the actual Odense amount and only current-month runs, newest first", () => {
  const html = sensorCard("laundry-balance-card", { venue: odense, entity: entity(odense, "next_booking") });
  assert.match(html, /60\.71 DKK[\s\S]*November 2026[\s\S]*3 runs[\s\S]*Dryer 3[\s\S]*Washer 2[\s\S]*Sun 1 Nov · 37 min[\s\S]*Midnight wash/);
  assert.match(html, /class="price">15\.00 DKK/);
  assert.match(html, /Price unavailable/);
  assert.doesNotMatch(html, /Older wash|99\.00|-12\.00|<select\b|<button\b|[‹›←→]/);
  for (const price of ["60.71 DKK", "15.00 DKK", "8.00 DKK"]) assert.equal(html.split(price).length - 1, 1);
});

test("balance allows pinning by entry or balance entity and shows an honest empty state", () => {
  for (const config of [{ entry_id: "sonderborg" }, { entity: entity(sonderborg, "balance") }]) {
    const html = sensorCard("laundry-balance-card", config);
    assert.match(html, /-12\.00 DKK[\s\S]*0 runs[\s\S]*No laundry runs this month/);
    assert.doesNotMatch(html, /60\.71|<select\b|<button\b/);
  }
  assert.match(sensorCard("laundry-balance-card", {}), /Configure.*venue.*entity.*entry_id/);
});

test("availability renders all 28 slots under seven local days, with honest statuses and no controls", () => {
  const id = entity(odense, "next_booking");
  const groups = [{ name: "VASK", slots: Array.from({ length: 28 }, (_, i) => {
    const day = 1 + Math.floor(i / 4);
    const hour = 7 + (i % 4) * 4;
    const start = Date.UTC(2026, 10, day, hour);
    return { start: new Date(start).toISOString(), end: new Date(start + 14_400_000).toISOString(), free: i % 2 === 0 };
  }).reverse() }];
  const html = sensorCard("laundry-availability-card", { venue: odense, entity: id }, { states: {
    ...states, [id]: state(odense, "odense", "unknown", { groups }),
  } });
  assert.match(html, /VASK[\s\S]*Sun 1 Nov[\s\S]*08:00–12:00[\s\S]*Free[\s\S]*12:00–16:00[\s\S]*Taken/);
  assert.match(html, /Sat 7 Nov/);
  assert.equal((html.match(/class="slot"/g) || []).length, 28);
  assert.match(html, /Taken.*not bookable.*not necessarily occupied/);
  assert.doesNotMatch(html, /<button\b|<select\b/);
  assert.match(sensorCard("laundry-availability-card", { venue: odense }), /No availability slots reported/);
});

for (const refused of [false, true]) {
  test(`availability submits a group slot and ${refused ? "shows the portal refusal" : "renders the refreshed slot"}`, async () => {
    const { card } = load("laundry-availability-card");
    const id = entity(odense, "next_booking");
    const start = "2026-12-20T07:00:00+01:00";
    const slot = { start, end: "2026-12-20T11:00:00+01:00", free: true };
    const payloads = [];
    const callService = async (...args) => {
      payloads.push(JSON.parse(JSON.stringify(args)));
      if (refused) throw new Error("Ingen flere reservationer <VASK>");
      update(false);
      return { response: { reservation_id: `${odense}:VASK:2026-12-20T07:00` } };
    };
    const update = (free) => { card.hass = { ...hass, callService, states: {
      ...states, [id]: state(odense, "odense", "unknown", {
        booking_available: true, groups: [{ name: "VASK", slots: [{ ...slot, free }, {
          start: slot.end, end: "2026-12-20T15:00:00+01:00", free: false,
        }] }],
      }),
    } }; };
    card.setConfig({ venue: odense, entity: id, read_only: true });
    update(true);
    assert.doesNotMatch(card.shadowRoot.innerHTML, /data-book-slot/);
    card.setConfig({ venue: odense, entity: id });
    assert.equal((card.shadowRoot.innerHTML.match(/data-book-slot/g) || []).length, 1);
    await card.shadowRoot.onclick({ target: { closest: () => ({ dataset: { bookSlot: "0" } }) } });
    assert.deepEqual(payloads, [["laundry_hub", "book", {
      machine_id: "VASK", venue_id: odense, entry_id: "odense", start,
    }, null, false, true]]);
    if (refused) {
      assert.match(card.shadowRoot.innerHTML, /Ingen flere reservationer &lt;VASK&gt;/);
      assert.match(card.shadowRoot.innerHTML, /data-book-slot/);
    } else {
      assert.match(card.shadowRoot.innerHTML, /Reservation booked/);
      assert.doesNotMatch(card.shadowRoot.innerHTML, /data-book-slot/);
    }
  });
}
