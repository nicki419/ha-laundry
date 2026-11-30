/**
 * Laundry Hub card — dependency-free Lovelace card.
 *
 * Shows one laundry room (or several): machine tiles with live state and a
 * countdown, the account balance, the next booking with a cancel action, and a
 * book action per machine. Everything is read from entity attributes published
 * by the Laundry Hub integration, so no extra backend is involved.
 *
 * Config:
 *   type: custom:laundry-hub-card
 *   title: Laundry room          (optional)
 *   venue: nordre_alle_12        (optional — default: every venue found)
 *   compact: false               (optional)
 */

const MACHINE_STATES = [
  "available",
  "reserved",
  "running",
  "finished",
  "out_of_order",
  "offline",
  "unknown",
];

const STATE_LABEL = {
  available: "Available",
  reserved: "Reserved",
  running: "Running",
  finished: "Finished",
  out_of_order: "Out of order",
  offline: "Offline",
  unknown: "Unknown",
};

const STATE_ICON = {
  available: "mdi:washing-machine",
  reserved: "mdi:calendar-clock",
  running: "mdi:washing-machine",
  finished: "mdi:tumble-dryer-check",
  out_of_order: "mdi:alert-circle-outline",
  offline: "mdi:power-plug-off",
  unknown: "mdi:help-circle-outline",
};

const CARD_CSS = `
  :host { display: block; }
  ha-card { padding: 16px; }
  .header { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; margin-bottom: 12px; }
  .title { font-size: 1.15rem; font-weight: 500; color: var(--primary-text-color); }
  .account { font-size: 0.8rem; color: var(--secondary-text-color); }
  .chips { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 12px; }
  .chip {
    display: inline-flex; align-items: center; gap: 4px;
    padding: 3px 10px; border-radius: 999px; font-size: 0.78rem;
    background: var(--secondary-background-color, rgba(127,127,127,0.12));
    color: var(--primary-text-color);
  }
  .chip ha-icon { --mdc-icon-size: 15px; }
  .grid { display: grid; gap: 10px; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); }
  .machine {
    border: 1px solid var(--divider-color, rgba(127,127,127,0.25));
    border-left: 4px solid var(--machine-color, var(--primary-color));
    border-radius: 10px; padding: 10px; display: flex; flex-direction: column; gap: 4px;
    background: var(--card-background-color); position: relative;
  }
  .machine-name { font-weight: 500; font-size: 0.95rem; color: var(--primary-text-color); }
  .machine-kind { font-size: 0.72rem; color: var(--secondary-text-color); text-transform: capitalize; }
  .machine-state { display: flex; align-items: center; gap: 4px; font-size: 0.8rem; color: var(--primary-text-color); }
  .machine-state ha-icon { --mdc-icon-size: 16px; color: var(--machine-color); }
  .countdown { font-variant-numeric: tabular-nums; font-size: 1.05rem; font-weight: 600; color: var(--primary-text-color); }
  .meta { font-size: 0.72rem; color: var(--secondary-text-color); }
  .actions { display: flex; gap: 6px; margin-top: 4px; }
  button.action {
    flex: 1; font: inherit; font-size: 0.78rem; cursor: pointer;
    padding: 5px 8px; border-radius: 8px; border: 1px solid var(--divider-color, rgba(127,127,127,0.3));
    background: var(--secondary-background-color, rgba(127,127,127,0.1));
    color: var(--primary-text-color);
  }
  button.action:hover { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: var(--primary-color); }
  button.action:disabled { opacity: 0.45; cursor: not-allowed; }
  .booking {
    margin-top: 12px; padding: 10px; border-radius: 10px;
    background: var(--secondary-background-color, rgba(127,127,127,0.1));
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
  }
  .booking-text { font-size: 0.85rem; color: var(--primary-text-color); }
  .booking-sub { font-size: 0.75rem; color: var(--secondary-text-color); }
  .empty { color: var(--secondary-text-color); font-size: 0.85rem; }
  .error { color: var(--error-color, #db4437); font-size: 0.8rem; margin-top: 8px; }
`;

class LaundryHubCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = undefined;
    this._config = {};
    this._signature = "";
    this._timer = undefined;
  }

  static getStubConfig(hass) {
    return { type: "custom:laundry-hub-card" };
  }

  static getConfigElement() {
    return document.createElement("laundry-hub-card-editor");
  }

  setConfig(config) {
    this._config = config || {};
    this._signature = "";
    this._render();
  }

  connectedCallback() {
    this._timer = window.setInterval(() => this._tick(), 1000);
  }

  disconnectedCallback() {
    if (this._timer) window.clearInterval(this._timer);
    this._timer = undefined;
  }

  set hass(hass) {
    this._hass = hass;
    const signature = this._buildSignature();
    if (signature !== this._signature) {
      this._signature = signature;
      this._render();
    } else {
      this._tick();
    }
  }

  getCardSize() {
    return 4;
  }

  // -- data discovery ---------------------------------------------------
  _venues() {
    const hass = this._hass;
    if (!hass) return [];
    const venues = new Map();
    for (const [entityId, state] of Object.entries(hass.states)) {
      const attrs = state.attributes || {};
      if (!attrs.venue_id || !attrs.provider) continue;
      if (!entityId.startsWith("sensor.")) continue;
      if (!venues.has(attrs.venue_id)) {
        venues.set(attrs.venue_id, {
          id: attrs.venue_id,
          name: attrs.venue || attrs.venue_id,
          entryId: attrs.entry_id,
          account: attrs.account || attrs.provider_name,
          machines: new Map(),
          balance: undefined,
          bookings: [],
        });
      }
      const venue = venues.get(attrs.venue_id);
      if (attrs.balance_display) venue.balance = attrs.balance_display;
      if (Array.isArray(attrs.bookings)) venue.bookings = attrs.bookings;
      if (attrs.machine_id && MACHINE_STATES.includes(state.state)) {
        venue.machines.set(attrs.machine_id, {
          id: attrs.machine_id,
          name: attrs.name && !attrs.name.includes("Status") ? attrs.name : (attrs.machine_id || "").replace(/_/g, " "),
          state: state.state,
          kind: attrs.kind || "unknown",
          availableAt: attrs.available_at || null,
          program: state.state === "running" ? attrs.program : undefined,
          rawStatus: attrs.raw_status,
          bookable: attrs.bookable !== false,
        });
      }
    }
    return [...venues.values()].filter(
      (venue) => !this._config.venue || venue.id === this._config.venue
    );
  }

  _buildSignature() {
    if (!this._hass) return "";
    return this._venues()
      .map((venue) => {
        const machines = [...venue.machines.values()]
          .map((m) => `${m.id}:${m.state}:${m.availableAt || ""}`)
          .join(",");
        return `${venue.id}|${venue.balance || ""}|${venue.bookings.length}|${machines}`;
      })
      .join(";");
  }

  // -- rendering --------------------------------------------------------
  _render() {
    if (!this.shadowRoot) return;
    if (!this._hass) {
      this.shadowRoot.innerHTML = `<style>${CARD_CSS}</style><ha-card><div class="empty">Loading…</div></ha-card>`;
      return;
    }
    const venues = this._venues();
    if (!venues.length) {
      this.shadowRoot.innerHTML = `<style>${CARD_CSS}</style><ha-card>
        <div class="empty">No Laundry Hub entities found. Set up the integration first.</div>
      </ha-card>`;
      return;
    }
    const title = this._config.title || venues.map((v) => v.name).join(" · ");
    const body = venues.map((venue) => this._renderVenue(venue)).join("");
    this.shadowRoot.innerHTML = `<style>${CARD_CSS}</style>
      <ha-card>
        <div class="header">
          <span class="title">${this._escape(title)}</span>
          <span class="account">${this._escape(venues[0].account || "")}</span>
        </div>
        ${body}
      </ha-card>`;
    this._bindActions();
  }

  _renderVenue(venue) {
    const machines = [...venue.machines.values()].sort((a, b) =>
      a.name.localeCompare(b.name)
    );
    const free = machines.filter((m) => m.state === "available").length;
    const chips = [];
    if (venue.balance) {
      chips.push(`<span class="chip"><ha-icon icon="mdi:wallet"></ha-icon>${this._escape(venue.balance)}</span>`);
    }
    chips.push(
      `<span class="chip"><ha-icon icon="mdi:washing-machine"></ha-icon>${free} free / ${machines.length}</span>`
    );
    const next = this._nextBooking(venue);
    const booking = next
      ? `<div class="booking">
           <div>
             <div class="booking-text">${this._escape(next.machine || "Booking")} — ${this._formatRange(next.start, next.end)}</div>
             <div class="booking-sub">${next.can_cancel ? "Tap cancel to release the slot" : "This booking cannot be cancelled"}</div>
           </div>
           <button class="action" data-cancel="${this._escape(next.id)}" ${next.can_cancel ? "" : "disabled"}>Cancel</button>
         </div>`
      : "";
    return `
      <div class="chips">${chips.join("")}</div>
      <div class="grid">${machines.map((m) => this._renderMachine(venue, m)).join("")}</div>
      ${booking}
    `;
  }

  _renderMachine(venue, machine) {
    const colour = this._stateColour(machine.state);
    const countdown = this._countdown(machine.availableAt);
    return `
      <div class="machine" style="--machine-color:${colour}">
        <div class="machine-name">${this._escape(machine.name)}</div>
        <div class="machine-kind">${this._escape(machine.kind.replace(/_/g, " "))}</div>
        <div class="machine-state">
          <ha-icon icon="${STATE_ICON[machine.state] || STATE_ICON.unknown}"></ha-icon>
          <span>${STATE_LABEL[machine.state] || machine.state}</span>
        </div>
        ${countdown ? `<div class="countdown" data-until="${machine.availableAt}">${countdown}</div>` : ""}
        ${machine.program ? `<div class="meta">${this._escape(String(machine.program))}</div>` : ""}
        <div class="actions">
          <button class="action" data-book="${this._escape(machine.id)}" data-venue="${this._escape(venue.id)}"
            data-entry="${this._escape(venue.entryId || "")}"
            ${machine.bookable && machine.state === "available" ? "" : "disabled"}>Book</button>
        </div>
      </div>`;
  }

  _stateColour(state) {
    switch (state) {
      case "available":
        return "var(--success-color, #43a047)";
      case "running":
        return "var(--warning-color, #ff9800)";
      case "finished":
        return "var(--info-color, #039be5)";
      case "reserved":
        return "var(--accent-color, #7e57c2)";
      case "out_of_order":
      case "offline":
        return "var(--error-color, #db4437)";
      default:
        return "var(--disabled-text-color, #9e9e9e)";
    }
  }

  // -- actions ----------------------------------------------------------
  _bindActions() {
    this.shadowRoot.querySelectorAll("button[data-book]").forEach((button) => {
      button.addEventListener("click", () => this._book(button));
    });
    this.shadowRoot.querySelectorAll("button[data-cancel]").forEach((button) => {
      button.addEventListener("click", () => this._cancel(button));
    });
  }

  async _book(button) {
    const machineId = button.getAttribute("data-book");
    const venueId = button.getAttribute("data-venue");
    const entryId = button.getAttribute("data-entry");
    button.disabled = true;
    try {
      await this._hass.callService("laundry_hub", "book", {
        entry_id: entryId || undefined,
        machine_id: machineId,
        venue_id: venueId || undefined,
      });
    } catch (err) {
      this._showError(`Booking failed: ${err.message || err}`);
    } finally {
      button.disabled = false;
    }
  }

  async _cancel(button) {
    const reservationId = button.getAttribute("data-cancel");
    button.disabled = true;
    try {
      await this._hass.callService("laundry_hub", "cancel", {
        reservation_id: reservationId,
      });
    } catch (err) {
      this._showError(`Cancelling failed: ${err.message || err}`);
    } finally {
      button.disabled = false;
    }
  }

  _showError(message) {
    const card = this.shadowRoot.querySelector("ha-card");
    if (!card) return;
    let node = card.querySelector(".error");
    if (!node) {
      node = document.createElement("div");
      node.className = "error";
      card.appendChild(node);
    }
    node.textContent = message;
    window.setTimeout(() => node && node.remove(), 8000);
  }

  // -- time helpers -----------------------------------------------------
  _tick() {
    if (!this.shadowRoot) return;
    this.shadowRoot.querySelectorAll(".countdown[data-until]").forEach((node) => {
      node.textContent = this._countdown(node.getAttribute("data-until")) || "";
    });
  }

  _countdown(iso) {
    if (!iso) return "";
    const target = new Date(iso).getTime();
    if (Number.isNaN(target)) return "";
    const diff = target - Date.now();
    if (diff <= 0) return "done";
    const minutes = Math.floor(diff / 60000);
    const seconds = Math.floor((diff % 60000) / 1000);
    if (minutes >= 60) {
      return `${Math.floor(minutes / 60)}h ${String(minutes % 60).padStart(2, "0")}m`;
    }
    return `${minutes}:${String(seconds).padStart(2, "0")}`;
  }

  _nextBooking(venue) {
    const now = Date.now();
    return (venue.bookings || [])
      .filter((booking) => new Date(booking.end).getTime() >= now)
      .sort((a, b) => new Date(a.start) - new Date(b.start))[0];
  }

  _formatRange(start, end) {
    const startDate = new Date(start);
    const endDate = new Date(end);
    const time = (date) =>
      date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    const sameDay = startDate.toDateString() === endDate.toDateString();
    const day = startDate.toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
    return sameDay
      ? `${day} ${time(startDate)}–${time(endDate)}`
      : `${day} ${time(startDate)} → ${endDate.toLocaleDateString([], { day: "numeric", month: "short" })} ${time(endDate)}`;
  }

  _escape(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, (char) => {
      switch (char) {
        case "&":
          return "&amp;";
        case "<":
          return "&lt;";
        case ">":
          return "&gt;";
        case '"':
          return "&quot;";
        default:
          return "&#39;";
      }
    });
  }
}

class LaundryHubCardEditor extends HTMLElement {
  setConfig(config) {
    this._config = config || {};
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  _venues() {
    if (!this._hass) return [];
    const seen = new Map();
    for (const state of Object.values(this._hass.states)) {
      const attrs = state.attributes || {};
      if (attrs.venue_id && attrs.provider && !seen.has(attrs.venue_id)) {
        seen.set(attrs.venue_id, attrs.venue || attrs.venue_id);
      }
    }
    return [...seen.entries()];
  }

  _render() {
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    const venues = this._venues();
    this.shadowRoot.innerHTML = `
      <style>
        .row { display: flex; flex-direction: column; gap: 4px; margin-bottom: 12px; }
        label { font-size: 0.85rem; color: var(--secondary-text-color); }
        input, select { padding: 8px; border-radius: 6px; border: 1px solid var(--divider-color, #ccc);
          background: var(--card-background-color); color: var(--primary-text-color); font: inherit; }
      </style>
      <div class="row">
        <label for="title">Title</label>
        <input id="title" type="text" value="${this._config.title || ""}">
      </div>
      <div class="row">
        <label for="venue">Laundry room</label>
        <select id="venue">
          <option value="">All rooms</option>
          ${venues
            .map(
              ([id, name]) =>
                `<option value="${id}" ${this._config.venue === id ? "selected" : ""}>${name}</option>`
            )
            .join("")}
        </select>
      </div>`;
    this.shadowRoot.querySelector("#title").addEventListener("change", (event) => {
      this._emit({ ...this._config, title: event.target.value });
    });
    this.shadowRoot.querySelector("#venue").addEventListener("change", (event) => {
      const venue = event.target.value;
      const next = { ...this._config };
      if (venue) next.venue = venue;
      else delete next.venue;
      this._emit(next);
    });
  }

  _emit(config) {
    this._config = config;
    this.dispatchEvent(
      new CustomEvent("config-changed", { detail: { config }, bubbles: true, composed: true })
    );
  }
}

if (!customElements.get("laundry-hub-card")) {
  customElements.define("laundry-hub-card", LaundryHubCard);
}
if (!customElements.get("laundry-hub-card-editor")) {
  customElements.define("laundry-hub-card-editor", LaundryHubCardEditor);
}

window.customCards = window.customCards || [];
if (!window.customCards.some((card) => card.type === "laundry-hub-card")) {
  window.customCards.push({
    type: "laundry-hub-card",
    name: "Laundry Hub",
    description: "Machine board, balance and bookings for a communal laundry room.",
    preview: false,
    documentationURL: "https://github.com/nicki419/ha-laundry",
  });
}

console.info("%c LAUNDRY-HUB-CARD %c 0.1.0 ", "background:#3b82f6;color:#fff;border-radius:3px 0 0 3px", "background:#1f2937;color:#fff;border-radius:0 3px 3px 0");
