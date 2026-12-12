import assert from "node:assert/strict";
import test from "node:test";

import {
  aggregateByView,
  comparisonText,
  defaultView,
} from "../static/js/modules/insights/charts.js";
import {
  calculateDaysDiff,
  calculatePreviousRange,
  placeLabel,
} from "../static/js/modules/insights/formatters.js";
import { formatShortDate } from "../static/js/modules/insights/story-sections.js";
import { formatTripDateTime, tripRow } from "../static/js/modules/insights/modal.js";

test("trip modal respects canonical numeric timezone offsets", () => {
  assert.equal(
    formatTripDateTime("2026-09-08T02:00:00Z", "-0600"),
    "Sep 7, 2026, 8:00 PM"
  );
});

test("record calendar dates do not shift to the previous day", () => {
  assert.equal(formatShortDate("2026-09-08"), "Sep 8, 2026");
});

test("previous insight range uses calendar dates without local timezone shifts", () => {
  assert.equal(calculateDaysDiff("2026-01-01", "2026-01-31"), 31);
  assert.deepEqual(calculatePreviousRange("2026-01-01", 31), {
    start: "2025-12-01",
    end: "2025-12-31",
  });
});

test("chart fills calendar gaps and clips drilldowns to the selected range", () => {
  const range = { start: "2026-08-04", end: "2026-08-06" };
  const data = [{ date: "2026-08-05", distance: "5", count: 1 }];
  const daily = aggregateByView(data, "daily", range);
  assert.equal(daily.length, 3);
  assert.deepEqual(
    daily.map((day) => day.distance),
    [0, 5, 0]
  );
  const weekly = aggregateByView(data, "weekly", range);
  assert.equal(weekly[0].start, range.start);
  assert.equal(weekly[0].end, range.end);
});

test("insight chart buckets preserve API calendar dates and Monday weeks", () => {
  const daily = aggregateByView(
    [{ date: "2026-07-01", distance: 5, count: 1 }],
    "daily"
  );
  const weekly = aggregateByView(
    [{ date: "2026-07-27", distance: 5, count: 1 }],
    "weekly"
  );
  const monthly = aggregateByView(
    [{ date: "2026-07-01", distance: 5, count: 1 }],
    "monthly"
  );

  assert.equal(daily[0].label, "Jul 1");
  assert.deepEqual(
    { start: weekly[0].start, end: weekly[0].end },
    { start: "2026-07-27", end: "2026-08-02" }
  );
  assert.equal(monthly[0].label, "Jul 2026");
  assert.deepEqual(
    { start: monthly[0].start, end: monthly[0].end },
    { start: "2026-07-01", end: "2026-07-31" }
  );
});

test("compare the last two full weeks even when today ends the selected range", () => {
  const weeks = aggregateByView(
    [
      { date: "2026-09-10", count: 1, distance: 20 },
      { date: "2026-09-18", count: 2, distance: 30 },
      { date: "2026-09-21", count: 9, distance: 500 },
    ],
    "weekly",
    { start: "2026-09-01", end: "2026-09-21", asOf: "2026-09-21" }
  );
  assert.match(comparisonText(weeks, "distance"), /10.0 more miles/);
  assert.match(comparisonText(weeks, "count"), /1 more trip/);
  assert.doesNotMatch(comparisonText(weeks, "distance"), /500|21,/);
  assert.equal(comparisonText(weeks.slice(0, 2), "distance"), "");
  assert.equal(defaultView(7), "daily");
  assert.equal(defaultView(90), "weekly");
  assert.equal(defaultView(365), "monthly");
});

test("unrounded daily mileage survives grouping, with zero baselines handled separately", () => {
  const weeks = aggregateByView(
    [{ date: "2026-09-14", count: 1, distance: 3.14567 }],
    "weekly",
    { start: "2026-09-07", end: "2026-09-20" }
  );
  assert.equal(weeks[1].distance, 3.14567);
  assert.equal(weeks[1].distanceDeltaPct, null);
  assert.match(comparisonText(weeks, "distance"), /3.1 more miles/);
});

test("trip rows link to the actual trip, escape labels and distinguish missing distance from zero", () => {
  const trip = {
    transactionId: "one/two",
    destination: "<script>",
    distance: 0,
    startTime: "2026-09-08T02:00:00Z",
    startTimeZone: "-0600",
  };
  const row = tripRow(trip, "trips");
  assert.match(row, /href="\/trips\/one%2Ftwo"/);
  assert.match(row, /0.0 mi/);
  assert.match(row, /Sep 7/);
  assert.doesNotMatch(row, /<script>/);
  assert.match(tripRow({ ...trip, distance: null }, "trips"), /Distance unavailable/);
});

test("a missing distance leaves trip comparisons intact but suppresses mileage deltas", () => {
  const weeks = aggregateByView(
    [
      { date: "2026-09-07", count: 2, distance: 8, distance_count: 2 },
      { date: "2026-09-14", count: 3, distance: 0, distance_count: 0 },
    ],
    "weekly",
    { start: "2026-09-07", end: "2026-09-20" }
  );
  assert.equal(weeks[1].missing, 3);
  assert.equal(weeks[1].distanceDelta, null);
  assert.equal(weeks[1].distanceDeltaPct, null);
  assert.equal(comparisonText(weeks, "distance"), "");
  assert.match(comparisonText(weeks, "count"), /1 more trip/);
});

test("address summaries retain locality and do not shorten custom names", () => {
  assert.equal(
    placeLabel("Main St, Town, Farms County, 11111, United States"),
    "Main St, Town"
  );
  assert.equal(
    placeLabel("Airport Rd, Farms County, 11111, United States"),
    "Airport Rd, Farms County"
  );
  assert.equal(placeLabel("Market, deli and grocery"), "Market, deli and grocery");
  assert.equal(placeLabel(null), null);
});
