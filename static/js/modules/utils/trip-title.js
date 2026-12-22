import { sanitizeLocation } from "./formatting.js";

/** The part of an address worth a headline: its first line. */
export function placeName(location) {
  const name = sanitizeLocation(location).split(",")[0].trim();
  return name === "Unknown" ? null : name;
}

/** Where a trip went, in the words someone would use for it. */
export function tripTitle({ startLocation, destination }) {
  const [from, to] = [placeName(startLocation), placeName(destination)];
  if (from && to) {
    return from === to ? `Round trip from ${from}` : `${from} to ${to}`;
  }
  if (to) return `Trip to ${to}`;
  return from ? `Trip from ${from}` : "Trip";
}
