import { escapeHtml } from "../utils.js";
import {
  amount,
  dateLabel,
  decimal,
  formatDuration,
  hourWindow,
  miles,
  placeLabel,
  tripLink,
} from "./formatters.js";

function link(kind, text) {
  return `<button type="button" class="recap-link" data-drilldown="${kind}">${escapeHtml(text)}</button>`;
}

export function renderRecap(insights, snapshot, range) {
  const {
    total_trips: count,
    distance_count: measured,
    duration_count: timed,
  } = insights;
  const { activeDays, spanDays } = snapshot.consistency;
  const distance = miles(insights.total_distance).replace(/ mi$/, "");
  const title = document.getElementById("recap-title");
  title.innerHTML = measured
    ? link("distance", distance) +
      ` <em>${insights.total_distance === 1 ? "mile" : "miles"}</em>`
    : escapeHtml(amount(count, "trip"));
  title
    .querySelector("button")
    ?.setAttribute("aria-label", `${distance} miles, see trips by distance`);
  document.getElementById("insights-range").textContent = dateLabel(
    range.start,
    range.end,
    true
  );
  const days =
    spanDays > 1
      ? ` on ${activeDays === spanDays ? "all " : ""}${amount(activeDays, "day")}`
      : "";
  const time = timed
    ? ` and spent ${link(
        "duration",
        formatDuration(insights.total_duration_seconds).replace(/^\d+/, (hours) =>
          decimal(hours, 0)
        )
      )} on the road`
    : "";
  document.getElementById("recap-sentence").innerHTML =
    `You took ${link("trips", amount(count, "trip"))}${days}${time}.`;
  const coverage = [];
  if (range.imei) coverage.push("Selected vehicle only");
  if (measured < count)
    coverage.push(`Distance recorded for ${measured} of ${count} trips`);
  if (timed < count) coverage.push(`Time recorded for ${timed} of ${count} trips`);
  if (insights.utc_fallback_count)
    coverage.push(
      `UTC used for ${amount(insights.utc_fallback_count, "trip")} without a local time zone`
    );
  const note = document.getElementById("recap-coverage");
  note.hidden = !coverage.length;
  note.textContent = coverage.join(" · ");
  document.getElementById("sample-note").textContent =
    `${amount(count, "saved trip")}${range.imei ? " · Selected vehicle" : ""}`;
  document.getElementById("method-coverage").textContent =
    `Of ${amount(count, "trip")}, ${measured} had a distance, ${timed} had a valid duration and ${insights.reported_fuel_count} had a positive fuel reading. Missing measurements are left out of the corresponding totals.${measured > 1 ? " The median trip was " + miles(insights.median_distance) + " and the average was " + miles(insights.total_distance / measured) + "." : ""}`;
}

// Each observation opens precisely the trips that support it.
export function observations(insights, snapshot) {
  const { consistency, timeSignature, fuelLens } = snapshot;
  const {
    total_trips: count,
    distance_count: measured,
    short_trip_count: short,
    short_trip_miles: cutoff,
  } = insights;
  const notes = [];
  const longest = insights.records?.longest_trip;
  if (longest && count > 1) {
    const route = [longest.origin, longest.destination]
      .filter(Boolean)
      .map(placeLabel)
      .join(" → ");
    const when = consistency.spanDays > 1 ? dateLabel(longest.recorded_at) : "";
    notes.push({
      icon: "route",
      href: tripLink(longest.transactionId),
      title: `Your longest drive was ${miles(longest.distance)}`,
      detail: [route, when].filter(Boolean).join(" · ") || "Open this drive",
    });
  }
  if (measured > 1 && short > 0 && short < measured) {
    const share = (100 * insights.short_distance) / insights.total_distance;
    const shareLabel =
      share > 0 && share < 1
        ? "less than 1%"
        : share > 99 && share < 100
          ? "more than 99%"
          : `${Math.round(share)}%`;
    notes.push({
      icon: "road",
      kind: "short",
      title: `${decimal(short, 0)} of ${decimal(measured, 0)} ${measured === count ? "trips" : "measured trips"} ${short === 1 ? "was" : "were"} under ${cutoff} miles`,
      detail: `${short === 1 ? "That trip totaled" : "They added up to"} ${miles(insights.short_distance)}, ${shareLabel} of your recorded miles.`,
    });
  } else if (measured > 1) {
    notes.push({
      icon: "road",
      kind: "distance",
      title: `The median drive was ${miles(insights.median_distance)}`,
      detail: `Across ${amount(measured, "trip")}, the average was ${miles(insights.total_distance / measured)}.`,
    });
  }
  const [peak] = timeSignature.peakHours;
  if (
    consistency.activeDays > 1 &&
    timeSignature.peakHours.length === 1 &&
    timeSignature.hourly[peak] > 1
  ) {
    notes.push({
      icon: "clock",
      hour: peak,
      title: `${hourWindow(peak)} was your busiest hour`,
      detail: `${decimal(timeSignature.hourly[peak], 0)} of ${amount(timeSignature.totalTrips, "trip")} started in that hour.`,
    });
  }
  if (fuelLens.mpg != null) {
    notes.push({
      icon: "gas-pump",
      kind: "mpg",
      title: `${decimal(fuelLens.mpg)} MPG from fuel readings`,
      detail: `${miles(fuelLens.totalDistance)} on ${decimal(fuelLens.totalFuel, 2)} gal across ${fuelLens.totalTrips === count ? (count === 1 ? "one trip" : "all " + amount(count, "trip")) : decimal(fuelLens.totalTrips, 0) + " of " + amount(count, "trip")}.`,
    });
  }
  if (insights.reported_fuel_count > fuelLens.totalTrips) {
    notes.push({
      icon: "gas-pump",
      kind: "fuel",
      title: `${decimal(insights.total_fuel_consumed, 2)} gal reported in total`,
      detail: `${amount(insights.reported_fuel_count - fuelLens.totalTrips, "fuel reading")} without distance excluded from MPG.`,
    });
  }
  if (!insights.reported_fuel_count) {
    notes.push({
      icon: "gas-pump",
      title: "No fuel estimate",
      detail: "The device reported no positive fuel readings for these trips.",
    });
  }
  return notes;
}

export function renderObservations(insights, snapshot) {
  document.getElementById("insight-scenes").innerHTML = observations(insights, snapshot)
    .map((note) => {
      const tag = note.href ? "a" : note.kind || note.hour != null ? "button" : "div";
      const attrs = note.href
        ? `href="${note.href}"`
        : note.kind
          ? `type="button" data-drilldown="${note.kind}"`
          : note.hour != null
            ? `type="button" data-hour="${note.hour}"`
            : "";
      return `<${tag} class="recap-observation" ${attrs}>
      <i class="fas fa-${note.icon}" aria-hidden="true"></i>
      <span><strong>${escapeHtml(note.title)}</strong><span>${escapeHtml(note.detail)}</span></span>
      ${tag !== "div" ? '<i class="fas fa-chevron-right" aria-hidden="true"></i>' : ""}
    </${tag}>`;
    })
    .join("");
}
