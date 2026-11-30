/**
 * Laundry Hub — reservations card.
 *
 * A card for managing reservations at a communal laundry:
 *
 *  - the top block lists the account's upcoming reservations, each with a
 *    Cancel button;
 *  - info chips summarise balance, free machines and how many reservations are
 *    left;
 *  - below that, every reservation *quota* the provider reports ("Vaskemaskine
 *    2 - 6 — 2 left") gets its own section, and picking a machine inside it
 *    shows the bookable slots for that machine.
 *
 * Nothing here assumes one quota per account. Providers report quotas as
 * `ReservationScope` values (category / venue / account) through one sensor per
 * quota, and the card renders whatever quotas exist. A provider with a single
 * room-wide limit simply shows one section.
 *
 * Everything comes from entities the integration publishes, so the card works
 * with any provider plugin:
 *
 *  sensor.<venue>_<machine>_status              machine state, slots, history
 *  sensor.<venue>_<category>_reservations_left  one quota (scope, machine_ids)
 *  sensor.<venue>_balance                       account balance
 *  sensor.<venue>_next_booking / _available_machines / _machines
 *
 * Config:
 *   type: custom:laundry-reservations-card
 *   title: Reservations            (optional)
 *   venue: ryttervaenget_28        (optional — defaults to the first venue)
 *   entry_id: <config entry id>    (optional — for multi-account setups)
 *   max_reservations: 5            (optional — how many upcoming to list)
 */

const CARD_VERSION = "0.1.0";

const BOOKING_STATES = new Set(["available", "finished", "reserved", "unknown"]);

const STATE_LABEL = {
  available: "Free",
  running: "Running",
  finished: "Finished",
  reserved: "Reserved",
  out_of_order: "Out of order",
  offline: "Offline",
  unknown: "Unknown",
};

const CARD_CSS = `
  :host { display: block; }
  ha-card { padding: 12px 14px 14px; }
  .header { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
  .title { font-size: 1rem; font-weight: 500; color: var(--primary-text-color); }
  .account { font-size: 0.8rem; color: var(--secondary-text-color); }
  .chips { display: flex; flex-wrap: wrap; gap: 6px; margin: 10px 0 4px; }
  .chip { display: inline-flex; align-items: center; gap: 4px; font-size: 0.78rem;
    color: var(--secondary-text-color); background: var(--secondary-background-color);
    border-radius: 12px; padding: 3px 9px; }
  .section-title { font-size: 0.78rem; font-weight: 500; letter-spacing: 0.02em;
    text-transform: uppercase; color: var(--secondary-text-color); margin: 14px 0 6px; }
  .empty { font-size: 0.85rem; color: var(--secondary-text-color); }
  .reservation { display: flex; align-items: center; justify-content: space-between; gap: 10px;
    padding: 8px 10px; margin-bottom: 6px; border-radius: 10px;
    background: var(--secondary-background-color); }
  .reservation.active { box-shadow: inset 3px 0 0 var(--warning-color, #ff9800); }
  .reservation-main { display: flex; flex-direction: column; gap: 2px; }
  .reservation-machine { font-size: 0.9rem; font-weight: 500; color: var(--primary-text-color); }
  .reservation-when { font-size: 0.78rem; color: var(--secondary-text-color); }
  button { cursor: pointer; font: inherit; }
  .action { border: 1px solid var(--divider-color, #ccc); background: transparent;
    color: var(--primary-text-color); border-radius: 8px; padding: 5px 10px; font-size: 0.78rem; }
  .action.danger { color: var(--error-color, #db4437); border-color: var(--error-color, #db4437); }
  .action:disabled { opacity: 0.45; cursor: not-allowed; }
  .quota { border-top: 1px solid var(--divider-color); padding-top: 8px; margin-top: 8px; }
  .quota-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .quota-label { font-size: 0.86rem; color: var(--primary-text-color); }
  .quota-left { font-size: 0.78rem; color: var(--secondary-text-color); white-space: nowrap; }
  .quota-left.none { color: var(--error-color, #db4437); }
  .machines { display: flex; flex-wrap: wrap; gap: 6px; margin: 8px 0 2px; }
  .machine { border: 1px solid var(--divider-color, #ccc); background: transparent;
    border-radius: 8px; padding: 5px 9px; font-size: 0.78rem; color: var(--primary-text-color); }
  .machine.selected { border-color: var(--primary-color, #3b82f6);
    background: color-mix(in srgb, var(--primary-color, #3b82f6) 12%, transparent); }
  .machine .dot { display: inline-block; width: 7px; height: 7px; border-radius: 50%;
    margin-right: 5px; vertical-align: middle; background: var(--disabled-text-color, #9e9e9e); }
  .machine[data-state="available"] .dot { background: var(--success-color, #43a047); }
  .machine[data-state="running"] .dot { background: var(--warning-color, #ff9800); }
  .slots { display: grid; grid-template-columns: repeat(auto-fill, minmax(96px, 1fr));
    gap: 6px; margin-top: 8px; }
  .slot { border: 1px solid var(--divider-color, #ccc); border-radius: 8px; padding: 6px 4px;
    font-size: 0.76rem; text-align: center; background: transparent;
    color: var(--primary-text-color); }
  .slot.free { border-color: color-mix(in srgb, var(--success-color, #43a047) 45%, transparent); }
  .slot.taken { opacity: 0.45; cursor: not-allowed; text-decoration: line-through; }
  .slot.mine { border-color: var(--primary-color, #3b82f6); cursor: not-allowed; }
  .slot .slot-state { display: block; font-size: 0.68rem; color: var(--secondary-text-color); }
  .reservation-note { font-size: 0.72rem; color: var(--secondary-text-color); margin: -2px 0 8px 2px; }
  .message { margin-top: 8px; font-size: 0.8rem; color: var(--error-color, #db4437); }
  .note { margin-top: 6px; font-size: 0.8rem; color: var(--secondary-text-color); }
  .foot { margin-top: 10px; font-size: 0.68rem; color: var(--secondary-text-color); opacity: 0.7; }
`;

const num = (value) => {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : undefined;
};

const formatWhen = (start, end) => {
  const from = new Date(start);
  if (Number.isNaN(from.getTime())) return String(start || "");
  const to = end ? new Date(end) : undefined;
  const today = new Date();
  const sameDay = from.toDateString() === today.toDateString();
  const day = sameDay
    ? "Today"
    : from.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
  const time = from.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  if (!to || Number.isNaN(to.getTime())) return `${day} ${time}`;
  const toTime = to.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  return `${day} ${time}–${toTime}`;
};

class LaundryReservationsCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = undefined;
    this._config = {};
    this._signature = null;
    this._selected = {};
    this._busy = false;
    this._message = undefined;
  }

  static getStubConfig() {
    return { type: "custom:laundry-reservations-card" };
  }

  setConfig(config) {
    this._config = config || {};
    this._signature = null;
    this._selected = {};
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    const signature = this._buildSignature();
    if (signature !== this._signature) {
      this._signature = signature;
      this._render();
    }
  }

  getCardSize() {
    return 6;
  }

  // -- data ----------------------------------------------------------------
  /** Every machine sensor of the card's venue, keyed by machine id. */
  _venue() {
    const states = (this._hass && this._hass.states) || {};
    const entries = Object.entries(states).filter(([, state]) => {
      const attrs = state.attributes || {};
      return attrs.provider && attrs.venue_id;
    });
    if (!entries.length) return undefined;

    const wanted = this._config.venue;
    const entryFilter = this._config.entry_id;
    const venues = new Map();
    for (const [entityId, state] of entries) {
      const attrs = state.attributes || {};
      if (entryFilter && attrs.entry_id !== entryFilter) continue;
      const id = attrs.venue_id;
      if (!venues.has(id)) {
        venues.set(id, {
          id,
          name: attrs.venue || id,
          account: attrs.account,
          entryId: attrs.entry_id,
          machines: new Map(),
          quotas: new Map(),
          balance: undefined,
          free: undefined,
          total: undefined,
        });
      }
      const venue = venues.get(id);
      if (attrs.machine_id && entityId.endsWith("_status")) {
        // A machine sensor: the status entity carries the state and the extras.
        venue.machines.set(attrs.machine_id, {
          id: attrs.machine_id,
          name: attrs.machine_name || attrs.machine_id,
          kind: attrs.kind || "unknown",
          state: state.state,
          bookingAvailable: attrs.booking_available === true,
          slots: Array.isArray(attrs.slots) ? attrs.slots : [],
          quotaIds: [],
        });
      } else if (Array.isArray(attrs.machine_ids) && attrs.category) {
        venue.quotas.set(entityId, {
          entityId,
          label: attrs.category,
          scope: attrs.scope || "category",
          remaining: num(state.state),
          limit: num(attrs.limit),
          exhausted: attrs.exhausted === true,
          enabled: attrs.enabled !== false,
          machineIds: Array.isArray(attrs.machine_ids) ? attrs.machine_ids : [],
        });
      } else if (entityId.endsWith("_balance")) {
        venue.balance = attrs.balance_display || state.state;
      } else if (entityId.endsWith("_available_machines")) {
        venue.free = num(state.state);
      } else if (entityId.endsWith("_machines")) {
        venue.total = num(state.state);
      }
    }

    // A quota owns the machines it covers, so each machine knows its section.
    for (const venue of venues.values()) {
      const quotas = [...venue.quotas.values()];
      for (const machine of venue.machines.values()) {
        machine.quotaIds = quotas
          .filter((quota) => quota.machineIds.includes(machine.id))
          .map((quota) => quota.entityId);
      }
    }

    if (wanted) return venues.get(wanted);
    return venues.values().next().value;
  }

  _buildSignature() {
    const venue = this._venue();
    if (!venue) return "none";
    const parts = [
      venue.id,
      JSON.stringify(this._selected || {}),
      this._busy ? "busy" : "",
      String(this._message || ""),
    ];
    for (const machine of venue.machines.values()) {
      parts.push(`${machine.id}:${machine.state}:${machine.slots.map((s) => `${s.start}${s.taken ? 1 : 0}`).join(",")}`);
    }
    for (const quota of venue.quotas.values()) parts.push(`${quota.entityId}:${quota.remaining}`);
    return parts.join("|");
  }

  /** Upcoming reservations for this venue, soonest first. */
  _reservations(venue) {
    const states = (this._hass && this._hass.states) || {};
    const now = Date.now();
    const found = [];
    for (const [entityId, state] of Object.entries(states)) {
      const attrs = state.attributes || {};
      if (attrs.provider === undefined || attrs.venue_id !== venue.id) continue;
      if (!entityId.endsWith("_next_booking") && !attrs.bookings) continue;
      for (const booking of attrs.bookings || []) {
        const start = new Date(booking.start).getTime();
        const end = new Date(booking.end).getTime();
        if (Number.isFinite(end) && end >= now) {
          found.push({ ...booking, venueId: venue.id, entryId: venue.entryId });
        }
      }
    }
    const seen = new Set();
    return found
      .filter((booking) => (seen.has(booking.id) ? false : seen.add(booking.id)))
      .sort((a, b) => new Date(a.start) - new Date(b.start));
  }

  // -- render --------------------------------------------------------------
  _render() {
    if (!this.shadowRoot) return;
    if (!this._hass) {
      this.shadowRoot.innerHTML = `<style>${CARD_CSS}</style><ha-card><div class="empty">Loading…</div></ha-card>`;
      return;
    }
    const venue = this._venue();
    if (!venue) {
      const message = this._config.venue
        ? `Laundry room “${this._config.venue}” was not found.`
        : "No Laundry Hub entities found. Set up the integration first.";
      this.shadowRoot.innerHTML = `<style>${CARD_CSS}</style><ha-card><div class="empty">${message}</div></ha-card>`;
      return;
    }

    const title = this._config.title || "Reservations";
    const reservations = this._reservations(venue).slice(0, num(this._config.max_reservations) || 5);
    const quotaLeft = [...venue.quotas.values()].filter((q) => q.remaining !== undefined);

    this.shadowRoot.innerHTML = `<style>${CARD_CSS}</style>
      <ha-card>
        <div class="header">
          <span class="title">${this._escape(title)}</span>
          <span class="account">${this._escape(venue.account || venue.name)}</span>
        </div>
        <div class="chips">
          ${venue.balance ? this._chip("mdi:wallet", venue.balance) : ""}
          ${venue.free !== undefined && venue.total !== undefined
            ? this._chip("mdi:washing-machine", `${venue.free} free / ${venue.total}`)
            : ""}
          ${quotaLeft.map((quota) =>
            this._chip("mdi:calendar-check", `${this._escape(quota.label)}: ${quota.remaining} bookings left`)
          ).join("")}
        </div>
        ${this._renderReservations(reservations)}
        ${this._renderQuotas(venue)}
        ${this._message ? `<div class="message">${this._escape(this._message)}</div>` : ""}
        <div class="foot">Laundry Hub ${CARD_VERSION}</div>
      </ha-card>`;
    this._bindActions(venue);
  }

  _chip(icon, text) {
    return `<span class="chip"><ha-icon icon="${icon}"></ha-icon>${this._escape(text)}</span>`;
  }

  _renderReservations(reservations) {
    if (!reservations.length) {
      return `<div class="section-title">Upcoming</div>
        <div class="empty">No upcoming reservations.</div>`;
    }
    const now = Date.now();
    return `<div class="section-title">Upcoming</div>
      ${reservations
        .map((booking) => {
          const active = new Date(booking.start).getTime() <= now;
          return `<div class="reservation${active ? " active" : ""}">
            <div class="reservation-main">
              <span class="reservation-machine">${this._escape(booking.machine || "Reservation")}</span>
              <span class="reservation-when">${this._escape(formatWhen(booking.start, booking.end))}${active ? " · now" : ""}</span>
            </div>
            <button class="action danger" data-cancel="${this._escape(booking.id)}"
              data-venue="${this._escape(booking.venueId)}"
              data-entry="${this._escape(booking.entryId || "")}"
              title="${booking.can_cancel === false ? "This reservation cannot be cancelled" : "Cancel this reservation"}"
              ${booking.can_cancel === false || this._busy ? "disabled" : ""}>Cancel</button>
          </div>${booking.can_cancel === false ? '<div class="reservation-note">The laundry does not allow this one to be cancelled.</div>' : ""}`;
        })
        .join("")}`;
  }

  _renderQuotas(venue) {
    const quotas = [...venue.quotas.values()].filter((quota) => quota.enabled !== false);
    if (!quotas.length) return "";
    return quotas.map((quota) => this._renderQuota(venue, quota)).join("");
  }

  _renderQuota(venue, quota) {
    const machines = quota.machineIds
      .map((id) => venue.machines.get(id))
      .filter(Boolean);
    if (!machines.length) {
      // A quota can name machines the venue does not publish (e.g. a category
      // whose machines are hidden); say so rather than showing an empty block.
      return `<div class="quota">
        <div class="quota-head">
          <span class="quota-label">${this._escape(quota.label)}</span>
          <span class="quota-left${quota.exhausted ? " none" : ""}">${this._quotaText(quota)}</span>
        </div>
        <div class="note">No machines are assigned to this category here.</div>
      </div>`;
    }
    const selected =
      machines.find((machine) => machine.id === (this._selected && this._selected[quota.entityId])) ||
      machines[0];
    return `<div class="quota">
      <div class="quota-head">
        <span class="quota-label">${this._escape(quota.label)}</span>
        <span class="quota-left${quota.exhausted ? " none" : ""}">${this._quotaText(quota)}</span>
      </div>
      <div class="machines">
        ${machines
          .map(
            (machine) => `<button class="machine${machine.id === selected.id ? " selected" : ""}"
              data-machine="${this._escape(machine.id)}" data-quota="${this._escape(quota.entityId)}"
              data-state="${this._escape(machine.state)}">
              <span class="dot"></span>${this._escape(machine.name)}
            </button>`
          )
          .join("")}
      </div>
      ${this._renderSlots(venue, quota, selected)}
    </div>`;
  }

  _quotaText(quota) {
    if (quota.remaining === undefined) return "";
    if (quota.remaining <= 0) return "none left";
    return `${quota.remaining} left · can book ${quota.remaining} more`;
  }

  _renderSlots(venue, quota, machine) {
    if (!machine.bookingAvailable) {
      return `<div class="note">Reservations are not available from this provider yet.</div>`;
    }
    if (machine.state === "running") {
      return `<div class="note">${this._escape(machine.name)} is running now.</div>`;
    }
    const now = Date.now();
    const slots = machine.slots.filter((slot) => new Date(slot.start).getTime() >= now).slice(0, 12);
    if (!slots.length) {
      return `<div class="note">No bookable slots for ${this._escape(machine.name)} in the next days.</div>`;
    }
    const blocked = quota.exhausted;
    return `<div class="slots">
      ${slots
        .map((slot) => {
          const disabled = slot.taken || blocked || this._busy;
          const label = this._escape(formatWhen(slot.start, undefined));
          const slotClass = slot.mine ? " mine" : slot.taken ? " taken" : " free";
          return `<button class="slot${slotClass}" data-book="${this._escape(machine.id)}"
            data-start="${this._escape(slot.start)}" data-venue="${this._escape(venue.id)}"
            data-entry="${this._escape(venue.entryId || "")}" ${disabled ? "disabled" : ""}>
            ${label}<span class="slot-state">${slot.mine ? "Yours" : slot.taken ? "Booked" : "Free"}</span>
          </button>`;
        })
        .join("")}
    </div>
    ${blocked ? `<div class="note">No reservations left in this category — cancel one above to free a slot.</div>` : ""}`;
  }

  // -- actions -------------------------------------------------------------
  _bindActions(venue) {
    this.shadowRoot.querySelectorAll("button[data-book]").forEach((button) => {
      button.addEventListener("click", () => this._book(button));
    });
    this.shadowRoot.querySelectorAll("button[data-cancel]").forEach((button) => {
      button.addEventListener("click", () => this._cancel(button));
    });
    this.shadowRoot.querySelectorAll("button[data-machine]").forEach((button) => {
      button.addEventListener("click", () => {
        const quotaId = button.getAttribute("data-quota");
        this._selected = { ...(this._selected || {}), [quotaId]: button.getAttribute("data-machine") };
        this._signature = null;
        this._render();
      });
    });
  }

  async _book(button) {
    const machineId = button.getAttribute("data-book");
    const start = button.getAttribute("data-start");
    const venueId = button.getAttribute("data-venue");
    const entryId = button.getAttribute("data-entry");
    this._busy = true;
    this._message = undefined;
    this._render();
    try {
      await this._hass.callService("laundry_hub", "book", {
        machine_id: machineId,
        start,
        venue_id: venueId,
        ...(entryId ? { entry_id: entryId } : {}),
      });
      this._message = `Reserved ${machineId.replace(/_/g, " ")} at ${formatWhen(start)}.`;
    } catch (err) {
      this._message = `Booking failed: ${(err && err.message) || err}`;
    } finally {
      this._busy = false;
      this._signature = null;
      this._render();
    }
  }

  async _cancel(button) {
    const reservationId = button.getAttribute("data-cancel");
    const venueId = button.getAttribute("data-venue");
    const entryId = button.getAttribute("data-entry");
    this._busy = true;
    this._message = undefined;
    this._render();
    try {
      await this._hass.callService("laundry_hub", "cancel", {
        reservation_id: reservationId,
        venue_id: venueId,
        ...(entryId ? { entry_id: entryId } : {}),
      });
      this._message = "Reservation cancelled.";
    } catch (err) {
      this._message = `Cancelling failed: ${(err && err.message) || err}`;
    } finally {
      this._busy = false;
      this._signature = null;
      this._render();
    }
  }

  _escape(value) {
    return String(value === undefined || value === null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }
}

// A stale copy of this file can never be redefined, so the versioned name is
// registered unconditionally and that is what dashboards should use.
const ELEMENT = "laundry-reservations-card-v1";
if (!customElements.get(ELEMENT)) {
  customElements.define(ELEMENT, LaundryReservationsCard);
}
if (!customElements.get("laundry-reservations-card")) {
  customElements.define("laundry-reservations-card", LaundryReservationsCard);
}

window.customCards = window.customCards || [];
for (const type of [ELEMENT, "laundry-reservations-card"]) {
  if (window.customCards.some((card) => card.type === type)) continue;
  window.customCards.push({
    type,
    name: type === ELEMENT ? "Laundry Reservations" : "Laundry Reservations (legacy name)",
    description: "Upcoming reservations, quotas and bookable slots for a communal laundry.",
    preview: false,
    documentationURL: "https://github.com/nicki419/ha-laundry",
  });
}

console.info(`%c LAUNDRY-RESERVATIONS-CARD %c ${CARD_VERSION} `,
  "background:#3b82f6;color:#fff;border-radius:3px 0 0 3px",
  "background:#1f2937;color:#fff;border-radius:0 3px 3px 0");
