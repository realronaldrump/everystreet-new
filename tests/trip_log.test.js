import assert from "node:assert/strict";
import test from "node:test";

import {
  logBars,
  logEntries,
  logSpan,
  logTicks,
  playSeconds,
} from "../static/js/modules/features/map/trip-log.js";
import { tripWallTime } from "../static/js/modules/utils/formatting.js";

const HOUR = 3_600_000;
const DAY = 24 * HOUR;
const labels = (ticks) => ticks.map(({ label }) => label);

test("a trip is logged by its own clock", () => {
  const wall = (value, zone) => new Date(tripWallTime(value, zone)).toISOString();

  assert.equal(
    wall("2026-07-01T03:30:00Z", "America/Chicago"),
    "2026-06-30T22:30:00.000Z"
  );
  assert.equal(
    wall("2026-01-01T03:30:00Z", "America/Chicago"),
    "2025-12-31T21:30:00.000Z"
  );
  assert.equal(tripWallTime(null, "America/Chicago"), null);
});

test("log entries run in order and carry the miles so far", () => {
  const entries = logEntries([
    { start_time: "2026-02-02T12:00:00Z", start_time_zone: "UTC", distance_miles: 3 },
    { start_time: null, distance_miles: 100 },
    { start_time: "2026-02-01T12:00:00Z", start_time_zone: "UTC", distance_miles: 2 },
  ]);

  assert.deepEqual(
    entries.map(({ index, miles, total }) => [index, miles, total]),
    [
      [2, 2, 2],
      [0, 3, 5],
    ]
  );
  assert.deepEqual(logSpan(entries), [Date.UTC(2026, 1, 1), Date.UTC(2026, 1, 3)]);
});

test("a short log is counted by the hour and a long one by the day or more", () => {
  const from = Date.UTC(2026, 0, 1);
  const entry = (offset, miles) => ({ at: from + offset, miles });

  const day = logBars([entry(8 * HOUR, 4), entry(8.5 * HOUR, 1)], [from, from + DAY]);
  assert.equal(day.length, 24);
  assert.equal(day[8], 5);

  const month = logBars([entry(29.9 * DAY, 7)], [from, from + 30 * DAY]);
  assert.equal(month.length, 30);
  assert.equal(month[29], 7);

  assert.equal(logBars([entry(0, 1)], [from, from + 1000 * DAY]).length, 334);
});

test("ticks take the closest spacing that fits and name each new year", () => {
  const day = [Date.UTC(2026, 0, 1), Date.UTC(2026, 0, 2)];
  assert.deepEqual(labels(logTicks(day, 4)), ["12 AM", "6 AM", "12 PM", "6 PM"]);

  const winter = [Date.UTC(2025, 10, 12), Date.UTC(2026, 1, 20)];
  assert.deepEqual(labels(logTicks(winter, 4)), ["Dec", "2026", "Feb"]);

  const long = [Date.UTC(2020, 4, 1), Date.UTC(2026, 4, 1)];
  assert.deepEqual(labels(logTicks(long, 7)), [
    "2021",
    "2022",
    "2023",
    "2024",
    "2025",
    "2026",
  ]);
});

test("ticks never outnumber the room by more than the partial one at the edge", () => {
  const from = Date.UTC(2026, 0, 17);
  for (const days of [1, 5, 20, 90, 356, 800, 3000]) {
    const ticks = logTicks([from, from + days * DAY], 12);
    assert.ok(ticks.length >= 1 && ticks.length <= 13, `${days} days: ${ticks.length}`);
  }
});

test("playback stays between eight and thirty-six seconds", () => {
  assert.equal(playSeconds([0, DAY]), 8);
  assert.equal(playSeconds([0, 100 * DAY]), 15);
  assert.equal(playSeconds([0, 5000 * DAY]), 36);
});
