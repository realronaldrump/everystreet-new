import assert from "node:assert/strict";
import test from "node:test";

import {
  formatDurationShort,
  tripDetailRows,
  tripJournalDistance,
} from "../static/js/modules/features/map/lens-trips.js";
import { formatDurationFromHours } from "../static/js/modules/utils/formatting.js";

test("rounded duration formatters never emit sixty residual minutes", () => {
  assert.equal(formatDurationFromHours(1.999), "2 hours");
  assert.equal(formatDurationShort(7_199), "2h 0m");
});

test("map trip rows show the miles in the area and retain the full trip in details", () => {
  const trip = {
    distance_miles: 120,
    coverage_distance_miles: 1.25,
    duration_seconds: 7200,
  };
  assert.equal(tripJournalDistance(trip), "1.3 mi");
  assert.deepEqual(tripDetailRows(trip), [
    ["Full trip", "120.0 mi"],
    ["Duration", "2h 0m"],
  ]);
  assert.equal(tripJournalDistance({ ...trip, coverage_distance_miles: 0 }), "0.0 mi");
  assert.equal(tripJournalDistance({ distance_miles: 120 }), "120.0 mi");
  assert.equal(tripJournalDistance({}), "—");
});
