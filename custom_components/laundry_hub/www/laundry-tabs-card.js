/* Laundry Hub: in-view tabs for independent Lovelace card stacks. */
const CARD_VERSION = "1.0.0";
const CARD_TYPES = ["laundry-tabs-card", "laundry-tabs-card-v1"];
const STYLE = `
  :host { display: block; min-width: 0; }
  ha-card { padding: 6px; margin-bottom: 12px; }
  [role=tablist] { display: flex; gap: 6px; overflow-x: auto; }
  button { flex: 1 0 auto; display: inline-flex; align-items: center; justify-content: center;
    gap: 6px; min-height: 44px; padding: 8px 12px; border: 0; border-radius: 12px;
    font: inherit; color: var(--secondary-text-color); background: transparent; cursor: pointer; }
  button[aria-selected=true] { color: var(--primary-text-color); font-weight: 600;
    background: var(--secondary-background-color, rgba(127,127,127,.16));
    box-shadow: inset 0 -2px var(--primary-color, currentColor); }
  button:focus-visible { outline: 2px solid var(--primary-color, currentColor); outline-offset: -2px; }
  ha-icon { --mdc-icon-size: 18px; }
  [role=tabpanel] { display: grid; grid-template-columns: minmax(0, 1fr); gap: 12px; }
  .card-error { padding: 12px; color: var(--error-color, #db4437); }
`;

class LaundryTabsCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._slots = [];
  }

  static getStubConfig() { return { tabs: [{ name: "Laundry", cards: [] }] }; }

  setConfig(config) {
    const tabs = config?.tabs;
    if (!Array.isArray(tabs) || !tabs.length || tabs.some((tab) =>
      typeof tab?.name !== "string" || !tab.name.trim() || !Array.isArray(tab.cards) ||
      tab.cards.some((card) => typeof card?.type !== "string" || !card.type.trim())) ||
      new Set(tabs.map((tab) => tab.name)).size !== tabs.length) {
      throw new Error("Configure tabs with unique names and a cards list for each tab.");
    }
    this._config = config;
    this._storageKey = `laundry-tabs:${window.location.pathname}:${config.storage_key || config.title || JSON.stringify(tabs.map((tab) => tab.name))}`;
    let remembered;
    try { remembered = window.localStorage.getItem(this._storageKey); } catch { /* Optional. */ }
    const selected = this._tabIndex(remembered);
    this._active = selected >= 0 ? selected : Math.max(0, this._tabIndex(config.default_tab));
    if (this._connected) this._render();
  }

  _tabIndex(value) {
    const tabs = this._config.tabs;
    if (Number.isInteger(value)) return value >= 0 && value < tabs.length ? value : -1;
    return tabs.findIndex((tab) => tab.name === value);
  }

  connectedCallback() {
    this._connected = true;
    if (this._config) this._render();
  }

  disconnectedCallback() {
    this._connected = false;
    this._clearCards();
    this.shadowRoot.replaceChildren();
    this._buttons = [];
    this._panel = null;
  }

  set hass(hass) {
    this._hass = hass;
    for (const { child } of this._slots) if (child) child.hass = hass;
  }

  getCardSize() {
    return 1 + this._slots.reduce((size, { child }) => size + (child?.getCardSize?.() || 1), 0);
  }

  _render() {
    this._clearCards();
    const style = document.createElement("style");
    style.textContent = STYLE;
    const header = document.createElement("ha-card");
    header.setAttribute("data-version", CARD_VERSION);
    const bar = document.createElement("div");
    bar.setAttribute("role", "tablist");
    bar.setAttribute("aria-label", this._config.title || "Laundry rooms");
    header.append(bar);
    this._panel = document.createElement("div");
    this._panel.setAttribute("role", "tabpanel");
    this._panel.id = "laundry-tab-panel";
    this._buttons = this._config.tabs.map(({ name, icon }, index) => {
      const button = document.createElement("button");
      button.type = "button";
      button.id = `laundry-tab-${index}`;
      button.setAttribute("role", "tab");
      button.setAttribute("aria-controls", this._panel.id);
      button.textContent = name;
      if (icon) {
        const image = document.createElement("ha-icon");
        image.setAttribute("icon", icon);
        image.setAttribute("aria-hidden", "true");
        button.append(image);
      }
      button.onclick = () => this._select(index);
      button.onkeydown = (event) => this._onKey(event, index);
      bar.append(button);
      return button;
    });
    this.shadowRoot.replaceChildren(style, header, this._panel);
    this._showActive();
  }

  _onKey(event, index) {
    const count = this._buttons.length;
    const next = { ArrowLeft: (index + count - 1) % count, ArrowRight: (index + 1) % count,
      Home: 0, End: count - 1 }[event.key];
    if (!Number.isInteger(next)) return;
    event.preventDefault();
    this._select(next);
    this._buttons[next].focus();
  }

  _select(index) {
    if (index === this._active) return;
    this._active = index;
    try { window.localStorage.setItem(this._storageKey, this._config.tabs[index].name); } catch { /* Optional. */ }
    this._showActive();
  }

  _clearCards() {
    for (const slot of this._slots) {
      slot.cancelled = true;
      if (slot.timer !== undefined) window.clearTimeout(slot.timer);
      slot.node.replaceChildren();
    }
    this._slots = [];
    this._panel?.replaceChildren();
  }

  _showActive() {
    this._buttons.forEach((button, index) => {
      const selected = index === this._active;
      button.setAttribute("aria-selected", selected);
      button.tabIndex = selected ? 0 : -1;
    });
    this._panel.setAttribute("aria-labelledby", this._buttons[this._active].id);
    this._clearCards();
    this._slots = this._config.tabs[this._active].cards.map((config) => {
      const node = document.createElement("div");
      this._panel.append(node);
      const slot = { node };
      this._mountCard(slot, config);
      return slot;
    });
  }

  _mountCard(slot, config) {
    const mount = (child) => {
      if (slot.cancelled) return;
      if (this._hass !== undefined) child.hass = this._hass;
      slot.child = child;
      slot.node.replaceChildren(child);
    };
    const error = (reason) => {
      if (slot.cancelled) return;
      const message = document.createElement("ha-card");
      message.className = "card-error";
      message.textContent = `${config.type}: ${reason.message || reason}`;
      slot.node.replaceChildren(message);
    };
    if (!config.type.startsWith("custom:")) {
      // Built-in cards may be lazy loaded by Home Assistant's own factory.
      Promise.resolve().then(() => !slot.cancelled && window.loadCardHelpers())
        .then((helpers) => { if (!slot.cancelled) mount(helpers.createCardElement(config)); }).catch(error);
      return;
    }
    const tag = config.type.slice("custom:".length);
    const check = (attempt = 0) => {
      if (customElements.get(tag)) {
        try {
          const child = document.createElement(tag);
          child.setConfig(config);
          mount(child);
        } catch (reason) { error(reason); }
      } else if (attempt < 50) {
        // Module injection can finish after Lovelace creates this tab. The
        // bounded timer is cancellable when the tab changes or unmounts.
        slot.timer = window.setTimeout(() => check(attempt + 1), 100);
      } else {
        error("Custom element is not registered.");
      }
    };
    check();
  }
}

for (const type of CARD_TYPES) {
  if (!customElements.get(type)) customElements.define(type, class extends LaundryTabsCard {});
}
window.customCards = window.customCards || [];
const pickerType = CARD_TYPES[1];
if (!window.customCards.some((entry) => entry.type === pickerType)) {
  window.customCards.push({ type: pickerType, name: "Laundry Tabs",
    description: "Group laundry cards into in-view subtabs." });
}
