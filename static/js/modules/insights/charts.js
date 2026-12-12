import { readToken } from "../core/theme-tokens.js";
import { escapeHtml } from "../utils.js";
import {
  aggregatePeriods,
  computePeriodDeltas,
  normalizeDailyDistances,
} from "./derived-insights.js";
import {
  amount,
  dateLabel,
  decimal,
  formatHourLabel,
  hourWindow,
  miles,
  parseCalendarDate,
  weekdays,
} from "./formatters.js";

const MAX_BARS = 42;
let chart;

export function destroyCharts() {
  chart?.destroy();
  chart = null;
}

export function defaultView(days) {
  if (days <= MAX_BARS) return "daily";
  if (days <= (MAX_BARS - 1) * 7) return "weekly";
  return "monthly";
}

const shortDay = new Intl.DateTimeFormat("en-US", {
  month: "short",
  day: "numeric",
  timeZone: "UTC",
});
const shortMonth = new Intl.DateTimeFormat("en-US", {
  month: "short",
  year: "numeric",
  timeZone: "UTC",
});

export function aggregateByView(dailyData, view, range = {}) {
  if (view === "daily") {
    return normalizeDailyDistances(dailyData, range).map((day) => ({
      ...day,
      start: day.date,
      end: day.date,
      label: shortDay.format(parseCalendarDate(day.date)),
      isPartial: Boolean(range.asOf && day.date >= range.asOf),
    }));
  }
  return rowsForPeriods(
    computePeriodDeltas(aggregatePeriods(dailyData, view, range)),
    view
  );
}

function rowsForPeriods(periods, view) {
  return periods.map((period) => ({
    ...period,
    count: period.trips,
    label: (view === "weekly" ? shortDay : shortMonth).format(
      parseCalendarDate(period.start)
    ),
  }));
}

export function comparisonText(rows, measure) {
  const latest = rows.findLast(
    (row) => row.previous && (measure !== "distance" || row.distanceDelta != null)
  );
  if (!latest) return "";
  const distance = measure === "distance";
  const delta = distance ? latest.distanceDelta : latest.tripsDelta;
  const before = latest.previous;
  const magnitude = Math.abs(delta);
  const direction = delta > 0 ? "more" : "fewer";
  const change = distance
    ? `${miles(magnitude).replace(/ mi$/, "")} ${direction} ${magnitude === 1 ? "mile" : "miles"}`
    : `${decimal(magnitude, 0)} ${direction} ${magnitude === 1 ? "trip" : "trips"}`;
  const current = dateLabel(latest.start, latest.end);
  const prior = dateLabel(before.start, before.end);
  if (Math.abs(delta) < 1e-8)
    return `${current} and ${prior} had the same ${distance ? "mileage" : "trip count"}.`;
  return `You ${distance ? "drove" : "took"} ${change} during ${current} than during ${prior}.`;
}

function renderTable(rows, measure, view) {
  const host = document.getElementById("trends-data");
  const compare = view !== "daily" && rows.some((row) => row.previous);
  const distance = measure === "distance";
  const heading = compare
    ? `<th scope="col">${distance ? "Miles" : "Trips"} vs. last ${view === "weekly" ? "week" : "month"}</th>`
    : "";
  host.innerHTML = `<table><caption class="visually-hidden">Trip totals and dates in this chart</caption><thead><tr>
    <th scope="col">Dates</th><th scope="col">Miles</th><th scope="col">Trips</th>${heading}</tr></thead><tbody>
    ${rows
      .map((row) => {
        let delta = "—";
        if (row.previous && (!distance || row.distanceDelta != null)) {
          const raw = distance ? row.distanceDelta : row.tripsDelta;
          const diff = distance ? Number(raw.toFixed(1)) : raw;
          delta = (diff > 0 ? "+" : "") + (distance ? decimal(diff) : diff);
          if (distance && row.distanceDeltaPct != null)
            delta += `<small>(${decimal(row.distanceDeltaPct)}%)</small>`;
        }
        const label =
          dateLabel(row.start, row.end) + (row.isPartial ? " · Partial" : "");
        const date = row.count
          ? `<button type="button" data-start="${row.start}" data-end="${row.end}">${label}</button>`
          : label;
        return `<tr><th scope="row">${date}</th><td>${row.missing ? (row.missing === row.count ? "—" : decimal(row.distance) + "*") : decimal(row.distance)}</td><td>${row.count}</td>${compare ? `<td>${delta}</td>` : ""}</tr>`;
      })
      .join("")}</tbody></table>`;
}

function drawChart(rows, measure) {
  const canvas = document.getElementById("trendsChart");
  const distance = measure === "distance";
  const values = rows.map((row) =>
    distance && row.missing && row.missing === row.count ? null : row[measure]
  );
  const peak = Math.max(...values);
  const text = readToken("--text-secondary");
  const noun = distance ? "Miles" : "Trips";
  const dates = dateLabel(rows[0].start, rows.at(-1).end);
  canvas.setAttribute(
    "aria-label",
    `${noun} for ${dates}. See the table below for dates and trips.`
  );
  destroyCharts();
  if (typeof Chart === "undefined") {
    canvas.parentElement.hidden = true;
    document.querySelector(".recap-table").open = true;
    return;
  }
  const color = readToken("--manual-navy");
  const highlight = readToken("--manual-rust");
  chart = new Chart(canvas, {
    type: "bar",
    data: {
      labels: rows.map((row) => row.label),
      datasets: [
        {
          label: noun,
          data: values,
          backgroundColor: values.map((v) => (v === peak ? highlight : color)),
          hoverBackgroundColor: highlight,
          maxBarThickness: 44,
          categoryPercentage: 0.92,
          barPercentage: 0.86,
          borderRadius: 2,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            title: (items) => {
              const row = rows[items[0].dataIndex];
              return (
                dateLabel(row.start, row.end) + (row.isPartial ? " · Partial" : "")
              );
            },
            label: ({ dataIndex }) =>
              `${rows[dataIndex].missing && rows[dataIndex].missing === rows[dataIndex].count ? "Distance unavailable" : miles(rows[dataIndex].distance) + (rows[dataIndex].missing ? " recorded" : "")} · ${amount(rows[dataIndex].count, "trip")}`,
          },
        },
      },
      scales: {
        x: {
          grid: { display: false },
          ticks: {
            color: text,
            maxTicksLimit: canvas.parentElement.clientWidth < 480 ? 4 : 7,
            maxRotation: 0,
          },
        },
        y: {
          beginAtZero: true,
          ticks: { color: text, precision: distance ? 1 : 0, maxTicksLimit: 5 },
          grid: { color: readToken("--manual-rule-faint") },
        },
      },
      onClick: (_event, hits) => {
        const row = rows[hits[0]?.index];
        if (row?.count)
          document
            .querySelector(`#trends-data button[data-start="${row.start}"]`)
            ?.click();
      },
    },
  });
}

export function renderTrends({
  analytics,
  currentRange,
  snapshot,
  view,
  measure,
  offset,
}) {
  const all =
    view === "daily"
      ? aggregateByView(analytics.daily_distances, view, currentRange)
      : rowsForPeriods(snapshot.periods[view], view);
  const end = all.length - offset;
  const rows = all.slice(Math.max(0, end - MAX_BARS), end);
  const note = document.getElementById("trends-resolution-note");
  note.textContent = [
    rows.some((row) => row.isPartial)
      ? view === "daily"
        ? "Today is still in progress"
        : "Includes partial periods"
      : "",
    rows.some((row) => row.missing) ? "* Some distances are missing" : "",
  ]
    .filter(Boolean)
    .join(" · ");
  const nav = document.getElementById("trend-pages");
  nav.hidden = all.length <= MAX_BARS;
  nav.querySelector("[data-page=older]").disabled = end <= MAX_BARS;
  nav.querySelector("[data-page=newer]").disabled = !offset;
  nav.querySelector("span").textContent = dateLabel(rows[0].start, rows.at(-1).end);
  const distance = measure === "distance";
  const peak = Math.max(...rows.map((r) => r[measure]));
  const peaks = rows.filter((r) => r[measure] === peak);
  const top = peaks[0];
  const value = distance ? miles(peak) : amount(peak, "trip");
  const unit = { daily: "day", weekly: "week", monthly: "month" }[view];
  const comparison = comparisonText(rows, measure);
  const total = rows.reduce((sum, row) => sum + row[measure], 0);
  const share = total > 0 ? Math.round((100 * peak) / total) : 0;
  const detail =
    view === "daily" && share > 0 && share < 100
      ? ` That’s ${share}% of your ${distance ? "miles" : "trips"} across these ${amount(rows.length, "day")}.`
      : "";
  const message =
    distance && rows.some((r) => r.missing)
      ? "Mileage totals cover only the trips with a distance reading."
      : rows.length === 1
        ? `${value} from ${dateLabel(top.start, top.end)}.`
        : peak === 0
          ? distance
            ? "No miles recorded for these dates."
            : "No trips on these dates."
          : peaks.length > 1
            ? `${amount(peaks.length, unit)} tied at ${value} each.`
            : `You ${distance ? "drove the farthest" : "took the most trips"} ${top.start === top.end ? "on" : "during"} ${dateLabel(top.start, top.end)} (${value}).${detail}`;
  document.getElementById("trends-narrative").textContent = comparison || message;
  renderTable(rows, measure, view);
  drawChart(rows, measure);
}

export function pageOffset(offset, direction) {
  return Math.max(0, offset + (direction === "older" ? MAX_BARS : -MAX_BARS));
}

// Keep weekday names visible while scrolling a narrow screen. Empty hours at
// either end are omitted, but gaps between the first and last start are real.
export function renderHours(analytics, { hourly, weekday }) {
  const host = document.getElementById("timeHeatmap");
  const cells = analytics.time_heatmap;
  const max = Math.max(1, ...cells.map((c) => c.count));
  const first = hourly.findIndex(Boolean);
  const last = hourly.findLastIndex(Boolean);
  if (first < 0) {
    host.textContent = "No trip start times available.";
    return;
  }
  const hours = Array.from({ length: last - first + 1 }, (_, i) => first + i);
  const lookup = new Map(cells.map((c) => [c.day * 24 + c.hour, c.count]));
  host.innerHTML = `<table><caption class="visually-hidden">Starts by local hour. Each column covers one hour.</caption>
    <thead><tr><th scope="col">Day</th>${hours.map((h) => `<th scope="col"><button type="button" aria-label="${hourWindow(h)}, ${amount(hourly[h], "trip")}" data-hour="${h}" ${hourly[h] ? "" : "disabled"}>${formatHourLabel(h)}</button></th>`).join("")}</tr></thead>
    <tbody>${[1, 2, 3, 4, 5, 6, 0]
      .map(
        (
          day
        ) => `<tr><th scope="row"><button type="button" data-day="${day}" aria-label="${weekdays[day]}, ${amount(weekday[day], "trip")}" ${weekday[day] ? "" : "disabled"}>${weekdays[day].slice(0, 3)}</button></th>
    ${hours
      .map((h) => {
        const count = lookup.get(day * 24 + h);
        if (!count) return "<td></td>";
        const label = `${weekdays[day]} ${hourWindow(h)}, ${amount(count, "trip")}`;
        return `<td><button type="button" data-day="${day}" data-hour="${h}" aria-label="${escapeHtml(label)}" title="${escapeHtml(label)}" style="--heat:${0.12 + (0.43 * count) / max}">${count}</button></td>`;
      })
      .join("")}</tr>`
      )
      .join("")}</tbody></table>`;
}
