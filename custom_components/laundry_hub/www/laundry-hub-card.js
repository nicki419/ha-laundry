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
 *   venue: nordre_alle_12        (optional — pin one room; default: selector
 *                                 across every venue found, remembering the
 *                                 last picked room in localStorage)
 *   compact: false               (optional)
 *   running_only: true           (optional — opens as a "running now" summary;
 *                                 the All machines button expands it in place)
 *   all_machines_path: /laundry  (optional — navigate to a view instead of
 *                                 expanding in place)
 *   alerts:                      (optional — room-level alerts, see README)
 *     - entity: binary_sensor.laundry_water_leak
 *       label: Water leak
 *       icon: mdi:water-alert
 *
 * Per-machine warnings (door left open, leak at the machine, fault) belong to
 * the machine itself and are drawn on its tile, not in the room banner.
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

const CARD_VERSION = "0.5.0";

/**
 * Styles for the machine dialog, which is mounted on document.body (outside the
 * card and outside this shadow root) so no ancestor transform can trap it.
 */
const OVERLAY_CSS = `<style>
  .backdrop { position: absolute; inset: 0; background: rgba(0, 0, 0, 0.45); }
  .panel { position: absolute; left: 50%; top: 50%; transform: translate(-50%, -50%);
    width: min(420px, 92vw); max-height: 82vh; overflow-y: auto; box-sizing: border-box;
    background: var(--card-background-color, #fff); color: var(--primary-text-color);
    border-radius: 14px; padding: 14px 16px 16px; box-shadow: 0 12px 40px rgba(0, 0, 0, 0.35);
    font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif); }
  .head { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .title { font-size: 1rem; font-weight: 600; }
  .close { border: 0; background: transparent; color: var(--secondary-text-color);
    font-size: 1rem; line-height: 1; cursor: pointer; padding: 6px 8px; border-radius: 8px; }
  .close:hover { background: var(--secondary-background-color); }
  .body { margin-top: 6px; }
  .foot { margin-top: 10px; font-size: 0.68rem; color: var(--secondary-text-color); opacity: 0.7; }
  .detail-title { font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.03em;
    color: var(--secondary-text-color); margin: 8px 0 2px; }
  .detail-row { display: flex; justify-content: space-between; gap: 8px; font-size: 0.8rem;
    color: var(--secondary-text-color); padding: 1px 0; }
  .detail-row b { color: var(--primary-text-color); font-weight: 500; }
  .detail-row b.taken { color: var(--warning-color, #ff9800); }
  .detail-row b.free { color: var(--success-color, #43a047); }
</style>`;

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
  .venue-bar { display: flex; align-items: center; gap: 8px; margin-bottom: 12px; }
  .venue-label { font-size: 0.78rem; color: var(--secondary-text-color); }
  .venue-select {
    font: inherit; font-size: 0.85rem; padding: 5px 8px; border-radius: 8px;
    border: 1px solid var(--divider-color, rgba(127,127,127,0.3));
    background: var(--secondary-background-color, rgba(127,127,127,0.1));
    color: var(--primary-text-color);
  }
  .grid { display: grid; gap: 10px; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); }
  .machine {
    border: 1px solid var(--divider-color, rgba(127,127,127,0.25));
    border-left: 4px solid var(--machine-color, var(--primary-color));
    border-radius: 10px; padding: 10px; display: flex; flex-direction: column; gap: 4px;
    background: var(--card-background-color); position: relative;
    align-content: start;
  }
  .machine .actions { margin-top: auto; }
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
  .group-title { font-size: 0.78rem; font-weight: 500; letter-spacing: 0.02em;
    text-transform: uppercase; color: var(--secondary-text-color); margin: 14px 0 8px; }
  .group-title:first-child { margin-top: 0; }
  .group-count { color: var(--secondary-text-color); opacity: 0.75; }
  .machine { cursor: pointer; }
  .detail { padding-top: 2px; }
  .note { font-size: 0.85rem; color: var(--secondary-text-color); margin: 4px 0 10px; }
  .all-row { display: flex; justify-content: flex-end; margin-top: 10px; }
  .all-link {
    display: inline-flex; align-items: center; gap: 4px; cursor: pointer;
    font: inherit; font-size: 0.82rem; padding: 5px 10px; border-radius: 8px;
    border: 1px solid var(--divider-color, rgba(127,127,127,0.3));
    background: transparent; color: var(--primary-color);
  }
  .all-link ha-icon { --mdc-icon-size: 16px; }
  .alerts { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }
  .alert {
    display: inline-flex; align-items: center; gap: 6px; padding: 5px 10px;
    border-radius: 8px; font-size: 0.8rem; font-weight: 500;
    background: var(--error-color, #db4437); color: var(--text-primary-color, #fff);
  }
  .alert ha-icon { --mdc-icon-size: 16px; }
  .machine-alerts { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 2px; }
  .machine-alert {
    display: inline-flex; align-items: center; gap: 3px; padding: 2px 7px;
    border-radius: 999px; font-size: 0.7rem; font-weight: 500;
    background: var(--error-color, #db4437); color: var(--text-primary-color, #fff);
  }
  .machine-alert ha-icon { --mdc-icon-size: 13px; }
  .error { color: var(--error-color, #db4437); font-size: 0.8rem; margin-top: 8px; }
`;

class LaundryHubCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = undefined;
    this._config = {};
    this._signature = null;
    this._timer = undefined;
    this._selectedVenueId = undefined;
    this._expanded = false;
    this._detail = null;
  }

  static getStubConfig(hass) {
    return { type: "custom:laundry-hub-card" };
  }

  static getConfigElement() {
    return document.createElement("laundry-hub-card-editor");
  }

  setConfig(config) {
    this._config = config || {};
    this._signature = null;
    this._render();
  }

  connectedCallback() {
    this._timer = window.setInterval(() => this._tick(), 1000);
    this._onKeyDown = (event) => {
      if (event.key === "Escape" && this._detail) this._closeDetail();
    };
    document.addEventListener("keydown", this._onKeyDown);
  }

  disconnectedCallback() {
    if (this._timer) window.clearInterval(this._timer);
    this._timer = undefined;
    if (this._onKeyDown) document.removeEventListener("keydown", this._onKeyDown);
    this._onKeyDown = undefined;
    this._removeOverlay();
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
          alerts: [],
        });
      }
      const venue = venues.get(attrs.venue_id);
      if (attrs.balance_display) venue.balance = attrs.balance_display;
      if (Array.isArray(attrs.bookings)) venue.bookings = attrs.bookings;

      if (!attrs.machine_id) continue;
      // The status sensor is the machine's identity. Other per-machine sensors
      // (remaining time, power, …) carry machine_id too but must not add a tile.
      const isStatus =
        MACHINE_STATES.includes(state.state) ||
        entityId.endsWith("_status") ||
        attrs.device_class === "enum";
      if (!isStatus) continue;

      const remaining = attrs.remaining == null ? null : Number(attrs.remaining);
      const availableAt =
        attrs.available_at ||
        (Number.isFinite(remaining) && remaining > 0
          ? new Date(Date.now() + remaining * 60000).toISOString()
          : null);
      const machineAlerts = this._machineAlerts(entityId, attrs, state.state);
      const existing = venue.machines.get(attrs.machine_id);
      if (existing) {
        // A second per-machine sensor (remaining time, door, …) contributes its
        // alerts but never replaces the tile.
        for (const alert of machineAlerts) {
          if (!existing.alerts.some((item) => item.label === alert.label)) {
            existing.alerts.push(alert);
          }
        }
        continue;
      }
      venue.machines.set(attrs.machine_id, {
        id: attrs.machine_id,
        name:
          attrs.machine_name ||
          (attrs.name && !String(attrs.name).includes("Status")
            ? attrs.name
            : String(attrs.machine_id || "").replace(/_/g, " ")),
        state: MACHINE_STATES.includes(state.state)
          ? state.state
          : state.state === "unavailable"
            ? "offline"
            : "unknown",
        kind: attrs.kind || "unknown",
        availableAt,
        program:
          MACHINE_STATES.includes(state.state) && state.state === "running"
            ? attrs.program
            : undefined,
        rawStatus: attrs.raw_status,
        bookable: attrs.bookable !== false,
        // A provider that cannot book (capabilities.booking=False) must not offer
        // the button at all; a greyed-out Book on every tile reads as a broken card.
        bookingAvailable: attrs.booking_available !== false,
        // A run is "mine" when the provider says the machine is booked/started by
        // this account. `booked_by_me` is the contract's field; `mine` is accepted
        // for providers that expose a dedicated flag.
        mine: attrs.booked_by_me === true || attrs.mine === true,
        programText: attrs.program || undefined,
        history: Array.isArray(attrs.history) ? attrs.history : [],
        slots: Array.isArray(attrs.slots) ? attrs.slots : [],
        temperature: Number.isFinite(attrs.temperature) ? attrs.temperature : undefined,
        alerts: machineAlerts,
      });
    }
    // Room-level alerts are declared in the card config (they usually have no
    // venue attributes of their own), so they are attached to the room(s) here.
    for (const item of this._alertConfig()) {
      if (item.machine) continue;
      const entityState = hass.states[item.entity];
      if (!entityState) continue;
      const targets = item.venue
        ? [item.venue]
        : [...venues.keys()];
      for (const venueId of targets) {
        const venue = venues.get(venueId);
        if (!venue) continue;
        venue.alerts.push({
          entityId: item.entity,
          state: entityState.state,
          attrs: entityState.attributes || {},
        });
      }
    }
    return [...venues.values()];
  }

  _alertConfig() {
    const alerts = this._config.alerts;
    return Array.isArray(alerts) ? alerts.filter((item) => item && item.entity) : [];
  }

  _alertVenues(alertConfig) {
    if (alertConfig.venue) return [alertConfig.venue];
    const venueIds = new Set();
    for (const state of Object.values((this._hass && this._hass.states) || {})) {
      const attrs = state.attributes || {};
      if (attrs.venue_id && attrs.provider) venueIds.add(attrs.venue_id);
    }
    return [...venueIds];
  }

  _isConfiguredAlert(entityId) {
    return this._alertConfig().some((item) => item.entity === entityId);
  }

  /**
   * Return the warnings that belong to a machine.
   *
   * Three sources, in order of specificity:
   *  1. room alerts declared in the config that name this machine (`machine: vask_1`)
   *  2. entities whose own `machine_id` attribute matches this machine
   *  3. the machine's own state: a fault is a machine warning, not a room one
   */
  _machineAlerts(entityId, attrs, state) {
    const alerts = [];
    const active = (value) => value === "on" || value === "true" || value === true;
    for (const item of this._alertConfig()) {
      if (item.machine && item.machine === attrs.machine_id) {
        const entityState = this._hass && this._hass.states ? this._hass.states[item.entity] : undefined;
        if (entityState && active(entityState.state)) {
          alerts.push({ label: item.label || "Warning", icon: item.icon || "mdi:alert" });
        }
      }
    }
    if (this._isConfiguredAlert(entityId)) {
      return alerts;
    }
    const isAlertEntity =
      (typeof entityId === "string" && entityId.startsWith("binary_sensor.")) ||
      attrs.device_class === "problem" ||
      attrs.device_class === "door" ||
      attrs.device_class === "window";
    if (isAlertEntity && active(state)) {
      alerts.push({
        label: attrs.friendly_name ? String(attrs.friendly_name).replace(/^.*?·\s*/, "") : "Warning",
        icon: attrs.icon || "mdi:alert",
      });
    }
    // The state line already reads "Out of order"; only add the chip when the
    // machine is faulty *and* something else is going on worth calling out.
    return alerts;
  }

  _storedVenue() {
    try {
      return window.localStorage.getItem("laundry-hub-card.venue") || undefined;
    } catch (error) {
      return undefined;
    }
  }

  _activeVenue(venues) {
    if (!venues.length) return undefined;
    const wanted = this._selectedVenueId || this._storedVenue();
    return venues.find((venue) => venue.id === wanted) || venues[0];
  }

  _selectVenue(venueId) {
    if (!venueId) return;
    this._selectedVenueId = venueId;
    try {
      window.localStorage.setItem("laundry-hub-card.venue", venueId);
    } catch (error) {
      // Private browsing / blocked storage: selection still works for this card.
    }
    this._signature = null;
    this._render();
  }

  _buildSignature() {
    if (!this._hass) return "";
    return this._venues()
      .map((venue) => {
        const machines = [...venue.machines.values()]
          .map(
            (m) =>
              `${m.id}:${m.state}:${m.availableAt || ""}:${(m.alerts || [])
                .map((alert) => alert.label)
                .join("+")}`
          )
          .join(",");
        const alerts = (venue.alerts || []).map((alert) => `${alert.entityId}:${alert.state}`).join(",");
        return `${venue.id}|${venue.balance || ""}|${venue.bookings.length}|${machines}|${alerts}`;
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
    const allVenues = this._venues();
    const venues = this._config.venue
      ? allVenues.filter((venue) => venue.id === this._config.venue)
      : allVenues;
    if (!venues.length) {
      const message = this._config.venue
        ? `Laundry room “${this._escape(this._config.venue)}” was not found.`
        : "No Laundry Hub entities found. Set up the integration first.";
      this.shadowRoot.innerHTML = `<style>${CARD_CSS}</style><ha-card>
        <div class="empty">${message}</div>
      </ha-card>`;
      return;
    }
    const venue = this._activeVenue(venues);
    const title = this._config.title || venue.name;
    const selector = venues.length > 1 ? this._renderVenueSelect(venues, venue) : "";
    this.shadowRoot.innerHTML = `<style>${CARD_CSS}</style>
      <ha-card>
        <div class="header">
          <span class="title">${this._escape(title)}</span>
          <span class="account">${this._escape(venue.account || "")}</span>
        </div>
        ${selector}
        ${this._renderVenue(venue)}
      </ha-card>`;
    this._bindActions();
    this._syncOverlay();
  }

  /**
   * Keep the machine dialog in sync with the card state.
   *
   * The dialog is mounted on document.body, not inside the card: Home Assistant's
   * mobile view wraps cards in containers with `transform` and `overflow`, and
   * any transformed ancestor turns a `position: fixed` child into an in-flow box
   * — which is exactly why the earlier inline/fixed attempts "expanded" on a
   * phone instead of covering the screen. body has no such ancestor.
   */
  _syncOverlay() {
    const machine = this._detail ? this._findMachine(this._detail) : undefined;
    if (!machine) {
      this._removeOverlay();
      return;
    }
    const holder = this._ensureOverlay();
    if (!holder) return;
    holder.innerHTML = `${OVERLAY_CSS}
      <div class="backdrop" data-close-detail></div>
      <div class="panel" role="dialog" aria-modal="true" aria-label="${this._escape(machine.name)}">
        <div class="head">
          <span class="title">${this._escape(machine.name)}</span>
          <button class="close" data-close-detail aria-label="Close">✕</button>
        </div>
        <div class="body">${this._renderMachineDetail(machine)}</div>
        <div class="foot">Laundry Hub ${CARD_VERSION}</div>
      </div>`;
    holder.querySelectorAll("[data-close-detail]").forEach((node) => {
      node.addEventListener("click", (event) => {
        event.preventDefault();
        this._closeDetail();
      });
    });
    holder.querySelector(".panel").addEventListener("click", (event) => event.stopPropagation());
  }

  /** Create the overlay host once and keep it attached to the page. */
  _ensureOverlay() {
    if (this._overlay && this._overlay.isConnected) return this._overlay;
    const holder = document.createElement("div");
    holder.id = "laundry-hub-overlay";
    holder.style.cssText =
      "position:fixed;inset:0;z-index:9999;display:block;background:transparent;";
    (document.body || document.documentElement).appendChild(holder);
    this._overlay = holder;
    return holder;
  }

  _removeOverlay() {
    if (this._overlay) {
      this._overlay.remove();
      this._overlay = undefined;
    }
  }

  _renderVenueSelect(venues, active) {
    return `<div class="venue-bar">
        <label class="venue-label" for="venue-select">Laundry room</label>
        <select id="venue-select" class="venue-select">
          ${venues
            .map(
              (venue) =>
                `<option value="${this._escape(venue.id)}" ${venue.id === active.id ? "selected" : ""}>${this._escape(venue.name)}</option>`
            )
            .join("")}
        </select>
      </div>`;
  }

  _renderVenue(venue) {
    const all = [...venue.machines.values()].sort((a, b) => a.name.localeCompare(b.name));
    const runningOnly = Boolean(this._config.running_only) && !this._expanded;
    const machines = runningOnly
      ? all.filter((machine) => machine.state === "running")
      : all;
    const free = all.filter((m) => m.state === "available").length;
    const chips = [];
    if (venue.balance) {
      chips.push(`<span class="chip"><ha-icon icon="mdi:wallet"></ha-icon>${this._escape(venue.balance)}</span>`);
    }
    const running = all.filter((m) => m.state === "running").length;
    chips.push(
      `<span class="chip"><ha-icon icon="mdi:washing-machine"></ha-icon>${free} free / ${all.length}</span>`
    );
    if (runningOnly) {
      // Only this account's runs are counted here; other people's machines are
      // mentioned in the note, never as "running now" on your home screen.
      const mineRunning = all.filter((m) => m.state === "running" && m.mine).length;
      if (mineRunning) {
        chips.push(
          `<span class="chip"><ha-icon icon="mdi:account-check"></ha-icon>${mineRunning} of yours running</span>`
        );
      }
    } else if (Boolean(this._config.running_only)) {
      chips.push(
        `<span class="chip"><ha-icon icon="mdi:view-grid-outline"></ha-icon>${all.length} machines</span>`
      );
      if (running) {
        chips.push(
          `<span class="chip"><ha-icon icon="mdi:play-circle-outline"></ha-icon>${running} running</span>`
        );
      }
    }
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
    const emptyMessage = runningOnly
      ? "Nothing is running right now — tap All machines to see the whole room."
      : "No machines reported for this laundry room.";
    const machinesHtml = machines.length
      ? (runningOnly ? this._renderRunningSections(venue, machines, all) : this._renderKindSections(venue, machines))
      : `<div class="empty">${emptyMessage}</div>`;
    let allLink = "";
    if (this._config.running_only) {
      const label = this._expanded ? "Running only" : "All machines";
      const icon = this._expanded ? "mdi:filter-variant-minus" : "mdi:view-grid-outline";
      const attribute = this._config.all_machines_path ? "data-show-all" : "data-toggle-all";
      allLink = `<div class="all-row">
           <button class="all-link" ${attribute}>
             <ha-icon icon="${icon}"></ha-icon>${label}
           </button>
         </div>`;
    } else if (this._config.all_machines_path) {
      allLink = `<div class="all-row">
           <button class="all-link" data-show-all>
             <ha-icon icon="mdi:view-grid-outline"></ha-icon>All machines
           </button>
         </div>`;
    }
    return `
      ${this._renderRoomAlerts(venue)}
      <div class="chips">${chips.join("")}</div>
      ${machinesHtml}
      ${booking}
      ${allLink}
    `;
  }

  /** Washers, dryers and anything else as separate blocks. */
  _renderKindSections(venue, machines) {
    const order = ["washer", "dryer"];
    const groups = new Map();
    for (const machine of machines) {
      const key = order.includes(machine.kind) ? machine.kind : "other";
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(machine);
    }
    const label = { washer: "Washers", dryer: "Dryers", other: "Other machines" };
    const blocks = [];
    for (const key of [...order, "other"]) {
      const group = groups.get(key);
      if (!group || !group.length) continue;
      blocks.push(`<div class="group-title">${label[key]} <span class="group-count">${group.length}</span></div>
        <div class="grid">${group.map((m) => this._renderMachine(venue, m)).join("")}</div>`);
    }
    return blocks.join("");
  }

  /**
   * In "running now" mode the account's own runs come first and everything else
   * running in the room is listed separately, so a neighbour's wash is never
   * mistaken for yours.
   */
  _renderRunningSections(venue, machines, all) {
    // Only the account's own runs belong in the running summary; a neighbour's
    // wash is visible behind "All machines", not on the home screen.
    const mine = machines.filter((m) => m.mine);
    const runningTotal = all.filter((m) => m.state === "running").length;
    if (mine.length) {
      return `<div class="group-title">Your runs <span class="group-count">${mine.length}</span></div>
        <div class="grid">${mine.map((m) => this._renderMachine(venue, m)).join("")}</div>`;
    }
    return `<div class="note">None of your runs are active right now${
      runningTotal ? ` — ${runningTotal} machine${runningTotal === 1 ? " is" : "s are"} running in the room` : ""
    }.</div>`;
  }

  _renderRoomAlerts(venue) {
    const active = (value) => value === "on" || value === "true" || value === true;
    const alerts = (venue.alerts || []).filter((alert) => active(alert.state));
    if (!alerts.length) return "";
    const items = alerts.map((alert) => {
      const config = this._alertConfig().find((item) => item.entity === alert.entityId) || {};
      const label = config.label || alert.attrs.friendly_name || alert.entityId;
      const icon = config.icon || alert.attrs.icon || "mdi:alert";
      return `<span class="alert" data-alert="${this._escape(alert.entityId)}">
                <ha-icon icon="${this._escape(icon)}"></ha-icon>${this._escape(label)}
              </span>`;
    });
    return `<div class="alerts">${items.join("")}</div>`;
  }

  _renderMachine(venue, machine) {
    const colour = this._stateColour(machine.state);
    const countdown = this._countdown(machine.availableAt);
    return `
      <div class="machine" data-machine-id="${this._escape(machine.id)}" data-venue-id="${this._escape(venue.id)}" data-detail="${this._escape(`${venue.id}:${machine.id}`)}" style="--machine-color:${colour}">
        <div class="machine-name">${this._escape(machine.name)}</div>
        <div class="machine-kind">${this._escape(machine.kind.replace(/_/g, " "))}</div>
        <div class="machine-state">
          <ha-icon icon="${STATE_ICON[machine.state] || STATE_ICON.unknown}"></ha-icon>
          <span>${STATE_LABEL[machine.state] || machine.state}</span>
        </div>
        ${countdown ? `<div class="countdown" data-until="${machine.availableAt}">${countdown}</div>` : ""}
        ${machine.programText
          ? `<div class="meta">${this._escape(String(machine.programText))}</div>`
          : machine.program
            ? `<div class="meta">${this._escape(String(machine.program))}</div>`
            : ""}
        ${machine.temperature ? `<div class="meta">${this._escape(String(machine.temperature))} °C</div>` : ""}
        ${
          (machine.alerts || []).length
            ? `<div class="machine-alerts">${machine.alerts
                .map(
                  (alert) =>
                    `<span class="machine-alert"><ha-icon icon="${this._escape(alert.icon || "mdi:alert")}"></ha-icon>${this._escape(alert.label)}</span>`
                )
                .join("")}</div>`
            : ""
        }
        ${machine.bookingAvailable ? `<div class="actions">
          <button class="action" data-book="${this._escape(machine.id)}" data-venue="${this._escape(venue.id)}"
            data-entry="${this._escape(venue.entryId || "")}"
            ${machine.bookable && machine.state === "available" ? "" : "disabled"}>Book</button>
        </div>` : ""}
      </div>`;
  }

  /** Find a machine by its "venue:machine" key. */
  _findMachine(key) {
    const [venueId, machineId] = String(key).split(":");
    const venue = this._venues().find((candidate) => candidate.id === venueId);
    return venue ? venue.machines.get(machineId) : undefined;
  }

  /** The panel shown when a machine tile is clicked. */
  _renderMachineDetail(machine) {
    const now = [];
    if (machine.programText) now.push(`<div class="detail-row"><span>Programme</span><b>${this._escape(String(machine.programText))}</b></div>`);
    if (machine.temperature) now.push(`<div class="detail-row"><span>Temperature</span><b>${this._escape(String(machine.temperature))} °C</b></div>`);
    const countdown = this._countdown(machine.availableAt);
    if (countdown) now.push(`<div class="detail-row"><span>${machine.state === "running" ? "Free in" : "Since"}</span><b data-until="${machine.availableAt}">${countdown}</b></div>`);
    if (machine.rawStatus) now.push(`<div class="detail-row"><span>Reported as</span><b>${this._escape(machine.rawStatus)}</b></div>`);

    const slots = machine.slots
      .slice(0, 6)
      .map((slot) => {
        const start = this._formatSlot(slot.start);
        return `<div class="detail-row"><span>${this._escape(start)}</span><b class="${slot.taken ? "taken" : "free"}">${slot.taken ? "Booked" : "Free"}</b></div>`;
      })
      .join("");

    const history = machine.history
      .slice(0, 4)
      .map((event) => `<div class="detail-row"><span>${this._escape(this._formatSlot(event.at))}</span><b>${this._escape(event.label || "finished")}</b></div>`)
      .join("");

    return `<div class="detail">
      ${now.join("") || '<div class="detail-row"><span>No further detail reported</span><b></b></div>'}
      ${slots ? `<div class="detail-title">Booked or free</div>${slots}` : ""}
      ${history ? `<div class="detail-title">Your runs</div>${history}` : ""}
    </div>`;
  }

  _formatSlot(value) {
    if (!value) return "";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    const today = new Date();
    const sameDay = date.toDateString() === today.toDateString();
    const day = sameDay ? "Today" : date.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
    const time = date.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
    return `${day} ${time}`;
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
    const select = this.shadowRoot.querySelector(".venue-select");
    if (select) {
      select.addEventListener("change", (event) => this._selectVenue(event.target.value));
    }
    this.shadowRoot.querySelectorAll("button[data-book]").forEach((button) => {
      button.addEventListener("click", () => this._book(button));
    });
    this.shadowRoot.querySelectorAll("button[data-cancel]").forEach((button) => {
      button.addEventListener("click", () => this._cancel(button));
    });
    this.shadowRoot.querySelectorAll("[data-detail]").forEach((tile) => {
      tile.addEventListener("click", (event) => {
        if (event.target.closest("button")) return;
        this._toggleDetail(tile.getAttribute("data-detail"));
      });
    });
    this.shadowRoot.querySelectorAll("[data-close-detail]").forEach((trigger) => {
      trigger.addEventListener("click", () => this._closeDetail());
    });
    const showAll = this.shadowRoot.querySelector("button[data-show-all]");
    if (showAll) {
      showAll.addEventListener("click", () => this._showAllMachines());
    }
    const toggle = this.shadowRoot.querySelector("button[data-toggle-all]");
    if (toggle) {
      toggle.addEventListener("click", () => this._toggleAllMachines());
    }
  }

  /** Open or close one machine's detail dialog. */
  _toggleDetail(key) {
    this._detail = this._detail === key ? null : key;
    this._signature = null;
    this._render();
    this._syncOverlay();
  }

  /** Close the detail dialog. */
  _closeDetail() {
    if (!this._detail) return;
    this._detail = null;
    this._signature = null;
    this._removeOverlay();
    this._render();
  }

  /** Expand the summary into the full room, or collapse it again. */
  _toggleAllMachines() {
    this._expanded = !this._expanded;
    this._signature = null;
    this._render();
  }

  _showAllMachines() {
    const target = this._config.all_machines_path || "/laundry";
    try {
      window.history.pushState(null, "", target);
      window.dispatchEvent(new Event("location-changed"));
    } catch (error) {
      window.location.href = target;
    }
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
        <label for="running">Card mode</label>
        <select id="running">
          <option value="all" ${this._config.running_only ? "" : "selected"}>Every machine</option>
          <option value="running" ${this._config.running_only ? "selected" : ""}>Running now (with an “All machines” link)</option>
        </select>
      </div>
      <div class="row">
        <label for="all-path">“All machines” link target</label>
        <input id="all-path" type="text" placeholder="/laundry" value="${this._config.all_machines_path || ""}">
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
    this.shadowRoot.querySelector("#running").addEventListener("change", (event) => {
      const next = { ...this._config };
      if (event.target.value === "running") {
        next.running_only = true;
        next.all_machines_path = this._config.all_machines_path || "/laundry";
      } else {
        delete next.running_only;
      }
      this._emit(next);
    });
    this.shadowRoot.querySelector("#all-path").addEventListener("change", (event) => {
      const next = { ...this._config };
      if (event.target.value) next.all_machines_path = event.target.value;
      else delete next.all_machines_path;
      this._emit(next);
    });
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

// A stale copy of this file (fetched once, then cached under a URL that never
// changes) has already claimed the "laundry-hub-card" name, and a custom element
// cannot be redefined — so a browser that loaded the card before can be stuck on
// that build forever. The versioned name is always free, so it is registered
// unconditionally and the dashboard uses it; the plain name stays for new
// installs and for anyone whose first load is this file.
const ELEMENT_V2 = "laundry-hub-card-v2";
if (!customElements.get(ELEMENT_V2)) {
  customElements.define(ELEMENT_V2, LaundryHubCard);
}
if (!customElements.get("laundry-hub-card")) {
  customElements.define("laundry-hub-card", LaundryHubCard);
}
if (!customElements.get("laundry-hub-card-editor")) {
  customElements.define("laundry-hub-card-editor", LaundryHubCardEditor);
}

window.customCards = window.customCards || [];
for (const type of [ELEMENT_V2, "laundry-hub-card"]) {
  if (window.customCards.some((card) => card.type === type)) continue;
  window.customCards.push({
    type,
    name: type === ELEMENT_V2 ? "Laundry Hub" : "Laundry Hub (legacy name)",
    description: "Machine board, balance and bookings for a communal laundry room.",
    preview: false,
    documentationURL: "https://github.com/nicki419/ha-laundry",
  });
}

console.info(`%c LAUNDRY-HUB-CARD %c ${CARD_VERSION} `, "background:#3b82f6;color:#fff;border-radius:3px 0 0 3px", "background:#1f2937;color:#fff;border-radius:0 3px 3px 0");
