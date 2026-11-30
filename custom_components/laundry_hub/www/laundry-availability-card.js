/* Laundry Hub: read-only provider availability, not machine status. */
import { dateTimeSettings, laundryDateTime } from "./laundry-date-time.js";
import { escapeHtml, isPinned, scopedSensor, scopedSensors } from "./laundry-card-data.js";

const CARD_VERSION = "1.0.0";
const CARD_TYPES = ["laundry-availability-card", "laundry-availability-card-v1"];
const STYLE = `
  ha-card { padding: 16px; color: var(--primary-text-color); }
  h2 { margin: 0 0 12px; font-size: 1.15rem; font-weight: 500; }
  h3 { margin: 12px 0 8px; font-size: .95rem; }
  .week { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(126px, 100%), 1fr)); gap: 8px; }
  .day { min-width: 0; border-radius: 10px; padding: 8px;
    background: var(--secondary-background-color, rgba(127,127,127,.10)); }
  h4 { margin: 0 0 4px; font-size: .83rem; font-weight: 600; }
  ul { padding: 0; margin: 0; list-style: none; }
  .slot { display: flex; justify-content: space-between; flex-wrap: wrap; gap: 2px 6px;
    padding: 4px 0; font-size: .78rem; font-variant-numeric: tabular-nums; }
  .slot + .slot { border-top: 1px solid var(--divider-color, rgba(127,127,127,.24)); }
  .free { color: var(--success-color, #2e7d32); }
  .taken, p, footer { color: var(--secondary-text-color); }
  p, footer { font-size: .8rem; }
  footer { margin-top: 12px; text-align: right; }
`;

function renderGroup(group, dates) {
  if (!Array.isArray(group?.slots)) return "";
  const slots = group.slots.flatMap((slot) => {
    const start = Date.parse(slot?.start);
    const end = Date.parse(slot?.end);
    return Number.isFinite(start) && end > start && typeof slot.free === "boolean"
      ? [{ start, end, free: slot.free }] : [];
  }).sort((a, b) => a.start - b.start);
  if (!slots.length) return "";
  const days = new Map();
  for (const slot of slots) {
    const key = dates.dayKey(slot.start);
    if (!days.has(key)) days.set(key, []);
    days.get(key).push(slot);
  }
  const grid = [...days.values()].map((day) => `<div class="day"><h4>${escapeHtml(dates.day(day[0].start))}</h4>
    <ul>${day.map(({ start, end, free }) => `<li class="slot"><span>${escapeHtml(dates.clock(start))}–${escapeHtml(dates.clock(end))}</span>
      ${free ? '<span class="free">Free</span>' : '<span class="taken">Taken</span>'}</li>`).join("")}</ul></div>`);
  return `<section><h3>${escapeHtml(group.name || "Slots")}</h3><div class="week">${grid.join("")}</div></section>`;
}

class LaundryAvailabilityCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = {};
  }

  static getStubConfig() { return { entity: "sensor.laundry_next_booking" }; }
  getCardSize() { return 5; }

  setConfig(config) { this._config = { ...config }; this._render(); }
  set hass(hass) { this._hass = hass; this._render(); }

  _render() {
    const config = this._config;
    const source = scopedSensor(scopedSensors(this._hass, config), config.entity, (id, attrs) =>
      Array.isArray(attrs.groups) || /_next_booking(?:_\d+)?$/.test(id));
    const available = !!source && source.state !== "unavailable";
    const groups = available && Array.isArray(source.attributes?.groups) ? source.attributes.groups : [];
    const settings = dateTimeSettings(this._hass);
    const signature = JSON.stringify([config, available, groups, settings]);
    if (signature === this._signature) return;
    this._signature = signature;
    const dates = laundryDateTime(settings);
    const week = groups.map((group) => renderGroup(group, dates)).join("");
    const empty = !isPinned(config) ? "Configure a venue, entity, or entry_id for this card."
      : available ? "No availability slots reported." : "Laundry availability unavailable.";
    this.shadowRoot.innerHTML = `<style>${STYLE}</style><ha-card>
      <h2>${escapeHtml(config.title || "This week’s availability")}</h2>
      ${week || `<p>${empty}</p>`}
      ${week ? '<p>“Taken” means not bookable in the portal, not necessarily occupied.</p>' : ""}
      <footer>Laundry Hub ${CARD_VERSION}</footer></ha-card>`;
  }
}

for (const type of CARD_TYPES) {
  if (!customElements.get(type)) customElements.define(type, class extends LaundryAvailabilityCard {});
}
window.customCards = window.customCards || [];
const pickerType = CARD_TYPES[1];
if (!window.customCards.some((entry) => entry.type === pickerType)) {
  window.customCards.push({ type: pickerType, name: "Laundry Availability",
    description: "Read-only weekly laundry availability." });
}
