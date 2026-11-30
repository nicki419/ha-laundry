import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const cardPath = new URL("../../custom_components/laundry_hub/www/laundry-history-card.js", import.meta.url);
const entity = "sensor.testvej_1_next_booking";

function load(stale = false) {
  class Element {
    attachShadow() { this.shadowRoot = { innerHTML: "" }; }
  }
  class Stale extends Element {}
  const tags = new Map(stale ? [["laundry-history-card", Stale]] : []);
  const window = {};
  vm.runInNewContext(readFileSync(cardPath, "utf8"), {
    window, HTMLElement: Element,
    customElements: { get: (name) => tags.get(name), define: (name, card) => tags.set(name, card) },
  });
  return { tags, window, Stale };
}

function render(history, attrs = {}, config = {}, moreStates = {}) {
  const { tags } = load();
  const card = new (tags.get("laundry-history-card-v1"))();
  card.setConfig(config);
  card.hass = { language: "en-US", states: {
    [entity]: { state: "unknown", attributes: { history, ...attrs } },
    ...moreStates,
  } };
  return card.shadowRoot.innerHTML.replace(/<style>[\s\S]*?<\/style>/, "");
}

const november = [
  { machine: "Washer 3", kind: "washer", started: "2026-11-29T18:08:00+01:00",
    finished: "2026-11-29T18:54:00+01:00", duration_min: 46,
    programme: "Wool & <test>", price: 12, currency: "DKK" },
  { machine: "Washer 4", kind: "washer", started: "2026-11-22T08:00:00+01:00",
    duration_min: 60, price: 14.5, currency: "DKK" },
];

test("monthly heading shows the count and sum, without repeating displayed amounts", () => {
  const html = render(november, { balance_display: "999.00 DKK",
    history_periods: [{ period_label: "2026-11-29", period_total: 12, currency: "DKK" }] });
  assert.match(html, /November 2026: 2 washes[^<]*26\.50 DKK/);
  for (const amount of ["12.00 DKK", "14.50 DKK", "26.50 DKK"]) {
    assert.equal(html.split(amount).length - 1, 1, amount);
  }
  assert.doesNotMatch(html, /999\.00/);
});

test("run rows show local weekday, machine, time range or duration, programme and price", () => {
  const html = render(november);
  assert.match(html, /Sun, Nov 29/);
  assert.match(html, /Washer 3/);
  assert.match(html, /18:08–18:54/);
  assert.match(html, /Wool &amp; &lt;test&gt;/);
  assert.match(html, /class="price">12\.00 DKK/);
  assert.match(html, /Washer 4[\s\S]*60 min/);
});

test("months and rows sort newest first using statement-local dates", () => {
  const html = render([
    { machine: "Older dryer", kind: "dryer", started: "2026-10-31T23:30:00-04:00",
      price: 5, currency: "DKK" },
    ...november.toReversed(),
  ], { history_truncated: true });
  assert.match(html, /November 2026[\s\S]*Washer 3[\s\S]*Washer 4[\s\S]*October 2026: 1 dry[\s\S]*Older dryer/);
  assert.match(html, /Showing the latest 30 runs/);
  assert.equal(html.split("5.00 DKK").length - 1, 1);
});

test("missing prices are not zero and partial summaries are labelled", () => {
  const html = render([...november, { machine: "Washer 6", kind: "washer",
    finished: "2026-11-21T10:30:00+01:00", price: null }]);
  assert.match(html, /3 washes[^<]*26\.50 DKK known[^<]*1 unpriced/);
  assert.match(html, /Washer 6[\s\S]*Finished 10:30[\s\S]*Price unavailable/);
  assert.match(render([{ ...november[0], price: 0 }]), /class="price">0\.00 DKK/);
});

test("empty history has a clear state and a version footer", () => {
  assert.match(render([]), /No laundry runs yet[\s\S]*Laundry Hub 1\.0\.0/);
});

test("does not mix histories across sensors; explicit entity selects one", () => {
  const more = { "sensor.other_next_booking": { attributes: { history: [november[0]] } } };
  assert.match(render([], {}, {}, more), /Choose a laundry history sensor/);
  assert.doesNotMatch(render([], {}, {}, more), /Washer 3/);
  assert.match(render([], {}, { entity: "sensor.other_next_booking" }, more), /Washer 3/);
});

test("registers both names and picker metadata even with a stale base element", () => {
  const { tags, window } = load();
  assert.notEqual(tags.get("laundry-history-card"), undefined);
  assert.notEqual(tags.get("laundry-history-card-v1"), undefined);
  assert.ok(window.customCards.some((entry) => entry.type === "laundry-history-card-v1"
    && entry.description && entry.preview === true));
  const stale = load(true);
  assert.equal(stale.tags.get("laundry-history-card"), stale.Stale);
  assert.notEqual(stale.tags.get("laundry-history-card-v1"), stale.Stale);
});
