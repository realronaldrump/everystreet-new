import assert from "node:assert/strict";
import test from "node:test";
import apiClient from "../static/js/modules/core/api-client.js";
import { fetchMovement, loadAllData } from "../static/js/modules/insights/api.js";

test("overview requests only the selected range and never waits on movement or unused comparisons", async () => {
  const original = apiClient.get;
  const calls = [];
  apiClient.get = async (url, options) => {
    calls.push({ url, options });
    return { total_trips: 2, patterns: { daily_distances: [] } };
  };
  try {
    const controller = new AbortController();
    const data = await loadAllData(
      { start: "2026-09-01", end: "2026-09-08", imei: "my car" },
      controller.signal
    );
    assert.equal(data.insights.total_trips, 2);
    assert.equal(calls.length, 1);
    assert.equal(data.analytics, data.insights.patterns);
    assert.ok(calls[0].url.includes("include_patterns=true"));
    assert.ok(calls[0].url.includes("imei=my+car"));
    assert.ok(!calls[0].options.cache);
    assert.ok(calls.every((call) => call.url.includes("start_date=2026-09-01")));
    assert.ok(calls.every((call) => call.options.signal === controller.signal));
    assert.ok(
      calls
        .find((call) => call.url.includes("driving-insights"))
        .url.includes("include_movement=false")
    );
    await fetchMovement(
      { start: "2026-09-01", end: "2026-09-08", imei: "my car" },
      controller.signal,
      true
    );
    assert.match(calls[1].url, /movement-insights.*imei=my\+car.*refresh=true/);
    assert.equal(calls[1].options.signal, controller.signal);
    apiClient.get = async () => ({ total_trips: 1 });
    await assert.rejects(
      loadAllData({ start: "2026-01-01", end: "2026-01-01" }),
      /Incomplete/
    );
  } finally {
    apiClient.get = original;
  }
});
