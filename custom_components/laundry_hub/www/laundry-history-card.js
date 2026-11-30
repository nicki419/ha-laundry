/* Laundry Hub: a read-only Lovelace card for the account's laundry runs. */
import { dateTimeSettings, laundryDateTime } from "./laundry-date-time.js";

const CARD_VERSION = "1.0.1";
const CARD_TYPES = ["laundry-history-card", "laundry-history-card-v1"];
const DEFAULT_HEIGHT = "400px";
const MIN_HEIGHT = 160;
const MAX_HEIGHT = 800;
const CSS_LENGTH = /^(\d+(?:\.\d+)?|\.\d+)(px|r?em|ch|ex|r?lh|[dsl]?v(?:h|w|min|max)|cm|mm|in|pt|pc|q)$/i;

const STYLE = `
  ha-card { padding: 16px; color: var(--primary-text-color); }
  h2 { margin: 0 0 12px; font-size: 1.15rem; font-weight: 500; }
  .run-list-frame { position: relative; }
  .run-list-frame[data-more-below]::after { content: ""; position: absolute;
    inset: auto 0 0; height: 12px; z-index: 2; pointer-events: none;
    background: linear-gradient(transparent, var(--ha-card-background, var(--card-background-color)));
    border-bottom: 1px solid var(--divider-color); }
  .run-list { min-height: ${MIN_HEIGHT}px; max-height: ${MAX_HEIGHT}px;
    overflow-y: auto; -webkit-overflow-scrolling: touch; scrollbar-gutter: stable; }
  section + section { margin-top: 16px; }
  .month-heading { position: sticky; top: 0; z-index: 1; margin: 0;
    background: var(--ha-card-background, var(--card-background-color)); }
  .chip { display: inline-flex; padding: 3px 10px; border-radius: 999px;
    font-size: .82rem; font-weight: 500; margin: 0 0 4px;
    background: var(--secondary-background-color, rgba(127,127,127,.12)); }
  ul { margin: 0; padding: 0; list-style: none; }
  .row { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 6px 12px;
    align-items: center; padding: 8px 0; overflow-wrap: anywhere; }
  .row + .row { border-top: 1px solid var(--divider-color, rgba(127,127,127,.24)); }
  .machine { font-weight: 500; font-size: .95rem; }
  .meta, .empty, footer { color: var(--secondary-text-color); font-size: .8rem; }
  .price { text-align: right; white-space: nowrap; font-weight: 600;
    font-variant-numeric: tabular-nums; }
  .price.meta { font-weight: 400; white-space: normal; }
  footer { margin-top: 12px; text-align: right; }
`;

function listHeight(value) {
  const pixels = (amount) => `${Math.min(MAX_HEIGHT, Math.max(MIN_HEIGHT, amount))}px`;
  if (Number.isFinite(value)) return pixels(value);
  if (typeof value !== "string") return DEFAULT_HEIGHT;
  const length = CSS_LENGTH.exec(value.trim().toLowerCase());
  if (!length) return DEFAULT_HEIGHT;
  const amount = Number(length[1]);
  if (!Number.isFinite(amount)) return DEFAULT_HEIGHT;
  if (length[2] === "px") return pixels(amount);
  return amount > 0 ? length[0] : DEFAULT_HEIGHT;
}

function escapeHtml(text) {
  return String(text ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[char]));
}

function hasPrice(run) {
  return Number.isFinite(run.price) && /^[A-Z]{3}$/.test(run.currency);
}

function datedRuns(history, dates) {
  return history.flatMap((run) => {
    const at = run?.started || run?.finished;
    const instant = Date.parse(at);
    return Number.isFinite(instant) && typeof run?.machine === "string"
      ? [{ run, instant, date: dates.dayKey(instant) }] : [];
  }).sort((a, b) => b.instant - a.instant);
}

function summary(items, money) {
  const counts = { washer: 0, dryer: 0, other: 0 };
  const cents = new Map();
  let priced = 0;
  for (const { run } of items) {
    counts[run.kind === "washer" ? "washer" : run.kind === "dryer" ? "dryer" : "other"]++;
    if (!hasPrice(run)) continue;
    priced++;
    cents.set(run.currency, (cents.get(run.currency) || 0) + Math.round(run.price * 100));
  }
  const count = [
    counts.washer && `${counts.washer} ${counts.washer === 1 ? "wash" : "washes"}`,
    counts.dryer && `${counts.dryer} ${counts.dryer === 1 ? "dry" : "dries"}`,
    counts.other && `${counts.other} ${counts.other === 1 ? "other run" : "other runs"}`,
  ].filter(Boolean).join(", ");
  const unpriced = items.length - priced;
  // A single priced row already shows the entire amount. Don't repeat it as a total.
  const totals = priced > 1 ? [...cents].map(([currency, total]) => money(total / 100, currency)) : [];
  const total = totals.join(" + ");
  return [count, total && `${total}${unpriced ? " known" : ""}`, unpriced && `${unpriced} unpriced`]
    .filter(Boolean).join(" · ");
}

function row({ run, instant }, dates, money) {
  const clock = (value) => {
    const at = Date.parse(value);
    return Number.isFinite(at) ? dates.clock(at) : undefined;
  };
  const start = clock(run.started);
  const finish = clock(run.finished);
  const range = start && finish ? `${start}–${finish}`
    : start ? `Charged ${start}` : `Finished ${finish}`;
  const duration = Number.isFinite(run.duration_min) ? `${run.duration_min} min` : null;
  const details = [dates.day(instant), range, duration].filter(Boolean).join(" · ");
  return `<li class="row">
    <div><div class="machine">${escapeHtml(run.machine)}</div>
      <div class="meta">${escapeHtml(details)}</div>
      ${run.programme ? `<div class="meta">${escapeHtml(run.programme)}</div>` : ""}</div>
    ${hasPrice(run) ? `<div class="price">${escapeHtml(money(run.price, run.currency))}</div>`
      : '<div class="price meta">Price unavailable</div>'}
  </li>`;
}

class LaundryHistoryCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = {};
  }

  static getStubConfig() { return {}; }

  setConfig(config) {
    this._config = { ...config };
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  getCardSize() { return 4; }

  connectedCallback() { this._watchRunList(); }

  disconnectedCallback() { this._listObserver?.disconnect(); }

  _watchRunList() {
    this._listObserver?.disconnect();
    const list = this.shadowRoot.querySelector(".run-list");
    if (!list) return;
    const updateEdge = () => {
      // Scroll offsets may be fractional, while the element heights are rounded.
      const remaining = list.scrollHeight - list.clientHeight - Math.max(0, list.scrollTop);
      list.parentElement.toggleAttribute("data-more-below", remaining > 1);
    };
    list.onscroll = updateEdge;
    updateEdge();
    if (typeof ResizeObserver === "function") {
      this._listObserver = new ResizeObserver(updateEdge);
      this._listObserver.observe(list);
      for (const month of list.children) this._listObserver.observe(month);
    }
  }

  _render() {
    const states = this._hass?.states || {};
    const sources = this._config.entity ? [states[this._config.entity]].filter(Boolean)
      : Object.entries(states).filter(([id, state]) => id.startsWith("sensor.")
        && Array.isArray(state.attributes?.history) && !state.attributes?.machine_id)
        .map(([, state]) => state);
    const source = sources.length === 1 ? sources[0] : null;
    const history = source?.state !== "unavailable" && Array.isArray(source?.attributes?.history)
      ? source.attributes.history : [];
    const dateTime = dateTimeSettings(this._hass);
    const moneyLocale = this._hass?.language || "en";
    const signature = JSON.stringify([sources.length, source?.state === "unavailable", history,
      source?.attributes?.history_truncated, this._config, dateTime, moneyLocale]);
    if (signature === this._signature) return;
    this._signature = signature;

    const dates = laundryDateTime(dateTime);
    const amounts = new Intl.NumberFormat(moneyLocale, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    const money = (price, currency) => `${amounts.format(price)} ${currency}`;
    const groups = new Map();
    for (const item of datedRuns(history, dates)) {
      const month = item.date.slice(0, 7);
      if (!groups.has(month)) groups.set(month, []);
      groups.get(month).push(item);
    }
    const sections = [...groups].sort(([a], [b]) => b.localeCompare(a)).map(([, items]) => `
      <section><h3 class="month-heading"><span class="chip">${escapeHtml(dates.month(items[0].instant))}: ${escapeHtml(summary(items, money))}</span></h3>
        <ul>${items.map((item) => row(item, dates, money)).join("")}</ul>
      </section>`).join("");
    const empty = sources.length > 1 ? "Choose a laundry history sensor with the entity setting."
      : source?.state === "unavailable" || (this._config.entity && !source)
        ? "Laundry history sensor unavailable." : "No laundry runs yet.";
    this.shadowRoot.innerHTML = `<style>${STYLE}</style><ha-card>
      <h2>${escapeHtml(this._config.title || "Laundry history")}</h2>
      ${source?.attributes?.history_truncated && sections ? '<p class="meta">Showing the latest 30 runs. Totals cover the runs shown.</p>' : ""}
      ${sections ? `<div class="run-list-frame">
        <div class="run-list" style="height: ${listHeight(this._config.height)}" tabindex="0" role="region" aria-label="Laundry runs">${sections}</div>
      </div>` : `<p class="empty">${empty}</p>`}
      <footer>Laundry Hub ${CARD_VERSION}</footer>
    </ha-card>`;
    if (this.isConnected) this._watchRunList();
  }
}

for (const type of CARD_TYPES) {
  // The Custom Element Registry requires a distinct constructor for each name.
  if (!customElements.get(type)) customElements.define(type, class extends LaundryHistoryCard {});
}
window.customCards = window.customCards || [];
const pickerType = CARD_TYPES[1];
if (!window.customCards.some((card) => card.type === pickerType)) {
  window.customCards.push({ type: pickerType, name: "Laundry History", preview: true,
    description: "Personal laundry runs grouped by month, with each run’s actual charge." });
}
