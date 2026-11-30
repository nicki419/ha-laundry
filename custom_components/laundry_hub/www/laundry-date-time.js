/** Shared date/time formatting for the Laundry Hub cards. */
export const dateTimeSettings = (hass) => ({
  locale: hass?.locale?.language || hass?.language,
  timeZone: hass?.config?.time_zone || undefined,
  timeFormat: hass?.locale?.time_format,
});

export function laundryDateTime({ locale, timeZone, timeFormat }) {
  const localeHour12 = timeFormat === "language" || timeFormat === "system"
    ? new Intl.DateTimeFormat(timeFormat === "system" ? undefined : locale, { hour: "numeric" })
      .resolvedOptions().hour12
    : false;
  const dateFormat = (options) => new Intl.DateTimeFormat(locale, { timeZone, ...options });
  const clock = dateFormat({
    hour: "2-digit", minute: "2-digit", hourCycle: timeFormat === "12" || localeHour12 ? "h12" : "h23",
  }).format;
  const day = dateFormat({ weekday: "short", day: "numeric", month: "short" }).format;
  const month = dateFormat({ month: "long", year: "numeric" }).format;
  // These are calendar dates from the booking service, not timestamps.
  const calendarLabel = dateFormat({ year: "numeric", month: "short", day: "numeric", timeZone: "UTC" }).format;
  return { clock, day, month, calendarLabel, dayKey: calendarDayKey(timeZone) };
}

/** A stable YYYY-MM-DD for day comparisons and booking-service arguments. */
export function calendarDayKey(timeZone) {
  const format = new Intl.DateTimeFormat("en", {
    calendar: "gregory", numberingSystem: "latn", timeZone,
    year: "numeric", month: "2-digit", day: "2-digit",
  });
  return (value) => {
    const parts = format.formatToParts(value);
    return ["year", "month", "day"].map((type) => parts.find((part) => part.type === type).value).join("-");
  };
}
