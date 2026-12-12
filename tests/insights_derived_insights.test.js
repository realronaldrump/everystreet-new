import assert from "node:assert/strict";
import test from "node:test";

import { observations } from "../static/js/modules/insights/metrics.js";
import {
  aggregatePeriods,
  computeConsistencyStats,
  computeExplorationStats,
  computeFuelLens,
  computeTimeSignature,
  deriveInsightsSnapshot,
} from "../static/js/modules/insights/derived-insights.js";

test("aggregatePeriods groups daily data into weekly and monthly buckets", () => {
  const daily = [
    { date: "2026-01-01", distance: 10, count: 1 },
    { date: "2026-01-02", distance: 20, count: 2 },
    { date: "2026-01-08", distance: 5, count: 1 },
    { date: "2026-02-01", distance: 30, count: 3 },
  ];

  const weekly = aggregatePeriods(daily, "weekly");
  const monthly = aggregatePeriods(daily, "monthly");

  assert.equal(weekly.length, 3);
  assert.equal(weekly[0].trips, 3);
  assert.equal(weekly[0].distance, 30);

  assert.equal(monthly.length, 2);
  assert.equal(monthly[0].trips, 4);
  assert.equal(monthly[0].distance, 35);
  assert.equal(monthly[1].trips, 3);
  assert.equal(monthly[1].distance, 30);
});

test("computeConsistencyStats summarizes active and quiet days", () => {
  const daily = [
    { date: "2026-01-01", distance: 8, count: 1 },
    { date: "2026-01-02", distance: 6, count: 1 },
    { date: "2026-01-04", distance: 9, count: 2 },
  ];

  const stats = computeConsistencyStats(daily);

  assert.equal(stats.activeDays, 3);
  assert.equal(stats.spanDays, 4);
  assert.equal(stats.quietDays, 1);
  assert.equal(stats.activeDaysRatio, 75);
});

test("computeConsistencyStats includes quiet days at both ends of the selected range", () => {
  const stats = computeConsistencyStats(
    [{ date: "2026-07-15", distance: 8, count: 1 }],
    { start: "2026-07-01", end: "2026-07-31" }
  );

  assert.equal(stats.activeDays, 1);
  assert.equal(stats.spanDays, 31);
  assert.equal(stats.quietDays, 30);
  assert.equal(stats.activeDaysRatio, 3.2);
});

test("return visits count different trip dates, with unlabeled trips left in the denominator", () => {
  const stats = computeExplorationStats(
    [
      { location: "Home", visits: 8, visit_days: 3 },
      { location: "Store", visits: 2, visit_days: 1 },
      { location: "", visits: 1, visit_days: 1 },
    ],
    11
  );
  assert.equal(stats.repeated, 1);
  assert.equal(stats.uniquePlaces, 2);
  assert.equal(stats.totalDestinationVisits, 10);
  assert.equal(stats.totalTrips, 11);
});

test("computeTimeSignature works with sparse and dense distributions", () => {
  const sparse = computeTimeSignature([], []);
  assert.equal(sparse.totalTrips, 0);
  assert.equal(sparse.hourly.length, 24);
  assert.equal(sparse.weekday.length, 7);
  assert.deepEqual(sparse.peakHours, []);
  assert.deepEqual(sparse.peakDays, []);

  const dense = computeTimeSignature(
    [
      { hour: 7, count: 2 },
      { hour: 8, count: 8 },
      { hour: 17, count: 4 },
      { hour: 18, count: 10 },
    ],
    [
      { day: 1, count: 3 },
      { day: 2, count: 11 },
      { day: 3, count: 2 },
    ]
  );

  assert.equal(dense.totalTrips, 24);
  assert.deepEqual(dense.peakHours, [18]);
  assert.deepEqual(dense.peakDays, [2]);
});

test("equal peaks across midnight never fabricate a midnight peak", () => {
  const signature = computeTimeSignature(
    [
      { hour: 23, count: 1 },
      { hour: 1, count: 1 },
    ],
    []
  );

  assert.deepEqual(signature.peakHours, [1, 23]);
});

test("computeFuelLens safely handles zero fuel and standard ratios", () => {
  const noFuel = computeFuelLens(0, 120, 6);
  assert.equal(noFuel.mpg, null);

  const withFuel = computeFuelLens(8, 240, 6);
  assert.equal(withFuel.mpg, 30);
  assert.equal(computeFuelLens(8, 240, 0).mpg, null);
});

test("deriveInsightsSnapshot pairs fuel with distance from fuel-bearing trips", () => {
  const snapshot = deriveInsightsSnapshot({
    insights: {
      total_trips: 2,
      total_distance: 20,
      total_fuel_consumed: 9,
      fuel_consumed_for_mpg: 1,
      fuel_distance: 10,
      fuel_trip_count: 1,
    },
  });

  assert.equal(snapshot.fuelLens.mpg, 10);
  assert.equal(snapshot.fuelLens.totalDistance, 10);
  assert.equal(snapshot.fuelLens.totalTrips, 1);
});

test("deriveInsightsSnapshot does not fabricate time patterns for an empty range", () => {
  const snapshot = deriveInsightsSnapshot({});
  assert.deepEqual(snapshot.timeSignature.peakDays, []);
  assert.deepEqual(snapshot.timeSignature.peakHours, []);
});

test("short trips, hour windows and fuel describe the measured populations", () => {
  const insights = {
    total_trips: 12,
    distance_count: 10,
    short_trip_count: 6,
    short_trip_miles: 5,
    short_distance: 15,
    total_distance: 100,
    fuel_consumed_for_mpg: 2,
    fuel_trip_count: 7,
    reported_fuel_count: 8,
    total_fuel_consumed: 3,
    fuel_distance: 60,
  };
  const analytics = {
    daily_distances: [
      { date: "2026-09-07", count: 6 },
      { date: "2026-09-08", count: 6 },
    ],
    time_distribution: [
      { hour: 0, count: 5 },
      { hour: 1, count: 4 },
      { hour: 16, count: 3 },
    ],
  };
  const notes = observations(insights, deriveInsightsSnapshot({ insights, analytics }));
  assert.match(notes.find((n) => n.kind === "short").title, /6 of 10 measured trips/);
  assert.match(notes.find((n) => n.kind === "short").detail, /15%/);
  assert.match(notes.find((n) => n.hour === 0).detail, /5 of 12/);
  assert.match(notes.find((n) => n.kind === "mpg").detail, /7 of 12/);
  assert.match(notes.find((n) => n.kind === "fuel").title, /3.00 gal/);
  analytics.daily_distances.pop();
  assert.ok(
    !observations(insights, deriveInsightsSnapshot({ insights, analytics })).some(
      (n) => n.hour != null
    )
  );
});

test("periods include quiet weeks and flag clipped boundary periods", () => {
  const snapshot = deriveInsightsSnapshot({
    currentRange: { start: "2026-08-04", end: "2026-08-25" },
    analytics: {
      daily_distances: [
        { date: "2026-08-04", count: 2, distance: 10 },
        { date: "2026-08-25", count: 1, distance: 5 },
      ],
    },
  });
  const weeks = snapshot.periods.weekly;
  assert.equal(weeks.length, 4);
  assert.equal(weeks[0].start, "2026-08-04");
  assert.equal(weeks[0].isPartial, true);
  assert.equal(weeks[1].trips, 0);
  assert.equal(weeks[1].distanceDeltaPct, null);
  assert.equal(weeks[2].distanceDelta, 0);
  assert.equal(weeks[3].end, "2026-08-25");
  assert.equal(weeks[3].distanceDeltaPct, null);
});

test("midnight is a valid hour and malformed dates never roll into another month", () => {
  assert.deepEqual(computeTimeSignature([{ hour: 0, count: 5 }], []).peakHours, [0]);
  assert.deepEqual(aggregatePeriods([{ date: "2026-02-31", count: 1 }]), []);
});

test("a week ending today is still an incomplete period", () => {
  const periods = aggregatePeriods([], "weekly", {
    start: "2026-09-07",
    end: "2026-09-13",
    asOf: "2026-09-13",
  });
  assert.equal(periods[0].isPartial, true);
});
