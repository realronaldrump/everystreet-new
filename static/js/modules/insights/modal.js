import { escapeHtml, formatTripTime, isAbortError } from "../utils.js";
import { fetchDrilldownTrips, fetchTimePeriodTrips, rangeParams } from "./api.js";
import {
  amount,
  dateLabel,
  decimal,
  formatDuration,
  getDateRange,
  hourWindow,
  miles,
  tripLink,
  weekdays,
} from "./formatters.js";

const PAGE_SIZE = 25;
let active = null;

export function destroyTripModal() {
  active?.abort();
  active = null;
  const element = document.getElementById("tripDetailsModal");
  if (element) bootstrap.Modal.getInstance(element)?.hide();
}

export function formatTripDateTime(value, timeZone) {
  return (
    formatTripTime(value, timeZone, {
      year: "numeric",
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
      hour12: true,
    }) ?? "Time unavailable"
  );
}

export function tripRow(trip, kind) {
  const time = formatTripDateTime(trip.startTime, trip.startTimeZone || "UTC");
  const stats = [
    miles(trip.distance),
    trip.duration == null ? "Duration unavailable" : formatDuration(trip.duration),
  ];
  if (kind === "fuel" || kind === "mpg") {
    stats.unshift(`${decimal(trip.fuelConsumed, 3)} gal`);
  }
  const route = `${escapeHtml(trip.startLocation || "Unknown start")} → ${escapeHtml(trip.destination || "Unknown stop")}`;
  return `<a class="modal-trip-card" href="${tripLink(trip.transactionId)}">
    <span class="recap-note">${escapeHtml(time)}</span>
    <strong>${route}</strong>
    <span class="modal-trip-meta">${escapeHtml(stats.join(" · "))}</span>
    <i class="fas fa-chevron-right" aria-hidden="true"></i>
  </a>`;
}

async function showList(title, range, params, fetchPage) {
  active?.abort();
  const controller = new AbortController();
  const { signal } = controller;
  active = controller;
  const element = document.getElementById("tripDetailsModal");
  const subtitle = document.getElementById("tripDetailsModalCount");
  const grid = document.getElementById("modal-trips-grid");
  const more = document.getElementById("modal-more");
  const opener = document.activeElement;
  element.addEventListener("hide.bs.modal", () => controller.abort(), { once: true });
  element.addEventListener(
    "hidden.bs.modal",
    () => {
      if (active === controller) {
        active = null;
        opener?.focus({ preventScroll: true });
      }
    },
    { once: true }
  );
  document.getElementById("tripDetailsModalLabel").textContent = title;
  grid.replaceChildren();
  more.hidden = true;
  bootstrap.Modal.getOrCreateInstance(element).show();
  element.querySelector(".modal-body").scrollTop = 0;
  const dates = dateLabel(range.start, range.end);
  let offset = 0;
  async function nextPage() {
    if (signal.aborted) return;
    more.disabled = true;
    subtitle.textContent = `${dates} · Loading trips…`;
    // Ask for one extra row so exact multiples never get a phantom next page.
    params.set("offset", String(offset));
    params.set("limit", String(PAGE_SIZE + 1));
    try {
      const rows = await fetchPage(params, signal);
      if (signal.aborted) return;
      const page = rows.slice(0, PAGE_SIZE);
      const prior = grid.lastElementChild;
      grid.insertAdjacentHTML(
        "beforeend",
        page.map((trip) => tripRow(trip, params.get("kind"))).join("")
      );
      const hasMore = rows.length > PAGE_SIZE;
      offset += page.length;
      subtitle.textContent = `${dates} · ${amount(offset, "trip")}${hasMore ? " shown" : ""}`;
      if (!offset) grid.textContent = "No saved trips match this selection.";
      more.hidden = !hasMore;
      more.textContent = "Show more trips";
      prior?.nextElementSibling?.focus();
    } catch (error) {
      if (signal.aborted || isAbortError(error)) return;
      subtitle.textContent = `${dates} · Couldn’t load ${offset ? "more " : ""}trips.`;
      more.hidden = false;
      more.textContent = "Try again";
    } finally {
      if (!signal.aborted) more.disabled = false;
    }
  }
  more.onclick = nextPage;
  return nextPage();
}

export function loadAndShowTripsForTimePeriod(timeType, timeValue, day) {
  const range = getDateRange();
  const params = rangeParams(range);
  params.set("time_type", timeType);
  params.set("time_value", String(timeValue));
  if (timeType === "cell") params.set("day_value", String(day));
  let title = `Departures from ${hourWindow(timeValue)}`;
  if (timeType === "day") title = `${weekdays[timeValue]} trips`;
  if (timeType === "cell")
    title = `${weekdays[day]} departures · ${hourWindow(timeValue)}`;
  return showList(title, range, params, fetchTimePeriodTrips);
}

export function loadAndShowTripsForDrilldown(kind = "trips", opts = {}) {
  const range = { ...getDateRange(), ...opts };
  const params = rangeParams(range);
  params.set("kind", kind);
  if (opts.destination) params.set("destination", opts.destination);
  const titles = {
    trips: "All trips",
    distance: "Longest distances first",
    duration: "Longest trip times first",
    fuel: "Trips with fuel readings",
    mpg: "Trips used for MPG",
    short: "Short trips",
  };
  return showList(opts.title || titles[kind], range, params, fetchDrilldownTrips);
}
