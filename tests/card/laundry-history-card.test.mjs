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

function makeCard(history, attrs = {}, config = {}, moreStates = {}) {
  const { tags } = load();
  const card = new (tags.get("laundry-history-card-v1"))();
  card.setConfig(config);
  card.hass = { language: "en-US", states: {
    [entity]: { state: "unknown", attributes: { history, ...attrs } },
    ...moreStates,
  } };
  return card;
}

function render(...args) {
  return makeCard(...args).shadowRoot.innerHTML.replace(/<style>[\s\S]*?<\/style>/, "");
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

test("the fixed-height run list scrolls without the title, summary note or footer", () => {
  const html = makeCard(november, { history_truncated: true }).shadowRoot.innerHTML;
  assert.match(html, /\.run-list\s*\{[^}]*overflow-y: auto;[^}]*-webkit-overflow-scrolling: touch;[^}]*scrollbar-gutter: stable;/);
  assert.match(html, /<h2>Laundry history<\/h2>\s*<p class="meta">Showing the latest 30 runs\. Totals cover the runs shown\.<\/p>\s*<div class="run-list-frame">\s*<div class="run-list" style="height: 400px"[^>]*>\s*<section>[\s\S]*<li class="row">[\s\S]*<\/section>\s*<\/div>\s*<\/div>\s*<footer>/);
});

test("height accepts pixel numbers and CSS lengths within the supported bounds", () => {
  for (const [height, expected] of [
    [340, "340px"], [" 340px ", "340px"], ["50vh", "50vh"], ["22rem", "22rem"],
    [-1, "160px"], [1200, "800px"], ["80px", "160px"], ["900px", "800px"],
  ]) {
    assert.ok(render(november, {}, { height }).includes(`style="height: ${expected}"`), String(height));
  }
  assert.match(makeCard(november).shadowRoot.innerHTML, /\.run-list\s*\{[^}]*min-height: 160px;[^}]*max-height: 800px;/);
});

test("invalid height values fall back to 400px", () => {
  for (const height of [true, Infinity, NaN, "340", "auto", "50%", "20junk", "0vh", "-2em",
    '300px" onclick="alert(1)', "340px; color: red"]) {
    assert.match(render(november, {}, { height }), /style="height: 400px"/, String(height));
  }
});

test("the theme border shows only while more rows are below the viewport", () => {
  const card = makeCard(november);
  const attributes = new Set();
  const list = {
    scrollTop: 0, scrollHeight: 640, clientHeight: 400,
    parentElement: { toggleAttribute(name, visible) {
      if (visible) attributes.add(name);
      else attributes.delete(name);
    } },
    children: [],
  };
  card.shadowRoot.querySelector = (selector) => selector === ".run-list" ? list : null;
  assert.match(card.shadowRoot.innerHTML, /\.run-list-frame\[data-more-below\]::after\s*\{[^}]*border-bottom: 1px solid var\(--divider-color\);/);
  card.connectedCallback();
  assert.ok(attributes.has("data-more-below"));
  list.scrollTop = 240;
  list.onscroll();
  assert.ok(!attributes.has("data-more-below"));
  list.scrollTop = 170;
  list.onscroll();
  assert.ok(attributes.has("data-more-below"));
  list.scrollTop = 0;
  list.scrollHeight = 400;
  list.onscroll();
  assert.ok(!attributes.has("data-more-below"));
});

test("month headings stick within the run list with a theme background", () => {
  const html = makeCard(november).shadowRoot.innerHTML;
  assert.match(html, /\.month-heading\s*\{[^}]*position: sticky;[^}]*top: 0;[^}]*background: var\(--ha-card-background, var\(--card-background-color\)\);/);
  assert.match(html, /<section><h3 class="month-heading"><span class="chip">November 2026:/);
});

test("empty history has a clear state and a version footer without a fixed-height list", () => {
  const html = render([], { history_truncated: true }, { height: 600 });
  assert.match(html, /No laundry runs yet[\s\S]*Laundry Hub 1\.0\.1/);
  assert.doesNotMatch(html, /class="run-list"|height:|Showing the latest/);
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
