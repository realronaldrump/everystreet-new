/**
 * Price per gallon and miles per gallon, one small chart each, drawn over the
 * same dates so a dear month can be read against a thirsty one.
 */

import { readToken } from "../../core/theme-tokens.js";

const DAY = 86400000;
const shortDate = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric" });
const monthOnly = new Intl.DateTimeFormat("en-US", { month: "short" });
const monthYear = new Intl.DateTimeFormat("en-US", { month: "short", year: "numeric" });
const dollars = (value) => `$${value.toFixed(2)}`;

let charts = [];

export function destroyFuelCharts() {
  for (const chart of charts) {
    chart.destroy();
  }
  charts = [];
}

/** Fill-ups oldest first, as `{x, y}` points of one measure. */
export function fuelSeries(fillups, measure) {
  return fillups
    .filter((fillup) => fillup.fillup_time && Number(fillup[measure]) > 0)
    .map((fillup) => ({
      x: new Date(fillup.fillup_time).getTime(),
      y: Number(fillup[measure]),
    }))
    .sort((a, b) => a.x - b.x);
}

/** The latest price against the range already paid. */
export function describePrices(prices) {
  const last = prices.at(-1);
  const low = prices.reduce((best, point) => (point.y < best.y ? point : best));
  const high = prices.reduce((best, point) => (point.y > best.y ? point : best));
  if (low.y === high.y) {
    return `Every fill-up cost ${dollars(last.y)} a gallon.`;
  }
  return (
    `The last fill-up cost ${dollars(last.y)} a gallon. ` +
    `Prices have run from ${dollars(low.y)} in ${monthYear.format(low.x)} ` +
    `to ${dollars(high.y)} in ${monthYear.format(high.x)}.`
  );
}

/** The first of each month in the span, thinned to what the width can hold. */
export function monthTicks(from, to, limit) {
  const months = [];
  const start = new Date(from);
  for (let month = 1; ; month += 1) {
    const value = new Date(start.getFullYear(), start.getMonth() + month, 1).getTime();
    if (value > to) break;
    months.push({ value });
  }
  const step = Math.ceil(months.length / limit);
  return months.filter((_, index) => index % step === 0);
}

function draw(canvas, points, { from, to, format, label }) {
  const text = readToken("--text-secondary");
  const line = readToken("--manual-navy");
  const latest = readToken("--manual-rust");
  canvas.setAttribute(
    "aria-label",
    `${label}: ${points
      .map((point) => `${shortDate.format(point.x)} ${format(point.y)}`)
      .join(", ")}`
  );
  return new Chart(canvas, {
    type: "line",
    data: {
      datasets: [
        {
          label,
          data: points,
          clip: false,
          borderColor: line,
          pointRadius: 4,
          pointHoverRadius: 6,
          pointHitRadius: 16,
          pointBackgroundColor: points.map((_, index) =>
            index === points.length - 1 ? latest : line
          ),
          pointBorderColor: readToken("--manual-paper"),
          pointBorderWidth: 2,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      // Room for the newest marker, which sits at the end of the span.
      layout: { padding: { right: 6 } },
      animation: false,
      interaction: { mode: "nearest", axis: "x", intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: {
          displayColors: false,
          callbacks: {
            title: ([item]) => shortDate.format(item.parsed.x),
            label: ({ parsed }) => format(parsed.y),
          },
        },
      },
      scales: {
        x: {
          type: "linear",
          min: from,
          max: to,
          grid: { display: false },
          afterBuildTicks: (axis) => {
            axis.ticks = monthTicks(from, to, 6);
          },
          ticks: {
            color: text,
            autoSkip: false,
            maxRotation: 0,
            callback: (value) => monthOnly.format(value),
          },
        },
        y: {
          grace: "15%",
          ticks: { color: text, maxTicksLimit: 4, callback: (value) => format(value) },
        },
      },
    },
  });
}

/** Draw both charts, or hide the section until there are two prices to join. */
export function renderFuelCharts(fillups) {
  const section = document.getElementById("fuel-history");
  destroyFuelCharts();
  const prices = fuelSeries(fillups, "price_per_gallon");
  const mileage = fuelSeries(fillups, "calculated_mpg");
  section.hidden = prices.length < 2;
  if (section.hidden) {
    return;
  }
  document.getElementById("fuel-history-note").textContent = describePrices(prices);
  const span = { from: prices[0].x - 3 * DAY, to: prices.at(-1).x + 3 * DAY };
  charts.push(
    draw(document.getElementById("fuel-price-chart"), prices, {
      ...span,
      format: dollars,
      label: "Price per gallon",
    })
  );
  const mileageFigure = document.getElementById("fuel-mpg-figure");
  mileageFigure.hidden = mileage.length < 2;
  if (!mileageFigure.hidden) {
    charts.push(
      draw(document.getElementById("fuel-mpg-chart"), mileage, {
        ...span,
        format: (value) => value.toFixed(1),
        label: "Miles per gallon",
      })
    );
  }
}
