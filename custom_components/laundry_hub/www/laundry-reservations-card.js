/**
 * Laundry Hub — reservations card.
 *
 * A card for managing reservations at a communal laundry:
 *
 *  - the top block lists the account's upcoming reservations, each with a
 *    Cancel button;
 *  - an info chip shows the number of free machines when counts are available;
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
 *  sensor.<venue>_<machine>_status              machine state and booking capability
 *  sensor.<venue>_<category>_reservations_left  one quota (scope, machine_ids)
 *  sensor.<venue>_next_booking / _available_machines / _machines
 *
 * Config:
 *   type: custom:laundry-reservations-card
 *   title: Reservations            (optional)
 *   venue: ryttervaenget_28        (optional — defaults to the first venue)
 *   entry_id: <config entry id>    (optional — for multi-account setups)
 *   read_only: true               (optional — only show upcoming bookings)
 *   max_reservations: 5            (optional — how many upcoming to list)
 */

import { calendarDayKey, dateTimeSettings, laundryDateTime } from "./laundry-date-time.js";

const CARD_VERSION = "0.2.2";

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
  .machines { display: grid; grid-template-columns: repeat(auto-fit, minmax(128px, 1fr)); gap: 6px; margin: 8px 0 2px; }
  .machine { border: 1px solid var(--divider-color, #ccc); background: transparent;
    border-radius: 8px; min-height: 44px; padding: 6px 9px; font-size: 0.78rem; color: var(--primary-text-color); }
  .machine:disabled { opacity: 0.55; cursor: not-allowed; }
  .running-label { display: block; color: var(--secondary-text-color); }
  .machine .dot { display: inline-block; width: 7px; height: 7px; border-radius: 50%;
    margin-right: 5px; vertical-align: middle; background: var(--disabled-text-color, #9e9e9e); }
  .machine[data-state="available"] .dot { background: var(--success-color, #43a047); }
  .machine[data-state="running"] .dot { background: var(--warning-color, #ff9800); }
  .reservation-note { font-size: 0.72rem; color: var(--secondary-text-color); margin: -2px 0 8px 2px; }
  .message { margin-top: 8px; font-size: 0.8rem; color: var(--error-color, #db4437); }
  .message.success { color: var(--success-color, #2e7d32); }
  .note { margin-top: 6px; font-size: 0.8rem; color: var(--secondary-text-color); }
  .foot { margin-top: 10px; font-size: 0.68rem; color: var(--secondary-text-color); opacity: 0.7; }
`;

const OVERLAY_CSS = `
  .laundry-reservations-overlay > .backdrop { position: absolute; inset: 0;
    background: rgba(0, 0, 0, 0.48); border: 0; width: 100%; height: 100%; }
  .laundry-reservations-overlay > .panel { position: absolute; inset: 50% auto auto 50%;
    transform: translate(-50%, -50%); width: min(460px, calc(100% - 24px));
    max-height: calc(100% - 32px); box-sizing: border-box; overflow: auto;
    overscroll-behavior: contain; padding: 16px; border-radius: 16px;
    background: var(--ha-card-background, var(--card-background-color, white));
    color: var(--primary-text-color, #222); box-shadow: 0 12px 40px #0006; }
  .laundry-reservations-overlay .modal-row { display: flex; align-items: center;
    justify-content: space-between; gap: 8px; }
  .laundry-reservations-overlay h2 { margin: 0; font-size: 1.1rem; }
  .laundry-reservations-overlay .panel button, .laundry-reservations-overlay input { font: inherit;
    color: inherit; background: transparent; border: 1px solid var(--divider-color, #aaa);
    border-radius: 8px; min-height: 44px; padding: 4px 8px; box-sizing: border-box; }
  .laundry-reservations-overlay button { cursor: pointer; }
  .laundry-reservations-overlay button:disabled { opacity: 0.52; cursor: not-allowed; }
  .laundry-reservations-overlay .modal-day { margin-top: 12px; }
  .laundry-reservations-overlay .day-field { display: flex; align-items: center; gap: 4px; }
  .laundry-reservations-overlay .day-field input { max-width: 100%; }
  .laundry-reservations-overlay .slots { display: grid; grid-template-columns: repeat(auto-fit, minmax(112px, 1fr));
    gap: 8px; margin: 12px 0; }
  .laundry-reservations-overlay .slot.free { border-color: var(--success-color, #43a047); }
  .laundry-reservations-overlay .slot.taken .time { text-decoration: line-through; }
  .laundry-reservations-overlay .slot.mine { border-color: var(--primary-color, #3b82f6); opacity: 1; }
  .laundry-reservations-overlay .slot-state { display: block; font-size: 0.75rem; }
  .laundry-reservations-overlay .slot.cancelable { border: 1px solid var(--primary-color, #3b82f6);
    border-radius: 8px; padding: 4px 8px; text-align: center; }
  .laundry-reservations-overlay .slot.cancelable button { margin-top: 4px;
    color: var(--error-color, #c62828); }
  .laundry-reservations-overlay .note { margin-top: 8px; color: var(--secondary-text-color, #555); }
  .laundry-reservations-overlay .error { color: var(--error-color, #c62828); }
`;

const DAY_MS = 86400000;
const dayPoint = (day) => new Date(`${day}T00:00:00Z`);
const addDays = (day, by) => new Date(dayPoint(day).getTime() + by * DAY_MS).toISOString().slice(0, 10);
const num = (value) => {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : undefined;
};

const formatWhen = (dates, start, end) => {
  const from = new Date(start);
  if (Number.isNaN(from.getTime())) return String(start || "");
  const to = end ? new Date(end) : undefined;
  const day = dates.dayKey(from) === dates.dayKey(new Date()) ? "Today" : dates.day(from);
  const time = dates.clock(from);
  if (!to || Number.isNaN(to.getTime())) return `${day} ${time}`;
  const toTime = dates.clock(to);
  return `${day} ${time}–${toTime}`;
};

class LaundryReservationsCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = undefined;
    this._config = {};
    this._signature = null;
    this._modal = undefined;
    this._busy = false;
    this._message = undefined;
  }

  static getStubConfig() {
    return { type: "custom:laundry-reservations-card" };
  }

  setConfig(config) {
    this._config = config || {};
    this._signature = null;
    this._closeOverlay();
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    const signature = this._buildSignature();
    if (signature !== this._signature) {
      this._signature = signature;
      this._render();
      this._syncOverlay();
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
          name: attrs.venue,
          entryId: attrs.entry_id,
          machines: new Map(),
          quotas: new Map(),
          free: undefined,
          total: undefined,
        });
      }
      const venue = venues.get(id);
      if (!venue.name && attrs.venue) venue.name = attrs.venue;
      if (attrs.machine_id && entityId.endsWith("_status")) {
        // A machine sensor: the status entity carries the state and the extras.
        venue.machines.set(attrs.machine_id, {
          id: attrs.machine_id,
          name: attrs.machine_name || attrs.machine_id,
          state: state.state,
          bookingAvailable: attrs.booking_available === true,
        });
      } else if (Array.isArray(attrs.machine_ids) && attrs.category) {
        venue.quotas.set(entityId, {
          entityId,
          label: attrs.category,
          remaining: num(state.state),
          window: attrs.booking_window,
          timeZone: attrs.booking_timezone,
          exhausted: attrs.exhausted === true,
          enabled: attrs.enabled !== false,
          machineIds: attrs.machine_ids,
          group: attrs.booking_group_id ? {
            id: attrs.booking_group_id, name: attrs.category, bookingAvailable: true,
          } : undefined,
        });
      } else if (entityId.endsWith("_available_machines")) {
        venue.free = num(state.state);
      } else if (entityId.endsWith("_machines")) {
        venue.total = num(state.state);
      }
    }

    if (wanted) return venues.get(wanted);
    return venues.values().next().value;
  }

  _buildSignature() {
    const venue = this._venue();
    if (!venue) return "none";
    return JSON.stringify({
      ...venue, machines: [...venue.machines.values()], quotas: [...venue.quotas.values()],
      reservations: this._reservations(venue), dateTime: dateTimeSettings(this._hass),
    });
  }

  /** Upcoming reservations for this venue, soonest first. */
  _reservations(venue) {
    const states = (this._hass && this._hass.states) || {};
    const now = Date.now();
    const found = [];
    for (const [entityId, state] of Object.entries(states)) {
      const attrs = state.attributes || {};
      if (attrs.provider === undefined || attrs.venue_id !== venue.id || attrs.entry_id !== venue.entryId) continue;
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
      this.shadowRoot.innerHTML = `<style>${CARD_CSS}</style><ha-card><div class="empty">${this._escape(message)}</div></ha-card>`;
      return;
    }

    const title = this._config.title || "Reservations";
    const reservations = this._reservations(venue).slice(0, num(this._config.max_reservations) || 5);
    const readOnly = this._config.read_only === true;

    this.shadowRoot.innerHTML = `<style>${CARD_CSS}</style>
      <ha-card>
        <div class="header">
          <span class="title">${this._escape(title)}</span>
          <span class="account">${this._escape(venue.name || venue.id)}</span>
        </div>
        ${!readOnly && venue.free !== undefined && venue.total !== undefined
          ? `<div class="chips">${this._chip("mdi:washing-machine", `${venue.free} free / ${venue.total}`)}</div>`
          : ""}
        ${this._renderReservations(reservations, readOnly)}
        ${readOnly ? "" : this._renderQuotas(venue)}
        ${this._message ? `<div role="status" class="message${this._success ? " success" : ""}">${this._escape(this._message)}</div>` : ""}
        <div class="foot">Laundry Hub ${CARD_VERSION}</div>
      </ha-card>`;
    if (!readOnly) this._bindActions(venue);
  }

  _chip(icon, text) {
    return `<span class="chip"><ha-icon icon="${icon}"></ha-icon>${this._escape(text)}</span>`;
  }

  _renderReservations(reservations, readOnly) {
    if (!reservations.length) {
      return `<div class="section-title">Upcoming</div>
        <div class="empty">No upcoming reservations.</div>`;
    }
    const now = Date.now();
    const dates = laundryDateTime(dateTimeSettings(this._hass));
    return `<div class="section-title">Upcoming</div>
      ${reservations
        .map((booking) => {
          const active = new Date(booking.start).getTime() <= now;
          return `<div class="reservation${active ? " active" : ""}">
            <div class="reservation-main">
              <span class="reservation-machine">${this._escape(booking.machine || "Reservation")}</span>
              <span class="reservation-when">${this._escape(formatWhen(dates, booking.start, booking.end))}${active ? " · now" : ""}</span>
            </div>
            ${readOnly ? "" : `<button class="action danger" data-cancel="${this._escape(booking.id)}"
              data-venue="${this._escape(booking.venueId)}"
              data-entry="${this._escape(booking.entryId || "")}"
              title="${booking.can_cancel === false ? "This reservation cannot be cancelled" : "Cancel this reservation"}"
              ${booking.can_cancel === false || this._busy ? "disabled" : ""}>Cancel</button>`}
          </div>${!readOnly && booking.can_cancel === false ? '<div class="reservation-note">The laundry does not allow this one to be cancelled.</div>' : ""}`;
        })
        .join("")}`;
  }

  _renderQuotas(venue) {
    const quotas = [...venue.quotas.values()].filter((quota) => quota.enabled !== false);
    if (!quotas.length) return "";
    return quotas.map((quota) => this._renderQuota(venue, quota)).join("");
  }

  _renderQuota(venue, quota) {
    const machines = quota.group ? [quota.group] : quota.machineIds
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
    const quotaText = this._quotaText(quota);
    return `<div class="quota">
      ${quota.group && !quotaText ? "" : `<div class="quota-head">
        <span class="quota-label">${this._escape(quota.label)}</span>
        <span class="quota-left${quota.exhausted ? " none" : ""}">${quotaText}</span>
      </div>`}
      <div class="machines">
        ${machines
          .map(
            (machine) => `<button class="machine" type="button" aria-haspopup="dialog"
              data-machine="${this._escape(machine.id)}" data-quota="${this._escape(quota.entityId)}"
              data-state="${this._escape(machine.state)}" ${machine.bookingAvailable ? "" : "disabled"}>
              ${quota.group ? "" : '<span class="dot" aria-hidden="true"></span>'}${this._escape(machine.name)}
              ${machine.state === "running" ? '<span class="running-label">running</span>' : ""}
            </button>`
          )
          .join("")}
      </div>
      ${machines.some((m) => !m.bookingAvailable) ? '<div class="note">Reservations for some machines are not available from this provider.</div>' : ""}
    </div>`;
  }

  _quotaText(quota) {
    if (quota.remaining === undefined) return "";
    if (quota.remaining <= 0) return "No reservations left";
    return `${quota.remaining} reservation${quota.remaining === 1 ? "" : "s"} left`;
  }

  _bindActions(venue) {
    this.shadowRoot.querySelectorAll("button[data-cancel]").forEach((button) => {
      button.addEventListener("click", () => this._cancel(button));
    });
    this.shadowRoot.querySelectorAll("button[data-machine]").forEach((button) => {
      button.addEventListener("click", () => {
        const quota = venue.quotas.get(button.getAttribute("data-quota"));
        const target = quota?.group || venue.machines.get(button.getAttribute("data-machine"));
        return this._openOverlay(venue, quota, target, button);
      });
    });
  }

  disconnectedCallback() {
    this._closeOverlay(false);
  }

  _ensureOverlay() {
    if (this._overlay) return this._overlay;
    const holder = document.createElement("div");
    holder.className = "laundry-reservations-overlay";
    holder.style.cssText = "position:fixed;inset:0;z-index:9999;display:block;";
    // The host lives outside the HA/card shadow roots, including on mobile.
    document.body.appendChild(holder);
    this._overlay = holder;
    this._escapeListener = (event) => {
      if (event.key === "Escape") this._closeOverlay();
      if (event.key === "Tab") {
        const controls = [...holder.querySelectorAll(".panel button:not(:disabled), .panel input:not(:disabled)")];
        if (!controls.length) return;
        const active = document.activeElement;
        const first = controls[0];
        const last = controls[controls.length - 1];
        if (!controls.includes(active) || active === (event.shiftKey ? first : last)) {
          event.preventDefault();
          (event.shiftKey ? last : first).focus();
        }
      }
    };
    document.addEventListener("keydown", this._escapeListener);
    return holder;
  }

  _closeOverlay(restoreFocus = true) {
    const trigger = this._modal?.trigger;
    this._modal = undefined;
    if (!this._overlay) return;
    document.removeEventListener("keydown", this._escapeListener);
    this._overlay.remove();
    this._overlay = undefined;
    if (restoreFocus) trigger?.focus?.();
  }

  _slotPayload(modal) {
    return {
      machine_id: modal.machine.id,
      venue_id: modal.venueId,
      ...(modal.entryId ? { entry_id: modal.entryId } : {}),
    };
  }

  async _fetchSlots(modal, day, days) {
    const result = await this._hass.callService("laundry_hub", "slots", {
      ...this._slotPayload(modal), date: day, days,
    }, undefined, false, true);
    const data = result?.response;
    if (!Array.isArray(data?.slots)) throw new Error("No calendar response received");
    modal.from = data.from || modal.from;
    if (!modal.pooled || !modal.to || data.to >= modal.to) {
      modal.to = data.to || modal.to;
      modal.hasNext = modal.pooled && data.has_next === true;
    }
    return data.slots;
  }

  _minimumDay(modal) {
    return modal.from && modal.from > modal.today ? modal.from : modal.today;
  }

  _forDay(modal, slots, day) {
    return slots.filter((slot) => modal.dayKey(Date.parse(slot.start)) === day);
  }

  async _openOverlay(venue, quota, machine, trigger) {
    if (this._busy || !quota || !machine?.bookingAvailable) return;
    // The booking API takes provider calendar dates, not viewer-local instants.
    const dayKey = calendarDayKey(quota.timeZone || dateTimeSettings(this._hass).timeZone);
    const modal = {
      machine, pooled: Boolean(quota.group), quotaId: quota.entityId, venueId: venue.id, entryId: venue.entryId, trigger,
      dayKey, today: dayKey(Date.now()),
      from: quota.window?.from, to: quota.window?.to, slots: [], loading: true,
    };
    modal.day = this._minimumDay(modal);
    this._modal = modal;
    this._syncOverlay();
    try {
      let searchDay = modal.day;
      let days = 1;
      while (this._modal === modal && (!modal.to || searchDay <= modal.to)) {
        const slots = await this._fetchSlots(modal, searchDay, days);
        if (this._modal !== modal) return;
        if (searchDay === modal.day) modal.slots = this._forDay(modal, slots, modal.day);
        const first = slots.find((slot) => !slot.taken && !slot.mine && Date.parse(slot.start) >= Date.now());
        if (first) {
          modal.day = dayKey(Date.parse(first.start));
          modal.slots = this._forDay(modal, slots, modal.day);
          break;
        }
        searchDay = addDays(searchDay, days);
        if (!modal.to || searchDay > modal.to) break;
        days = Math.min(14, Math.round((dayPoint(modal.to) - dayPoint(searchDay)) / DAY_MS) + 1);
      }
    } catch (err) {
      modal.error = `Could not load slots: ${err?.message || err}`;
    } finally {
      modal.loading = false;
      if (this._modal === modal) this._syncOverlay();
    }
  }

  async _showDay(modal, day) {
    if (this._modal !== modal || modal.loading || this._busy || !day ||
        day < this._minimumDay(modal) || (modal.to && day > modal.to && !modal.hasNext)) return;
    const previousDay = modal.day;
    const previousSlots = modal.slots;
    modal.day = day;
    modal.slots = [];
    modal.error = undefined;
    modal.loading = true;
    this._syncOverlay();
    try {
      const slots = await this._fetchSlots(modal, day, 1);
      if (modal.pooled && modal.to && day > modal.to) {
        modal.day = previousDay;
        modal.slots = previousSlots;
      } else {
        modal.slots = this._forDay(modal, slots, day);
      }
    } catch (err) {
      if (modal.pooled && modal.to && day > modal.to) {
        modal.day = previousDay;
        modal.slots = previousSlots;
      }
      modal.error = `Could not load slots: ${err?.message || err}`;
    } finally {
      modal.loading = false;
      if (this._modal === modal) this._syncOverlay();
    }
  }

  _syncOverlay() {
    const modal = this._modal;
    if (!modal) return;
    const holder = this._ensureOverlay();
    const escape = (value) => this._escape(value);
    const dates = laundryDateTime(dateTimeSettings(this._hass));
    const minDay = this._minimumDay(modal);
    const locked = modal.loading || this._busy;
    const exhausted = this._venue()?.quotas.get(modal.quotaId)?.exhausted;
    const max = modal.to ? `max="${escape(modal.to)}"` : "";
    const canAdvance = modal.to && (modal.day < modal.to || modal.hasNext);
    const windowNote = modal.to
      ? `${modal.pooled ? "Calendar shown through" : "Bookable until"} ${escape(dates.calendarLabel(dayPoint(modal.to)))}`
      : "Booking window unavailable";
    holder.innerHTML = `<style>${OVERLAY_CSS}</style>
      <button type="button" class="backdrop" tabindex="-1" aria-label="Close calendar" data-backdrop=""></button>
      <section class="panel" role="dialog" aria-modal="true" aria-label="${escape(modal.machine.name)}">
        <div class="modal-row"><h2>${escape(modal.machine.name)}</h2>
          <button type="button" data-close="" aria-label="Close calendar">✕</button></div>
        <div class="modal-row modal-day">
          <button type="button" data-prev="" aria-label="Previous day" ${locked || modal.day <= minDay ? "disabled" : ""}>‹</button>
          <label class="day-field">Day <input type="date" value="${escape(modal.day)}" min="${escape(minDay)}"
            ${max} ${locked || !modal.to ? "disabled" : ""}></label>
          <button type="button" data-next="" aria-label="Next day" ${locked || !canAdvance ? "disabled" : ""}>›</button>
        </div>
        <div class="note">${windowNote}</div>
        ${exhausted ? '<div class="note">No reservations left in this category — cancel one above to free a slot.</div>' : ""}
        ${modal.error ? `<div class="note error" role="alert">${escape(modal.error)}</div>` : ""}
        ${modal.loading ? '<div class="note" role="status">Loading slots…</div>' : this._renderModalSlots(modal, locked, exhausted, dates)}
      </section>`;
    const bind = (selector, callback) => holder.querySelector(selector)?.addEventListener("click", callback);
    holder.querySelector("button[data-close]")?.focus?.();
    bind("button[data-close]", () => this._closeOverlay());
    bind("button[data-backdrop]", () => this._closeOverlay());
    bind("button[data-prev]", () => this._showDay(modal, addDays(modal.day, -1)));
    bind("button[data-next]", () => this._showDay(modal, addDays(modal.day, 1)));
    holder.querySelector('input[type="date"]')?.addEventListener("change", (event) => {
      if (!event.target.validity.valid || !event.target.value) event.target.value = modal.day;
      else this._showDay(modal, event.target.value);
    });
    holder.querySelectorAll("button[data-book]").forEach((button) => {
      button.addEventListener("click", () => this._book(modal, button.getAttribute("data-start")));
    });
    holder.querySelectorAll("button[data-cancel]").forEach((button) => {
      button.addEventListener("click", () => this._cancel(button, modal));
    });
  }

  _renderModalSlots(modal, locked, exhausted, dates) {
    if (!modal.slots.length) return modal.error ? "" : '<div class="note">No turns are available for this day.</div>';
    return `<div class="slots">${modal.slots.map((slot) => {
      const past = Date.parse(slot.start) < Date.now();
      const state = slot.mine ? "Yours" : slot.taken ? (modal.pooled ? "Unavailable" : "Booked") : past ? "Past" : "Free";
      const css = slot.mine ? "mine" : slot.taken || past ? "taken" : "free";
      const time = `${this._escape(dates.clock(Date.parse(slot.start)))}–${this._escape(dates.clock(Date.parse(slot.end)))}`;
      const label = `<span class="time">${time}</span><span class="slot-state">${state}</span>`;
      if (modal.pooled && slot.mine && slot.reservation_id && Date.parse(slot.end) > Date.now()) {
        return `<div class="slot mine cancelable">${label}
          <button type="button" data-cancel="${this._escape(slot.reservation_id)}"
            data-venue="${this._escape(modal.venueId)}" data-entry="${this._escape(modal.entryId)}"
            aria-label="Cancel reservation at ${time}" ${locked ? "disabled" : ""}>Cancel</button></div>`;
      }
      return `<button type="button" class="slot ${css}" data-book="" data-start="${this._escape(slot.start)}"
        ${locked || exhausted || slot.taken || slot.mine || past ? "disabled" : ""}>${label}</button>`;
    }).join("")}</div>`;
  }

  async _book(modal, start) {
    if (this._modal !== modal || this._busy || modal.loading) return;
    this._busy = true;
    this._message = undefined;
    this._success = false;
    modal.error = undefined;
    this._syncOverlay();
    try {
      let bookingError;
      try {
        await this._hass.callService("laundry_hub", "book", {
          ...this._slotPayload(modal), start,
        }, undefined, false, true);
      } catch (err) {
        bookingError = err;
      }
      let readFailed = false;
      try {
        // A failed response can follow a successful write. Check the exact
        // turn, without replaying the booking, before reporting the outcome.
        modal.slots = this._forDay(modal, await this._fetchSlots(modal, modal.day, 1), modal.day);
      } catch {
        readFailed = true;
      }
      if (bookingError && !modal.slots.some((slot) => slot.start === start && slot.mine)) {
        modal.error = `Booking not confirmed: ${bookingError.message || bookingError}`;
        if (readFailed) {
          modal.error += " Could not reload the calendar; reopen it before trying again.";
          modal.slots = [];
        }
        if (this._modal !== modal) this._message = modal.error;
        return;
      }
      this._success = true;
      const dates = laundryDateTime(dateTimeSettings(this._hass));
      this._message = `Reserved ${modal.machine.name} at ${formatWhen(dates, start)}.`;
      if (readFailed) this._message += " Could not reload the calendar.";
      if (this._modal === modal) {
        modal.slots = modal.slots.map((slot) => slot.start === start ? { ...slot, taken: true, mine: true } : slot);
        this._syncOverlay();
        this._closeOverlay();
      }
    } finally {
      this._busy = false;
      this._render();
      this._syncOverlay();
    }
  }

  async _cancel(button, modal) {
    if (this._busy || (modal && this._modal !== modal)) return;
    const reservationId = button.getAttribute("data-cancel");
    const venueId = button.getAttribute("data-venue");
    const entryId = button.getAttribute("data-entry");
    this._busy = true;
    this._success = false;
    this._message = undefined;
    if (modal) modal.error = undefined;
    this._render();
    if (modal) this._syncOverlay();
    try {
      await this._hass.callService("laundry_hub", "cancel", {
        reservation_id: reservationId,
        venue_id: venueId,
        ...(entryId ? { entry_id: entryId } : {}),
      });
      this._success = true;
      this._message = "Reservation cancelled.";
      if (modal && this._modal === modal) {
        modal.slots = [];
        try {
          modal.slots = this._forDay(modal, await this._fetchSlots(modal, modal.day, 1), modal.day);
        } catch (err) {
          modal.error = `Reservation cancelled. Could not reload slots: ${err?.message || err}`;
        }
      }
    } catch (err) {
      this._message = `Cancelling failed: ${(err && err.message) || err}`;
      if (modal) modal.error = this._message;
    } finally {
      this._busy = false;
      this._signature = null;
      this._render();
      if (modal) this._syncOverlay();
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
  customElements.define("laundry-reservations-card", class extends LaundryReservationsCard {});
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
