import assert from "node:assert/strict";
import test from "node:test";
import LiveNavigationAPI from "../static/js/modules/live-navigation/live-navigation-api.js";
import LiveNavigationCoverage, {
  mergeIntervals,
  traceIntervals,
} from "../static/js/modules/live-navigation/live-navigation-coverage.js";

const coordinates = [
  [-107, 39],
  [-106.998, 39],
];
const street = {
  type: "Feature",
  id: "street",
  geometry: { type: "LineString", coordinates },
  properties: {
    segment_id: "street",
    status: "undriven",
    length_miles: 0.1,
    section_length_miles: 0.1,
    intervals: [],
  },
};

test("navigation accumulates provisional intervals without persistent writes", async () => {
  const original = LiveNavigationAPI.fetchCoverageSegments;
  LiveNavigationAPI.fetchCoverageSegments = async () => ({
    type: "FeatureCollection",
    features: [structuredClone(street)],
  });
  try {
    const coverage = new LiveNavigationCoverage();
    await coverage.loadSegments("area");
    coverage.checkSegmentCoverage({ lon: -107, lat: 39, timestamp: 1000 });
    assert.equal(coverage.getCoverageStats().percentage, 0);
    coverage.checkSegmentCoverage({ lon: -106.999, lat: 39, timestamp: 10000 });
    assert.ok(Math.abs(coverage.getCoverageStats().percentage - 50) < 0.001);
    coverage.checkSegmentCoverage({ lon: -107, lat: 39, timestamp: 20000 });
    assert.ok(Math.abs(coverage.getCoverageStats().percentage - 50) < 0.001);
    assert.equal(coverage.getCoverageStats().provisional, true);
    assert.equal(LiveNavigationAPI.persistDrivenSegments, undefined);
    coverage.destroy();
  } finally {
    LiveNavigationAPI.fetchCoverageSegments = original;
  }
});

test("outages and poor fixes cannot add provisional mileage", async () => {
  const original = LiveNavigationAPI.fetchCoverageSegments;
  LiveNavigationAPI.fetchCoverageSegments = async () => ({
    features: [structuredClone(street)],
  });
  try {
    const coverage = new LiveNavigationCoverage();
    await coverage.loadSegments("area");
    coverage.checkSegmentCoverage({ lon: -107, lat: 39, timestamp: 1000 });
    coverage.checkSegmentCoverage({ lon: -106.998, lat: 39, timestamp: 200000 });
    assert.equal(coverage.getCoverageStats().percentage, 0);
    coverage.checkSegmentCoverage({
      lon: -107,
      lat: 39,
      timestamp: 201000,
      accuracy: 150,
    });
    assert.equal(coverage.getCoverageStats().percentage, 0);
  } finally {
    LiveNavigationAPI.fetchCoverageSegments = original;
  }
});

test("live interval math rejects perpendicular crossings and preserves gaps", () => {
  const result = traceIntervals(
    coordinates,
    [-106.999, 38.9999],
    [-106.999, 39.0001],
    39
  );
  assert.deepEqual(result, []);
  assert.deepEqual(
    mergeIntervals([
      [0, 0.4],
      [0.6, 1],
      [0.1, 0.3],
    ]),
    [
      [0, 0.4],
      [0.6, 1],
    ]
  );
});

async function preview(features, fixes) {
  const original = LiveNavigationAPI.fetchCoverageSegments;
  const coverage = new LiveNavigationCoverage();
  try {
    LiveNavigationAPI.fetchCoverageSegments = async () => ({
      features: structuredClone(features),
    });
    await coverage.loadSegments("area");
    for (const fix of fixes) coverage.checkSegmentCoverage(fix);
    return coverage.getCoverageStats();
  } finally {
    coverage.destroy();
    LiveNavigationAPI.fetchCoverageSegments = original;
  }
}

test("a previously completed street still beats the untraveled parallel", async () => {
  const parallel = structuredClone(street);
  parallel.id = "parallel";
  parallel.properties.segment_id = "parallel";
  for (const point of parallel.geometry.coordinates) point[1] += 0.00006;
  const fixes = [
    { lon: -107, lat: 39, timestamp: 1000 },
    { lon: -106.998, lat: 39, timestamp: 10000 },
  ];
  const stats = await preview([street, parallel], fixes);
  assert.equal(stats.sessionSegments, 1);
  assert.equal(stats.percentage, 50);
  const done = structuredClone(street);
  done.properties.status = "driven";
  done.properties.intervals = [[0, 1]];
  assert.equal((await preview([done, parallel], fixes)).sessionIncrease, 0);
  const middle = fixes.map((fix) => ({ ...fix, lat: 39.00003 }));
  assert.equal((await preview([street, parallel], middle)).percentage, 0);
});

test("ISO timestamps, impossible jumps and the raw 25-foot buffer constrain live gains", async () => {
  for (const [lat, time] of [
    [39, "2026-09-05T10:05:00Z"],
    [39, "2026-09-05T10:00:01Z"],
    [39.0001, "2026-09-05T10:00:15Z"],
  ]) {
    const stats = await preview(
      [street],
      [
        { lon: -107, lat, timestamp: "2026-09-05T10:00:00Z" },
        { lon: -106.998, lat, timestamp: time },
      ]
    );
    assert.equal(stats.sessionIncrease, 0);
  }
});

test("two gaps on one partially covered street earn their own length once", async (t) => {
  const pieces = [
    [0, 0.25, "undriven"],
    [0.25, 0.75, "driven"],
    [0.75, 1, "undriven"],
  ].map(([start, end, status], i) => ({
    ...street,
    id: `street:${i}`,
    geometry: {
      type: "LineString",
      coordinates: [start, end].map((fraction) => [-107 + fraction * 0.002, 39]),
    },
    properties: {
      ...street.properties,
      status,
      segment_status: "undriven",
      intervals: [[0.25, 0.75]],
      section_length_miles: (end - start) * street.properties.length_miles,
    },
  }));
  const updates = [];
  const coverage = new LiveNavigationCoverage();
  coverage.setCallbacks({ onMapUpdate: (event) => updates.push(event) });
  t.mock.method(LiveNavigationAPI, "fetchCoverageSegments", async () => ({
    features: pieces,
  }));
  await coverage.loadSegments("area");
  assert.equal(updates.at(-1).features.length, 3);
  assert.ok(Math.abs(coverage.getCoverageStats().totalLength - 160.9344) < 1e-6);
  assert.equal(coverage.getCoverageStats().percentage, 50);
  coverage.checkSegmentCoverage({ lon: -107, lat: 39, timestamp: 1000 });
  coverage.checkSegmentCoverage({ lon: -106.9995, lat: 39, timestamp: 5000 });
  assert.ok(Math.abs(coverage.getCoverageStats().percentage - 75) < 1e-6);
  assert.equal(coverage.getCoverageStats().sessionSegments, 0);
  assert.deepEqual(updates.at(-1).segmentIds, ["street:0"]);
  coverage.checkSegmentCoverage({ lon: -106.998, lat: 39, timestamp: 15000 });
  assert.equal(coverage.getCoverageStats().percentage, 100);
  assert.equal(coverage.getCoverageStats().sessionSegments, 1);
  assert.deepEqual(updates.at(-1).segmentIds, ["street:2"]);
  coverage.discardPreview();
  assert.equal(coverage.getCoverageStats().percentage, 50);
  assert.equal(coverage.getCoverageStats().sessionSegments, 0);
  coverage.checkSegmentCoverage({ lon: -107, lat: 39, timestamp: 25000 });
  assert.equal(coverage.getCoverageStats().sessionIncrease, 0);
});

test("reset cancels a late coverage response from the old area", async (t) => {
  let resolveRequest;
  t.mock.method(
    LiveNavigationAPI,
    "fetchCoverageSegments",
    () =>
      new Promise((resolve) => {
        resolveRequest = resolve;
      })
  );
  const preview = new LiveNavigationCoverage();
  const pending = preview.loadSegments("old");
  preview.reset();
  resolveRequest({ features: [street] });
  await pending;
  assert.equal(preview.getCoverageStats().totalLength, 0);
  assert.equal(preview.selectedAreaId, null);
});
