import { escapeHtml, formatTripTime } from "../utils.js";
import {
  amount,
  dateLabel,
  decimal,
  formatDuration,
  hourWindow,
  miles,
  placeLabel,
  tripLink,
  weekdays,
} from "./formatters.js";
import { loadAndShowTripsForDrilldown } from "./modal.js";

export function formatShortDate(value) {
  return dateLabel(value);
}

function renderLog(insights) {
  const trips = insights.day_log;
  document.getElementById("day-log").innerHTML = trips
    .map((trip) => {
      const start = formatTripTime(trip.startTime, trip.startTimeZone || "UTC", {
        hour: "numeric",
        minute: "2-digit",
      });
      return `<li><a class="recap-leg" href="${tripLink(trip.transactionId)}">
      <span class="leg-time">${escapeHtml(start)}</span>
      <span class="leg-route"><strong title="${escapeHtml(trip.destination)}">${escapeHtml(placeLabel(trip.destination) || "Unknown stop")}</strong>
      <small title="${escapeHtml(trip.origin)}">From ${escapeHtml(placeLabel(trip.origin) || "an unknown start")}</small></span>
      <span class="leg-length">${escapeHtml(miles(trip.distance))}<small>${trip.duration_seconds ? formatDuration(trip.duration_seconds) : "Time unavailable"}</small></span>
    </a></li>`;
    })
    .join("");
  const more = document.getElementById("day-more");
  more.hidden = trips.length >= insights.total_trips;
  more.textContent = `First ${trips.length} shown · View all ${insights.total_trips} trips`;
}

function renderPlaces(
  { destinations, uniquePlaces, totalTrips, totalDestinationVisits, repeated },
  consistency
) {
  const host = document.getElementById("places-orbit");
  const search = document.getElementById("places-search");
  const more = document.getElementById("places-more");
  const summary = document.getElementById("places-summary");
  const repeatText =
    consistency.activeDays > 1 && repeated
      ? ` You returned to ${repeated} on different days.`
      : "";
  const unlabeled = totalTrips - totalDestinationVisits;
  summary.textContent = uniquePlaces
    ? `${totalTrips === 1 ? "Your trip ended at one named destination" : "Your trips ended at " + amount(uniquePlaces, "named destination")}.${repeatText}${unlabeled ? " " + amount(unlabeled, "trip") + " had no label." : ""}`
    : "These trips have no destination labels yet.";
  search.hidden = uniquePlaces <= 5;
  search.value = "";
  const labels = destinations.map((p) => placeLabel(p.location));
  const ambiguous = new Set();
  const seen = new Set();
  for (const label of labels) {
    if (seen.has(label)) ambiguous.add(label);
    seen.add(label);
  }
  let limit = 5;
  let canExpand = false;
  function show() {
    const query = search.value.trim().toLocaleLowerCase();
    const matching = destinations.filter((place) =>
      place.location.toLocaleLowerCase().includes(query)
    );
    canExpand = limit < matching.length;
    more.hidden = matching.length <= 5;
    more.textContent =
      limit >= matching.length
        ? "Show fewer"
        : `Show ${Math.min(10, matching.length - limit)} more of ${matching.length}`;
    host.innerHTML =
      matching
        .slice(0, limit)
        .map((place) => {
          const index = destinations.indexOf(place);
          const name = ambiguous.has(labels[index]) ? place.location : labels[index];
          const share = (100 * place.visits) / totalTrips;
          const shareText = share < 0.05 ? "&lt;0.1" : decimal(share);
          const days =
            consistency.spanDays > 1 ? ` on ${amount(place.visit_days, "day")}` : "";
          const known =
            place.distance_count === place.visits
              ? ""
              : ` with distance recorded for ${place.distance_count} of ${place.visits}`;
          return `<details class="recap-place">
        <summary>
          <span class="place-number">${index + 1}</span>
          <span class="place-name">${escapeHtml(name)}</span>
          <span class="place-bar" aria-hidden="true"><span style="width:${share}%"></span></span>
          <span>${amount(place.visits, "trip")}</span>
        </summary>
        <div class="place-body">
          ${name === place.location ? "" : `<p>${escapeHtml(place.location)}</p>`}
          <p>${shareText}% of all trips ended here${days}. ${place.distance_count ? escapeHtml(miles(place.distance)) + " on arriving trips" + known + "." : "Distance unavailable."}
            ${days ? "Latest trip on " + formatShortDate(place.last_start_date) + "." : ""}</p>
          <button type="button" class="recap-link" data-place-index="${index}">View ${amount(place.visits, "trip")} here</button>
        </div></details>`;
        })
        .join("") || (query ? '<p role="status">No matching destinations.</p>' : "");
  }
  search.oninput = () => {
    limit = 5;
    show();
  };
  more.onclick = () => {
    const previousSize = host.children.length;
    limit = canExpand ? limit + 10 : 5;
    show();
    if (limit > 5) host.children[previousSize]?.querySelector("summary")?.focus();
    else host.querySelector("summary")?.focus();
  };
  host.onclick = (event) => {
    const button = event.target.closest("[data-place-index]");
    if (!button) return;
    const { location } = destinations[Number(button.dataset.placeIndex)];
    void loadAndShowTripsForDrilldown("trips", {
      destination: location,
      title: `Trips to ${location}`,
    });
  };
  show();
}

function renderRecords(insights, singleDay) {
  const records = insights.records;
  const rows = [];
  function trip(record, title, value) {
    if (!record) return;
    const route = [record.origin, record.destination]
      .filter(Boolean)
      .map(placeLabel)
      .join(" → ");
    rows.push(`<a class="recap-record" href="${tripLink(record.transactionId)}">
      <span>${title}<small>${escapeHtml([formatShortDate(record.recorded_at), route].filter(Boolean).join(" · "))}</small></span>
      <strong>${escapeHtml(value)}</strong></a>`);
  }
  function day(record, title, value) {
    if (singleDay || !record) return;
    rows.push(`<button class="recap-record" type="button" data-start="${record.date}" data-end="${record.date}">
      <span>${title}<small>${formatShortDate(record.date)}</small></span><strong>${escapeHtml(value)}</strong></button>`);
  }
  trip(records.longest_trip, "Longest distance", miles(records.longest_trip?.distance));
  trip(
    records.longest_duration,
    "Longest trip time",
    formatDuration(records.longest_duration?.duration_seconds)
  );
  day(
    records.max_day_distance,
    "Most miles in a day",
    miles(records.max_day_distance?.distance)
  );
  day(
    records.max_day_duration,
    "Most time in a day",
    formatDuration(records.max_day_duration?.duration_seconds)
  );
  day(
    records.max_day_trips,
    "Most trips in a day",
    amount(records.max_day_trips?.trips ?? 0, "trip")
  );
  document.getElementById("recap-records").hidden =
    !rows.length || insights.total_trips === 1;
  document.getElementById("records-timeline").innerHTML = rows.join("");
}

export function renderAllStorySections(insights, snapshot) {
  const { consistency, exploration, timeSignature } = snapshot;
  const singleDay = consistency.spanDays === 1;
  document.getElementById("recap-timeline").hidden = !singleDay;
  document.getElementById("recap-trends").hidden = singleDay;
  document.getElementById("recap-hours").hidden = singleDay;
  if (singleDay) renderLog(insights);
  const { peakDays, weekday, peakHours } = timeSignature;
  let rhythm = "Trip starts by weekday and hour";
  if (
    consistency.spanDays >= 7 &&
    consistency.activeDays > 1 &&
    peakDays.length === 1
  ) {
    rhythm = `${weekdays[peakDays[0]]} had the most starts · ${amount(weekday[peakDays[0]], "trip")}`;
  } else if (peakHours.length === 1 && timeSignature.totalTrips > 1) {
    rhythm = `Busiest hour · ${hourWindow(peakHours[0])}`;
  }
  document.getElementById("time-signature").textContent = rhythm;
  renderPlaces(exploration, consistency);
  renderRecords(insights, singleDay);
}
