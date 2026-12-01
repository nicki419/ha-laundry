/* Laundry Hub: provider group availability and slot booking. */
import { dateTimeSettings, laundryDateTime } from "./laundry-date-time.js";
import { escapeHtml, isPinned, scopedSensor, scopedSensors } from "./laundry-card-data.js";

const CARD_VERSION = "1.1.0";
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
  .book { cursor: pointer; color: var(--primary-color); background: transparent;
    border: 1px solid currentColor; border-radius: 6px; padding: 2px 6px; font: inherit; }
  .book:disabled { opacity: .5; cursor: default; }
  .error { color: var(--error-color, #b71c1c); }
  .taken, p, footer { color: var(--secondary-text-color); }
  p, footer { font-size: .8rem; }
  footer { margin-top: 12px; text-align: right; }
`;

function renderGroup(group, dates, renderBook) {
  if (!Array.isArray(group?.slots)) return "";
  const slots = group.slots.flatMap((slot) => {
    const start = Date.parse(slot?.start);
    const end = Date.parse(slot?.end);
    return Number.isFinite(start) && end > start && typeof slot.free === "boolean"
      ? [{ start, end, free: slot.free, iso: slot.start }] : [];
  }).sort((a, b) => a.start - b.start);
  if (!slots.length) return "";
  const days = new Map();
  for (const slot of slots) {
    const key = dates.dayKey(slot.start);
    if (!days.has(key)) days.set(key, []);
    days.get(key).push(slot);
  }
  const grid = [...days.values()].map((day) => `<div class="day"><h4>${escapeHtml(dates.day(day[0].start))}</h4>
    <ul>${day.map(({ start, end, free, iso }) => `<li class="slot"><span>${escapeHtml(dates.clock(start))}–${escapeHtml(dates.clock(end))}</span>
      ${free ? renderBook(group.name, iso, start) || '<span class="free">Free</span>' : '<span class="taken">Taken</span>'}</li>`).join("")}</ul></div>`);
  return `<section><h3>${escapeHtml(group.name || "Slots")}</h3><div class="week">${grid.join("")}</div></section>`;
}

class LaundryAvailabilityCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = {};
    this.shadowRoot.addEventListener("click", (event) => {
      const button = event.target.closest?.("[data-book-slot]");
      if (button) return this._book(this._actions[button.dataset.bookSlot]);
    });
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
    const attrs = source?.attributes;
    const groups = available && Array.isArray(attrs?.groups) ? attrs.groups : [];
    const venue = attrs?.venue_id;
    const entry = attrs?.entry_id;
    const canBook = config.read_only !== true && attrs?.booking_available === true && !!venue;
    const settings = dateTimeSettings(this._hass);
    const signature = JSON.stringify([config, available, groups, settings, canBook, venue, entry,
      this._busy, this._message, this._error]);
    if (signature === this._signature) return;
    this._signature = signature;
    const dates = laundryDateTime(settings);
    this._actions = [];
    const renderBook = (group, iso, start) => {
      if (!canBook || !group || start <= Date.now()) return "";
      const index = this._actions.push({ machine_id: group, venue_id: venue, start: iso,
        ...(entry ? { entry_id: entry } : {}) }) - 1;
      const label = `Book ${group}: ${dates.day(start)}, ${dates.clock(start)}`;
      return `<button type="button" class="book" data-book-slot="${index}" aria-label="${escapeHtml(label)}" ${this._busy ? "disabled" : ""}>Book</button>`;
    };
    const week = groups.map((group) => renderGroup(group, dates, renderBook)).join("");
    const empty = !isPinned(config) ? "Configure a venue, entity, or entry_id for this card."
      : available ? "No availability slots reported." : "Laundry availability unavailable.";
    this.shadowRoot.innerHTML = `<style>${STYLE}</style><ha-card>
      <h2>${escapeHtml(config.title || "This week’s availability")}</h2>
      ${this._message ? `<p role="status" class="${this._error ? "error" : "free"}">${escapeHtml(this._message)}</p>` : ""}
      ${week || `<p>${empty}</p>`}
      ${week ? '<p>“Taken” means not bookable in the portal, not necessarily occupied.</p>' : ""}
      <footer>Laundry Hub ${CARD_VERSION}</footer></ha-card>`;
  }

  async _book(payload) {
    if (!payload || this._busy) return;
    this._busy = true;
    this._message = "Booking…";
    this._error = false;
    this._render();
    try {
      // The service refreshes the coordinator, updating both venue cards.
      const result = await this._hass.callService("laundry_hub", "book", payload, undefined, false, true);
      if (!result?.response?.reservation_id) throw new Error("No booking confirmation received.");
      this._message = "Reservation booked.";
    } catch (error) {
      this._error = true;
      this._message = error?.message || String(error);
    } finally {
      this._busy = false;
      this._render();
    }
  }
}

for (const type of CARD_TYPES) {
  if (!customElements.get(type)) customElements.define(type, class extends LaundryAvailabilityCard {});
}
window.customCards = window.customCards || [];
const pickerType = CARD_TYPES[1];
if (!window.customCards.some((entry) => entry.type === pickerType)) {
  window.customCards.push({ type: pickerType, name: "Laundry Availability",
    description: "Weekly laundry availability with booking where supported." });
}
