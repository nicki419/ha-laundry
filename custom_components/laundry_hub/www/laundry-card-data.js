/** Config-scoped sensor lookup and escaping for the read-only Laundry Hub cards. */
export const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[char]));

export const isPinned = ({ entity, venue, entry_id }) => Boolean(entity || venue || entry_id);
export const isBalance = (id, attrs) => attrs.device_class === "monetary" || /_balance(?:_\d+)?$/.test(id);

export function scopedSensors(hass, config) {
  const states = hass?.states || {};
  const matches = (attrs = {}) => (!config.venue || config.venue === attrs.venue_id)
    && (!config.entry_id || config.entry_id === attrs.entry_id);
  const explicit = config.entity?.startsWith("sensor.") ? states[config.entity] : undefined;
  if (!isPinned(config) || (config.entity && (!explicit || !matches(explicit.attributes)))) return [];
  const pinned = explicit?.attributes || {};
  const candidates = Object.entries(states).filter(([id, state]) => {
    if (id === config.entity) return true;
    const attrs = state.attributes || {};
    return id.startsWith("sensor.") && attrs.provider && attrs.venue_id && !attrs.machine_id
      && matches(attrs) && (!config.entity || (pinned.venue_id && pinned.venue_id === attrs.venue_id
        && pinned.entry_id === attrs.entry_id));
  });
  // An entry can expose several rooms, and two entries can expose the same venue ID.
  const scopes = new Set(candidates.map(([, { attributes: attrs }]) => JSON.stringify([attrs?.entry_id, attrs?.venue_id])));
  return scopes.size <= 1 ? candidates : [];
}

export function scopedSensor(candidates, entity, predicate) {
  const matches = candidates.filter(([id, state]) => predicate(id, state.attributes || {}));
  return matches.find(([id]) => id === entity)?.[1] || (matches.length === 1 ? matches[0][1] : undefined);
}
