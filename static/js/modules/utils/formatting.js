/**
 * Unified Formatters Module
 * Consolidated formatting utilities for dates, times, durations, distances, etc.
 *
 * This module centralizes all formatting logic that was previously duplicated
 * across multiple files (utils.js, insights/formatters.js,
 * coverage/coverage-utils.js, task-manager/formatters.js, etc.)
 *
 * @module formatters
 */


import { M_TO_FT, M_TO_MI } from "./geo-math.js";

// ============================================================================
// XSS Prevention
// ============================================================================

/**
 * Escape HTML special characters to prevent XSS attacks
 * @param {string} str - String to escape
 * @returns {string} Escaped string safe for HTML insertion
 */
export function escapeHtml(str) {
  if (str === null || str === undefined) {
    return "";
  }
  const input = typeof str === "string" ? str : String(str);
  const map = {
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#x27;",
    "/": "&#x2F;",
    "`": "&#x60;",
    "=": "&#x3D;",
  };
  return input.replace(/[&<>"'`=/]/g, (char) => map[char]);
}

// ============================================================================
// Number Formatting
// ============================================================================

/**
 * Format a number with locale-aware separators and fixed decimals
 * @param {number} num - Number to format
 * @param {number} decimals - Decimal places (default 0)
 * @returns {string} Formatted number or "--" if invalid
 */
export function formatNumber(num, decimalsOrOptions = 0) {
  if (num === null || num === undefined || Number.isNaN(num)) {
    return "--";
  }
  const options =
    typeof decimalsOrOptions === "number"
      ? {
          minimumFractionDigits: decimalsOrOptions,
          maximumFractionDigits: decimalsOrOptions,
        }
      : { ...decimalsOrOptions };
  return Number(num).toLocaleString(undefined, options);
}

/**
 * Coerce a value to a finite number, returning null for blank/invalid values.
 * @param {*} value
 * @param {Object} [options]
 * @param {boolean} [options.blankAsZero=false]
 * @returns {number|null}
 */
export function toFiniteNumber(value, { blankAsZero = false } = {}) {
  if (value === null || value === undefined || value === "") {
    return value === "" && blankAsZero ? 0 : null;
  }
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

/**
 * Format an integer with locale separators.
 * @param {*} value
 * @param {Object} [options]
 * @param {string} [options.default="--"]
 * @returns {string}
 */
export function formatInteger(value, { default: defaultValue = "--" } = {}) {
  const number = toFiniteNumber(value);
  return number === null ? defaultValue : Math.round(number).toLocaleString();
}

/**
 * Format an odometer reading with configurable suffix and zero handling.
 * @param {*} value
 * @param {Object} [options]
 * @param {string} [options.default="--"]
 * @param {number} [options.decimals=0]
 * @param {string} [options.suffix=" mi"]
 * @param {boolean} [options.allowZero=false]
 * @param {boolean} [options.blankAsZero=false]
 * @returns {string}
 */
export function formatOdometer(
  value,
  {
    default: defaultValue = "--",
    decimals = 0,
    suffix = " mi",
    allowZero = false,
    blankAsZero = false,
  } = {}
) {
  const number = toFiniteNumber(value, { blankAsZero });
  if (number === null || (!allowZero && number <= 0)) {
    return defaultValue;
  }
  const rounded =
    decimals > 0
      ? number.toLocaleString(undefined, {
          minimumFractionDigits: 0,
          maximumFractionDigits: decimals,
        })
      : Math.round(number).toLocaleString();
  return `${rounded}${suffix}`;
}

/**
 * Format a percentage value
 * @param {number} value - Value between 0-100
 * @param {number} decimals - Decimal places (default 1)
 * @returns {string} Formatted percentage string
 */
export function formatPercentage(value, decimals = 1) {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return "--";
  }
  return `${Number(value).toFixed(decimals)}%`;
}

/**
 * Format a numeric value as currency.
 * @param {number|string} value - Currency amount
 * @param {Object} [options]
 * @param {string} [options.currency="USD"]
 * @param {string} [options.default="--"]
 * @returns {string}
 */
export function formatCurrency(
  value,
  { currency = "USD", default: defaultValue = "--" } = {}
) {
  if (value === null || value === undefined) {
    return defaultValue;
  }
  if (typeof value === "string" && value.trim() === "") {
    return defaultValue;
  }
  const amount = Number(value);
  if (!Number.isFinite(amount)) {
    return defaultValue;
  }
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency,
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(amount);
}

// ============================================================================
// Distance Formatting
// ============================================================================

/**
 * Format distance in miles with unit suffix
 * @param {number} miles - Distance in miles
 * @returns {string} Formatted distance or "--" if invalid
 */
export function formatDistance(miles, options = 1) {
  const {
    decimals = 1,
    unit = "mi",
    default: defaultValue = "--",
  } = typeof options === "number" ? { decimals: options } : options;
  if (miles === null || miles === undefined) {
    return defaultValue;
  }
  const numeric = Number(miles);
  if (!Number.isFinite(numeric)) {
    return defaultValue;
  }
  return `${numeric.toFixed(decimals)} ${unit}`;
}

/**
 * Format miles with a single decimal place and "mi" suffix.
 * Canonical short-form distance formatter used across feature pages.
 * @param {number} miles - Distance in miles
 * @param {Object} [options]
 * @param {number} [options.decimals=1]
 * @param {string} [options.default="--"] - Returned when miles is invalid
 * @param {boolean} [options.allowZero=true]
 * @returns {string}
 */
export function formatMiles(
  miles,
  { decimals = 1, default: defaultValue = "--", allowZero = true } = {}
) {
  const n = Number(miles);
  if (!Number.isFinite(n) || (!allowZero && n <= 0)) {
    return defaultValue;
  }
  return `${n.toFixed(decimals)} mi`;
}

/**
 * Format speed in mph. Rounds to integer by default.
 * @param {number} value - Speed in mph
 * @param {Object} [options]
 * @param {number} [options.decimals=0]
 * @param {string} [options.default="--"]
 * @returns {string}
 */
export function formatSpeed(
  value,
  { decimals = 0, default: defaultValue = "--" } = {}
) {
  const n = Number(value);
  if (!Number.isFinite(n) || n <= 0) {
    return defaultValue;
  }
  return decimals === 0 ? `${Math.round(n)} mph` : `${n.toFixed(decimals)} mph`;
}

/**
 * Format gallons with two decimals and "gal" suffix.
 * @param {number} value - Gallons
 * @param {Object} [options]
 * @param {string} [options.default="--"]
 * @returns {string}
 */
export function formatGallons(value, { default: defaultValue = "--" } = {}) {
  const n = Number(value);
  if (!Number.isFinite(n) || n <= 0) {
    return defaultValue;
  }
  return `${n.toFixed(2)} gal`;
}

/**
 * Format a byte count using binary units (KB, MB, GB, ...).
 * @param {number} bytes
 * @param {Object} [options]
 * @param {string} [options.default="0 B"]
 * @returns {string}
 */
export function formatBytes(bytes, { default: defaultValue = "0 B" } = {}) {
  if (!Number.isFinite(bytes) || bytes <= 0) {
    return defaultValue;
  }
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let unitIndex = 0;
  while (value >= 1024 && unitIndex < units.length - 1) {
    value /= 1024;
    unitIndex += 1;
  }
  const precision = value >= 100 || unitIndex === 0 ? 0 : value >= 10 ? 1 : 2;
  return `${value.toFixed(precision)} ${units[unitIndex]}`;
}

/**
 * Convert meters to user-friendly distance units (miles or feet)
 * @param {number} meters - Distance in meters
 * @param {number} fixed - Decimal places for miles (default 2)
 * @returns {string} Formatted distance (e.g., "1.5 mi" or "500 ft")
 */
export function distanceInUserUnits(meters, fixed = 2) {
  const safeMeters = typeof meters === "number" && !Number.isNaN(meters) ? meters : 0;
  const miles = safeMeters * M_TO_MI;
  return miles < 0.1
    ? `${(safeMeters * M_TO_FT).toFixed(0)} ft`
    : `${miles.toFixed(fixed)} mi`;
}

// ============================================================================
// Duration Formatting
// ============================================================================

/**
 * Format duration from seconds to human-readable string
 * Handles various output formats based on duration length
 * @param {number} seconds - Duration in seconds
 * @returns {string} Formatted duration (e.g., "2h 30m", "45m 30s", "30s")
 */
export function formatDuration(seconds) {
  if (!seconds && seconds !== 0) {
    return "--";
  }
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = Math.floor(seconds % 60);
  if (h > 0) {
    return `${h}h ${m}m`;
  }
  if (m > 0) {
    return `${m}m ${s}s`;
  }
  return `${s}s`;
}

/**
 * Format duration from milliseconds
 * @param {number} ms - Duration in milliseconds
 * @returns {string} Formatted duration string
 */
export function formatDurationMs(ms) {
  return formatDuration(Math.floor(ms / 1000));
}

/**
 * Format duration from seconds, rounded to the nearest minute (no seconds shown).
 * Returns null for invalid/zero input.
 * @param {number} seconds
 * @returns {string|null} e.g. "2h 15m" or "3m"
 */
export function formatDurationCompact(seconds) {
  const numeric = Number(seconds);
  if (!Number.isFinite(numeric) || numeric <= 0) {
    return null;
  }
  const totalMinutes = Math.max(1, Math.round(numeric / 60));
  const hours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  if (hours > 0) {
    return minutes > 0 ? `${hours}h ${String(minutes).padStart(2, "0")}m` : `${hours}h`;
  }
  return `${minutes}m`;
}

/**
 * Format duration from decimal hours to human-readable string.
 * @param {number} hours - Decimal hours (e.g. 1.5 → "1h 30m")
 * @returns {string}
 */
export function formatDurationFromHours(hours) {
  if (!hours || hours <= 0) {
    return "--";
  }
  if (hours < 1) {
    return "Under 1 hour";
  }
  const totalMinutes = Math.round(hours * 60);
  const wholeHours = Math.floor(totalMinutes / 60);
  const minutes = totalMinutes % 60;
  if (minutes === 0) {
    return `${wholeHours} hour${wholeHours === 1 ? "" : "s"}`;
  }
  return `${wholeHours}h ${minutes}m`;
}

/**
 * Format a number with K/M suffix abbreviation.
 * @param {number} num
 * @returns {string} e.g. "1.5M", "23.4K", "456"
 */
export function formatCompactNumber(num) {
  if (!Number.isFinite(num)) {
    return "0";
  }
  if (num >= 1_000_000) {
    return `${(num / 1_000_000).toFixed(1)}M`;
  }
  if (num >= 1_000) {
    return `${(num / 1_000).toFixed(1)}K`;
  }
  return num.toString();
}

/**
 * Format seconds to HH:MM:SS format
 * @param {number} seconds - Duration in seconds
 * @returns {string} Time in HH:MM:SS format
 */
export function formatSecondsToHMS(seconds) {
  if (typeof seconds !== "number" || Number.isNaN(seconds)) {
    return "00:00:00";
  }
  const totalSeconds = Math.max(0, Math.floor(seconds));
  const h = Math.floor(totalSeconds / 3600);
  const m = Math.floor((totalSeconds % 3600) / 60);
  const s = totalSeconds % 60;

  // For durations over 24 hours, use day notation
  if (h >= 24) {
    return formatDuration(seconds);
  }

  return `${h.toString().padStart(2, "0")}:${m.toString().padStart(2, "0")}:${s.toString().padStart(2, "0")}`;
}

/**
 * Format time from decimal hours to AM/PM format
 * @param {number} hours - Decimal hours (e.g., 14.5 for 2:30 PM)
 * @returns {string} Formatted time string
 */
export function formatTimeFromHours(hours) {
  if (hours === null || hours === undefined) {
    return "--:--";
  }
  let h = Math.floor(hours);
  let m = Math.round((hours - h) * 60);
  if (m === 60) {
    h += 1;
    m = 0;
  }
  h %= 24;
  const displayHour = h % 12 === 0 ? 12 : h % 12;
  const amPm = h < 12 ? "AM" : "PM";
  return `${displayHour}:${m.toString().padStart(2, "0")} ${amPm}`;
}

/**
 * Format hour number to 12-hour format with AM/PM
 * @param {number} hour - Hour in 24-hour format (0-23)
 * @returns {string} Formatted hour (e.g., "2 PM")
 */
export function formatHourLabel(hour) {
  if (hour === 0) {
    return "12 AM";
  }
  if (hour === 12) {
    return "12 PM";
  }
  if (hour < 12) {
    return `${hour} AM`;
  }
  return `${hour - 12} PM`;
}

/**
 * Convert duration string to seconds
 * Parses strings like "2d 3h 45m 30s"
 * @param {string} duration - Duration string
 * @returns {number} Duration in seconds
 */
export function parseDurationToSeconds(duration = "") {
  if (!duration || duration === "N/A" || duration === "Unknown") {
    return 0;
  }

  let seconds = 0;
  const dayMatch = duration.match(/(\d+)\s*d/);
  const hourMatch = duration.match(/(\d+)\s*h/);
  const minuteMatch = duration.match(/(\d+)\s*m/);
  const secondMatch = duration.match(/(\d+)\s*s/);

  if (dayMatch) {
    seconds += parseInt(dayMatch[1], 10) * 86400;
  }
  if (hourMatch) {
    seconds += parseInt(hourMatch[1], 10) * 3600;
  }
  if (minuteMatch) {
    seconds += parseInt(minuteMatch[1], 10) * 60;
  }
  if (secondMatch) {
    seconds += parseInt(secondMatch[1], 10);
  }

  return seconds;
}

// ============================================================================
// Date/Time Formatting
// ============================================================================

/**
 * Format an ISO date/time string for display
 * @param {string|Date} isoString - ISO date string or Date object
 * @param {Object} [options]
 * @param {string} [options.default="--"]
 * @param {string} [options.invalid] - Returned when the date is invalid
 * @param {string|string[]|null} [options.locale="en-US"]
 * @param {Intl.DateTimeFormatOptions|null} [options.formatOptions]
 * @returns {string} Locale-formatted date/time or fallback if invalid
 */
export function formatDateTime(
  isoString,
  {
    default: defaultValue = "--",
    invalid = defaultValue,
    locale = "en-US",
    formatOptions = { hour12: true },
  } = {}
) {
  if (!isoString) {
    return defaultValue;
  }
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) {
    return invalid;
  }
  const localeArg = locale === null ? undefined : locale;
  return formatOptions === null
    ? date.toLocaleString(localeArg)
    : date.toLocaleString(localeArg, formatOptions);
}

/**
 * Format an ISO date/time string to date only (e.g. "Apr 21, 2026")
 * @param {string|Date} isoString - ISO date string or Date object
 * @returns {string} Locale-formatted date or "--" if invalid
 */
export function formatDateOnly(isoString) {
  if (!isoString) {
    return "--";
  }
  return new Date(isoString).toLocaleDateString("en-US", {
    year: "numeric",
    month: "short",
    day: "numeric",
  });
}

/**
 * Format an ISO date/time string to time only (e.g. "3:45 PM")
 * @param {string|Date} isoString - ISO date string or Date object
 * @returns {string} Locale-formatted time or "--" if invalid
 */
export function formatTimeOnly(isoString) {
  if (!isoString) {
    return "--";
  }
  return new Date(isoString).toLocaleTimeString("en-US", {
    hour: "numeric",
    minute: "2-digit",
    hour12: true,
  });
}

// ============================================================================
// Trip-Local Time
// ============================================================================

const UTC_OFFSET_ZONE = /^([+-])(\d{2}):?(\d{2})$/;
const WEEKDAY_INDEX = { Sun: 0, Mon: 1, Tue: 2, Wed: 3, Thu: 4, Fri: 5, Sat: 6 };
const resolvedTripZones = new Map();

/**
 * Resolve a trip's stored zone (an IANA name such as "America/Chicago", or a
 * UTC offset such as "-0600") to the Intl zone and shift that render it.
 * Returns null when the trip records no usable zone.
 */
function resolveTripZone(zone) {
  const text = typeof zone === "string" ? zone.trim() : "";
  if (!text) {
    return null;
  }
  if (resolvedTripZones.has(text)) {
    return resolvedTripZones.get(text);
  }
  let resolved = null;
  const offset = UTC_OFFSET_ZONE.exec(text);
  if (offset) {
    const hours = Number(offset[2]);
    const minutes = Number(offset[3]);
    if (hours <= 23 && minutes <= 59) {
      const sign = offset[1] === "-" ? -1 : 1;
      resolved = { timeZone: "UTC", shiftMs: sign * (hours * 60 + minutes) * 60000 };
    }
  } else {
    try {
      Intl.DateTimeFormat("en-US", { timeZone: text });
      resolved = { timeZone: text, shiftMs: 0 };
    } catch {
      resolved = null;
    }
  }
  resolvedTripZones.set(text, resolved);
  return resolved;
}

function toTripClock(value, zone) {
  if (value === null || value === undefined || value === "") {
    return null;
  }
  const time = (value instanceof Date ? value : new Date(value)).getTime();
  if (Number.isNaN(time)) {
    return null;
  }
  const resolved = resolveTripZone(zone);
  return resolved
    ? { date: new Date(time + resolved.shiftMs), timeZone: resolved.timeZone }
    : { date: new Date(time), timeZone: undefined };
}

/**
 * Format a trip timestamp on the clock where the trip happened, as Bouncie
 * does and as the server's trip-local date filters do. A trip with no usable
 * zone falls back to the viewer's zone. Do not request `timeZoneName`: an
 * offset zone renders through UTC.
 * @param {string|Date|number} value - Trip timestamp
 * @param {string|null|undefined} zone - The trip's stored `startTimeZone`
 * @param {Intl.DateTimeFormatOptions} [options]
 * @param {string|undefined} [locale="en-US"]
 * @returns {string|null} Formatted text, or null when the value is not a time
 */
export function formatTripTime(value, zone, options = {}, locale = "en-US") {
  const clock = toTripClock(value, zone);
  if (!clock) {
    return null;
  }
  const formatOptions = clock.timeZone
    ? { ...options, timeZone: clock.timeZone }
    : options;
  return clock.date.toLocaleString(locale, formatOptions);
}

const wallClocks = new Map();

function wallClock(timeZone) {
  if (!wallClocks.has(timeZone)) {
    wallClocks.set(
      timeZone,
      new Intl.DateTimeFormat("en-US", {
        timeZone,
        year: "numeric",
        month: "numeric",
        day: "numeric",
        hour: "numeric",
        minute: "numeric",
        second: "numeric",
        hourCycle: "h23",
      })
    );
  }
  return wallClocks.get(timeZone);
}

/**
 * A trip timestamp as milliseconds that read as the trip's own clock when
 * formatted in UTC, so trips from several zones share one calendar.
 * @param {string|Date|number} value - Trip timestamp
 * @param {string|null|undefined} zone - The trip's stored `startTimeZone`
 * @returns {number|null}
 */
export function tripWallTime(value, zone) {
  const clock = toTripClock(value, zone);
  if (!clock) {
    return null;
  }
  if (clock.timeZone === "UTC") {
    return clock.date.getTime();
  }
  const parts = {};
  for (const part of wallClock(clock.timeZone).formatToParts(clock.date)) {
    parts[part.type] = Number(part.value);
  }
  return Date.UTC(
    parts.year,
    parts.month - 1,
    parts.day,
    parts.hour,
    parts.minute,
    parts.second
  );
}

/**
 * Calendar date, hour and weekday of a trip timestamp on the trip's own clock.
 * @param {string|Date|number} value - Trip timestamp
 * @param {string|null|undefined} zone - The trip's stored `startTimeZone`
 * @returns {{dateKey: string, hour: number, weekday: number}|null}
 *   `dateKey` is YYYY-MM-DD, `hour` is 0-23, `weekday` is 0 (Sunday) to 6
 */
export function tripLocalParts(value, zone) {
  const clock = toTripClock(value, zone);
  if (!clock) {
    return null;
  }
  const parts = {};
  const formatter = new Intl.DateTimeFormat("en-US", {
    timeZone: clock.timeZone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    hourCycle: "h23",
    weekday: "short",
  });
  for (const part of formatter.formatToParts(clock.date)) {
    parts[part.type] = part.value;
  }
  return {
    dateKey: `${parts.year}-${parts.month}-${parts.day}`,
    hour: Number(parts.hour) % 24,
    weekday: WEEKDAY_INDEX[parts.weekday],
  };
}

/**
 * Format a Date object to YYYY-MM-DD string
 * @param {Date|string} date - Date to format
 * @returns {string|null} Formatted date string or null if invalid
 */
export function formatDateToString(date) {
  if (!date) {
    return null;
  }
  const d = typeof dayjs !== "undefined" ? dayjs(date) : null;
  if (d?.isValid()) {
    return d.format("YYYY-MM-DD");
  }

  // Default without dayjs
  const dateObj = date instanceof Date ? date : new Date(date);
  if (Number.isNaN(dateObj.getTime())) {
    return null;
  }
  const year = dateObj.getFullYear();
  const month = String(dateObj.getMonth() + 1).padStart(2, "0");
  const day = String(dateObj.getDate()).padStart(2, "0");
  return `${year}-${month}-${day}`;
}

/**
 * Format a date for display using Intl.DateTimeFormat
 * @param {string|Date} dateString - Date to format
 * @param {Object} options - Intl.DateTimeFormat options
 * @returns {string} Formatted date string
 */
export function formatForDisplay(dateString, options = { dateStyle: "medium" }) {
  const d = typeof dayjs !== "undefined" ? dayjs(dateString) : null;
  if (!d || !d.isValid()) {
    return dateString || "";
  }

  const formatterOptions = { ...options };
  return new Intl.DateTimeFormat("en-US", formatterOptions).format(d.toDate());
}

/**
 * Format week range from ISO week string
 * Convert "2024-W10" to "Mar 4-10, 2024"
 * @param {string} weekStr - ISO week string
 * @returns {string} Formatted week range
 */
export function formatWeekRange(weekStr) {
  if (!weekStr) {
    return "N/A";
  }

  const [year, week] = weekStr.split("-W");
  const simple = new Date(parseInt(year, 10), 0, 1 + (parseInt(week, 10) - 1) * 7);
  const dow = simple.getDay();
  const ISOweekStart = new Date(simple);
  if (dow <= 4) {
    ISOweekStart.setDate(simple.getDate() - simple.getDay() + 1);
  } else {
    ISOweekStart.setDate(simple.getDate() + 8 - simple.getDay());
  }

  const ISOweekEnd = new Date(ISOweekStart);
  ISOweekEnd.setDate(ISOweekEnd.getDate() + 6);

  const options = { month: "short", day: "numeric" };
  const startStr = ISOweekStart.toLocaleDateString("en-US", options);
  // When the week spans a month boundary, show the month on the end date too.
  const endStr =
    ISOweekStart.getMonth() === ISOweekEnd.getMonth()
      ? ISOweekEnd.getDate()
      : ISOweekEnd.toLocaleDateString("en-US", options);
  return `${startStr}-${endStr}, ${year}`;
}

/**
 * Format month string to readable format
 * Convert "2024-03" to "March 2024"
 * @param {string} monthStr - Month string in YYYY-MM format
 * @returns {string} Formatted month string
 */
export function formatMonth(monthStr) {
  if (!monthStr) {
    return "N/A";
  }

  const [year, month] = monthStr.split("-");
  const date = new Date(parseInt(year, 10), parseInt(month, 10) - 1);
  return date.toLocaleDateString("en-US", { month: "long", year: "numeric" });
}

// ============================================================================
// Relative Time Formatting
// ============================================================================

/**
 * Format relative time from a date (e.g., "2 hours ago")
 * @param {string|Date} dateInput - Date to format
 * @param {boolean} abbreviated - Use abbreviated format (2h ago vs 2 hours ago)
 * @returns {string} Relative time string
 */
export function formatTimeAgo(dateInput, abbreviated = false) {
  if (!dateInput) {
    return "Never";
  }

  const date = dateInput instanceof Date ? dateInput : new Date(dateInput);
  if (Number.isNaN(date.getTime())) {
    return "Never";
  }

  const now = new Date();
  const diffMs = now - date;
  const seconds = Math.floor(diffMs / 1000);

  if (seconds < 5) {
    return "just now";
  }

  if (abbreviated) {
    if (seconds < 60) {
      return `${seconds}s ago`;
    }
    const minutes = Math.floor(seconds / 60);
    if (minutes < 60) {
      return `${minutes}m ago`;
    }
    const hours = Math.floor(minutes / 60);
    if (hours < 24) {
      return `${hours}h ago`;
    }
    const days = Math.floor(hours / 24);
    return `${days}d ago`;
  }

  // Full format
  const minutes = Math.floor(seconds / 60);
  const hours = Math.floor(minutes / 60);
  const days = Math.floor(hours / 24);

  if (days > 7) {
    return date.toLocaleDateString();
  }
  if (days > 0) {
    return `${days} day${days > 1 ? "s" : ""} ago`;
  }
  if (hours > 0) {
    return `${hours} hour${hours > 1 ? "s" : ""} ago`;
  }
  if (minutes > 0) {
    return `${minutes} minute${minutes > 1 ? "s" : ""} ago`;
  }
  return "Just now";
}

/**
 * Format relative time in a short, compact form (e.g., "2h", "3d ago").
 * @param {string|Date} dateInput - Date to format
 * @param {Object} [options]
 * @param {string} [options.suffix] - Optional suffix (e.g., " ago")
 * @param {boolean} [options.capitalize] - Capitalize "just now"
 * @param {string} [options.default] - Default string for invalid inputs
 * @param {boolean} [options.rejectFuture] - Return default for future dates
 * @param {boolean} [options.includeRemainingMinutes] - Include minutes in hour labels
 * @param {boolean} [options.rolloverDays] - Use day/week/month labels after 24h
 * @returns {string} Relative time string
 */
export function formatRelativeTimeShort(
  dateInput,
  {
    suffix = "",
    capitalize = false,
    default: defaultValue = "",
    rejectFuture = false,
    includeRemainingMinutes = false,
    rolloverDays = true,
  } = {}
) {
  if (!dateInput) {
    return defaultValue;
  }
  const date = dateInput instanceof Date ? dateInput : new Date(dateInput);
  if (Number.isNaN(date.getTime())) {
    return defaultValue;
  }

  const now = new Date();
  const diffMs = now - date;
  if (rejectFuture && diffMs < 0) {
    return defaultValue;
  }
  const seconds = Math.max(0, Math.floor(diffMs / 1000));
  if (seconds < 60) {
    return capitalize ? "Just now" : "just now";
  }
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) {
    return `${minutes}m${suffix}`;
  }
  const hours = Math.floor(minutes / 60);
  if (!rolloverDays || hours < 24) {
    if (includeRemainingMinutes) {
      const remainingMinutes = minutes % 60;
      return remainingMinutes > 0
        ? `${hours}h ${remainingMinutes}m${suffix}`
        : `${hours}h${suffix}`;
    }
    return `${hours}h${suffix}`;
  }
  const days = Math.floor(hours / 24);
  if (days < 7) {
    return `${days}d${suffix}`;
  }
  if (days < 30) {
    return `${Math.floor(days / 7)}w${suffix}`;
  }
  return `${Math.floor(days / 30)}mo${suffix}`;
}

/**
 * Format relative time with full units (e.g., "2 hours ago").
 * @param {string|Date} dateInput - Date to format
 * @param {Object} [options]
 * @param {boolean} [options.capitalize] - Capitalize "just now"
 * @param {number} [options.maxDays] - Max day count before showing date string
 * @param {string} [options.default] - Default string for invalid inputs
 * @param {string|null} [options.yesterdayLabel] - Label for one-day-old dates
 * @param {(date: Date) => string} [options.fallbackFormatter] - Formatter after maxDays
 * @returns {string} Relative time string
 */
export function formatRelativeTimeLong(
  dateInput,
  {
    capitalize = false,
    maxDays = 7,
    default: defaultValue = "",
    yesterdayLabel = null,
    fallbackFormatter = null,
  } = {}
) {
  if (!dateInput) {
    return defaultValue;
  }
  const date = dateInput instanceof Date ? dateInput : new Date(dateInput);
  if (Number.isNaN(date.getTime())) {
    return defaultValue;
  }

  const now = new Date();
  const diffMs = now - date;
  const seconds = Math.max(0, Math.floor(diffMs / 1000));
  if (seconds < 60) {
    return capitalize ? "Just now" : "just now";
  }
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) {
    return `${minutes} minute${minutes === 1 ? "" : "s"} ago`;
  }
  const hours = Math.floor(minutes / 60);
  if (hours < 24) {
    return `${hours} hour${hours === 1 ? "" : "s"} ago`;
  }
  const days = Math.floor(hours / 24);
  if (days === 1 && yesterdayLabel) {
    return yesterdayLabel;
  }
  if (days < maxDays) {
    return `${days} day${days === 1 ? "" : "s"} ago`;
  }
  return typeof fallbackFormatter === "function"
    ? fallbackFormatter(date)
    : date.toLocaleDateString();
}

// ============================================================================
// Vehicle/Location Formatting
// ============================================================================

/**
 * Format vehicle name from vehicle object
 * @param {Object} vehicle - Vehicle object with name/make/model/vin/imei
 * @returns {string} Formatted vehicle name
 */
export function formatVehicleName(vehicle) {
  if (!vehicle) {
    return "Unknown";
  }
  if (vehicle.custom_name) {
    return vehicle.custom_name;
  }
  if (vehicle.year || vehicle.make || vehicle.model) {
    return `${vehicle.year || ""} ${vehicle.make || ""} ${vehicle.model || ""}`.trim();
  }
  return vehicle.vin ? `VIN: ${vehicle.vin}` : `IMEI: ${vehicle.imei}`;
}

/**
 * Sanitize and format a location for display
 * @param {string|Object} location - Location string or object
 * @returns {string} Sanitized location string
 */
export function sanitizeLocation(location) {
  if (!location) {
    return "Unknown";
  }
  if (typeof location === "string") {
    return location;
  }
  if (typeof location === "object") {
    return (
      location.formatted_address ||
      location.name ||
      [location.street, location.city, location.state].filter(Boolean).join(", ") ||
      "Unknown"
    );
  }
  return "Unknown";
}
