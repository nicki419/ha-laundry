/* Laundry Hub: account balance and current calendar month's personal runs. */
import { dateTimeSettings, laundryDateTime } from "./laundry-date-time.js";
import { escapeHtml, isBalance, isPinned, scopedSensor, scopedSensors } from "./laundry-card-data.js";

const CARD_VERSION = "1.0.0";
const CARD_TYPES = ["laundry-balance-card", "laundry-balance-card-v1"];
const STYLE = `
  ha-card { padding: 16px; color: var(--primary-text-color); }
  h2 { margin: 0 0 6px; font-size: 1.15rem; font-weight: 500; }
  .balance { font-size: 1.5rem; font-weight: 600; font-variant-numeric: tabular-nums; }
  .count { margin: 14px 0 4px; font-weight: 500; }
  .runs { max-height: 400px; overflow-y: auto; -webkit-overflow-scrolling: touch;
    scrollbar-gutter: stable; }
  ul { margin: 0; padding: 0; list-style: none; }
  li { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center;
    overflow-wrap: anywhere; gap: 8px; padding: 8px 0; }
  li + li { border-top: 1px solid var(--divider-color, rgba(127,127,127,.24)); }
  .price { text-align: right; font-weight: 600; font-variant-numeric: tabular-nums; }
  .meta, footer { color: var(--secondary-text-color); font-size: .8rem; }
  footer { margin-top: 12px; text-align: right; }
`;

function monthRuns(history, dates, month) {
  // history_periods are statement totals (sometimes including adjustments), not runs.
  return history.flatMap((run) => {
    const at = Date.parse(run?.started || run?.finished);
    return typeof run?.machine === "string" && Number.isFinite(at) && dates.dayKey(at).startsWith(month)
      ? [{ run, at }] : [];
  }).sort((a, b) => b.at - a.at);
}

class LaundryBalanceCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = {};
  }

  static getStubConfig() { return { entity: "sensor.laundry_next_booking" }; }
  getCardSize() { return 4; }

  setConfig(config) { this._config = { ...config }; this._render(); }
  set hass(hass) { this._hass = hass; this._render(); }

  _render() {
    const config = this._config;
    const sensors = scopedSensors(this._hass, config);
    const balance = scopedSensor(sensors, config.entity, isBalance);
    const source = scopedSensor(sensors, config.entity, (id, attrs) => Array.isArray(attrs.history)
      || /_next_booking(?:_\d+)?$/.test(id));
    const history = source?.state !== "unavailable" && Array.isArray(source?.attributes?.history)
      ? source.attributes.history : undefined;
    const settings = dateTimeSettings(this._hass);
    const dates = laundryDateTime(settings);
    const now = Date.now();
    const month = dates.dayKey(now).slice(0, 7);
    const currency = balance?.attributes?.unit_of_measurement;
    const amount = String(balance?.state ?? "").trim();
    const signature = JSON.stringify([config, history, source?.attributes?.history_truncated,
      settings, month, currency, amount]);
    if (signature === this._signature) return;
    this._signature = signature;

    const formatter = new Intl.NumberFormat(settings.locale, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    const money = (value, currency) => `${formatter.format(value)}${currency ? ` ${currency}` : ""}`;
    const balanceLabel = amount && Number.isFinite(Number(amount)) ? money(Number(amount), currency) : "Balance unavailable";
    const rows = monthRuns(history || [], dates, month);
    const list = rows.map(({ run, at }) => `<li><div>${escapeHtml(run.machine)}
      <div class="meta">${escapeHtml(dates.day(at))}${Number.isFinite(run.duration_min) ? ` · ${run.duration_min} min` : ""}</div></div>
      ${Number.isFinite(run.price) && /^[A-Z]{3}$/.test(run.currency)
        ? `<div class="price">${escapeHtml(money(run.price, run.currency))}</div>`
        : '<div class="price meta">Price unavailable</div>'}</li>`).join("");
    const details = !isPinned(config) ? '<p class="meta">Configure a venue, entity, or entry_id for this card.</p>' : `
      <div class="balance">${escapeHtml(balanceLabel)}</div>
      <div class="count">${escapeHtml(dates.month(now))}${history ? ` · ${rows.length} ${rows.length === 1 ? "run" : "runs"}` : ""}</div>
      ${list ? `<div class="runs" tabindex="0" role="region" aria-label="Current month’s runs"><ul>${list}</ul></div>`
        : `<p class="meta">${history ? "No laundry runs this month." : "Laundry history unavailable."}</p>`}
      ${history && source.attributes.history_truncated ? '<p class="meta">Based on the latest 30 runs reported by the provider.</p>' : ""}`;
    this.shadowRoot.innerHTML = `<style>${STYLE}</style><ha-card>
      <h2>${escapeHtml(config.title || "Account balance")}</h2>${details}
      <footer>Laundry Hub ${CARD_VERSION}</footer></ha-card>`;
  }
}

for (const type of CARD_TYPES) {
  if (!customElements.get(type)) customElements.define(type, class extends LaundryBalanceCard {});
}
window.customCards = window.customCards || [];
const pickerType = CARD_TYPES[1];
if (!window.customCards.some((entry) => entry.type === pickerType)) {
  window.customCards.push({ type: pickerType, name: "Laundry Balance",
    description: "Account balance and the current month’s laundry runs." });
}
