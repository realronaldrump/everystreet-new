import assert from "node:assert/strict";
import test from "node:test";

import { rollRangeForward } from "../static/js/modules/core/store.js";

test("a range that ended on the day it was picked moves with the calendar", () => {
  assert.deepEqual(
    rollRangeForward(
      { startDate: "2026-11-19", endDate: "2026-11-19" },
      "2026-11-19",
      "2026-12-21"
    ),
    { startDate: "2026-12-21", endDate: "2026-12-21" },
    "Today stays today"
  );
  assert.deepEqual(
    rollRangeForward(
      { startDate: "2026-11-01", endDate: "2026-11-30" },
      "2026-11-30",
      "2026-12-02"
    ),
    { startDate: "2026-11-03", endDate: "2026-12-02" },
    "Last 30 days keeps its length"
  );
  assert.deepEqual(
    rollRangeForward(
      { startDate: "2020-01-05", endDate: "2026-12-20" },
      "2026-12-20",
      "2026-12-21"
    ),
    { startDate: "2020-01-05", endDate: "2026-12-21" },
    "All time keeps its first day"
  );
});

test("a range of past dates stays where it was put", () => {
  const past = { startDate: "2026-10-01", endDate: "2026-10-31" };
  assert.deepEqual(rollRangeForward(past, "2026-12-20", "2026-12-21"), past);
  const none = { startDate: null, endDate: null };
  assert.deepEqual(rollRangeForward(none, null, "2026-12-21"), none);
});
