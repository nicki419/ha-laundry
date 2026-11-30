/* Laundry Hub: a read-only Lovelace card for the account's laundry runs. */
const CARD_VERSION = "1.0.0";
const CARD_TYPES = ["laundry-history-card", "laundry-history-card-v1"];

const STYLE = `
  ha-card { padding: 16px; color: var(--primary-text-color); }
  h2 { margin: 0 0 12px; font-size: 1.15rem; font-weight: 500; }
  section + section { margin-top: 16px; }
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

function escapeHtml(text) {
  return String(text ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[char]));
}

function hasPrice(run) {
  return Number.isFinite(run.price) && /^[A-Z]{3}$/.test(run.currency);
}

function datedRuns(history) {
  return history.flatMap((run) => {
    const at = run?.started || run?.finished;
    const instant = Date.parse(at);
    return Number.isFinite(instant) && typeof run?.machine === "string"
      ? [{ run, instant, date: at.slice(0, 10) }] : [];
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

function row({ run, date }, day, money) {
  const start = run.started?.slice(11, 16);
  const finish = run.finished?.slice(11, 16);
  const range = start && finish ? `${start}–${finish}`
    : start ? `Charged ${start}` : `Finished ${finish}`;
  const duration = Number.isFinite(run.duration_min) ? `${run.duration_min} min` : null;
  const details = [day(date), range, duration].filter(Boolean).join(" · ");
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

  _render() {
    const states = this._hass?.states || {};
    const sources = this._config.entity ? [states[this._config.entity]].filter(Boolean)
      : Object.entries(states).filter(([id, state]) => id.startsWith("sensor.")
        && Array.isArray(state.attributes?.history) && !state.attributes?.machine_id)
        .map(([, state]) => state);
    const source = sources.length === 1 ? sources[0] : null;
    const history = source?.state !== "unavailable" && Array.isArray(source?.attributes?.history)
      ? source.attributes.history : [];
    const locale = this._hass?.language || "en";
    const signature = JSON.stringify([sources.length, source?.state === "unavailable", history,
      source?.attributes?.history_truncated, this._config, locale]);
    if (signature === this._signature) return;
    this._signature = signature;

    const monthFormat = new Intl.DateTimeFormat(locale, { month: "long", year: "numeric", timeZone: "UTC" });
    const dayFormat = new Intl.DateTimeFormat(locale, { weekday: "short", month: "short", day: "numeric", timeZone: "UTC" });
    const amounts = new Intl.NumberFormat(locale, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    const money = (price, currency) => `${amounts.format(price)} ${currency}`;
    const groups = new Map();
    for (const item of datedRuns(history)) {
      const month = item.date.slice(0, 7);
      if (!groups.has(month)) groups.set(month, []);
      groups.get(month).push(item);
    }
    const sections = [...groups].sort(([a], [b]) => b.localeCompare(a)).map(([month, items]) => `
      <section><h3 class="chip">${escapeHtml(monthFormat.format(new Date(`${month}-01`)))}: ${escapeHtml(summary(items, money))}</h3>
        <ul>${items.map((item) => row(item, (date) => dayFormat.format(new Date(date)), money)).join("")}</ul>
      </section>`).join("");
    const empty = sources.length > 1 ? "Choose a laundry history sensor with the entity setting."
      : source?.state === "unavailable" || (this._config.entity && !source)
        ? "Laundry history sensor unavailable." : "No laundry runs yet.";
    this.shadowRoot.innerHTML = `<style>${STYLE}</style><ha-card>
      <h2>${escapeHtml(this._config.title || "Laundry history")}</h2>
      ${source?.attributes?.history_truncated && sections ? '<p class="meta">Showing the latest 30 runs. Totals cover the runs shown.</p>' : ""}
      ${sections || `<p class="empty">${empty}</p>`}
      <footer>Laundry Hub ${CARD_VERSION}</footer>
    </ha-card>`;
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
