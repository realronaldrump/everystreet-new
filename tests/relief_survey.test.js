import assert from "node:assert/strict";
import test from "node:test";

import {
  ALWAYS,
  layStrokes,
  STROKE_KIND,
  streetStrokes,
  toDays,
} from "../static/js/modules/relief/strokes.js";
import {
  describeGround,
  milesThrough,
  sumClimb,
} from "../static/js/modules/relief/subjects.js";
import {
  chooseScales,
  decodeElevation,
  findWater,
  planBlock,
} from "../static/js/modules/relief/terrain.js";

const near = (actual, expected, tolerance) =>
  assert.ok(Math.abs(actual - expected) <= tolerance, `${actual} is not ${expected}`);

/** A street running one hundredth of a degree north: about 0.691 miles. */
function street(status, firstDrivenAt, lon = -107.3) {
  return {
    properties: { status, first_driven_at: firstDrivenAt },
    geometry: {
      type: "LineString",
      coordinates: [
        [lon, 39.5],
        [lon, 39.51],
      ],
    },
  };
}

test("coverage mileage follows first drives and leaves undriveable roads out", () => {
  const { strokes, log, total } = streetStrokes({
    features: [
      street("driven", "2026-10-02T10:00:00Z"),
      street("driven", "2026-09-01T10:00:00Z", -107.31),
      street("driven", null, -107.32),
      street("undriven", null, -107.33),
      street("undriveable", null, -107.34),
      { properties: { status: "driven" }, geometry: null },
    ],
  });
  assert.equal(strokes.length, 5);
  near(total, 4 * 0.691, 0.01);
  assert.equal(log[0][0], ALWAYS, "streets without a date are driven from the start");
  near(milesThrough(log, toDays("2026-08-31T00:00:00Z")), 0.691, 0.01);
  near(milesThrough(log, toDays("2026-09-02T00:00:00Z")), 2 * 0.691, 0.01);
  near(milesThrough(log, toDays("2026-12-31T00:00:00Z")), 3 * 0.691, 0.01);
  assert.equal(milesThrough([], 0), 0);
});

test("a stroke lies on the ground and inks along its length", () => {
  const line = [
    [-107.3, 39.5],
    [-107.3, 39.52],
  ];
  const block = planBlock([line]);
  const { ends, marks } = layStrokes(
    [{ line, kind: STROKE_KIND.driven, at: [0, 1] }],
    block,
    () => 0.25
  );
  const pieces = marks.length / 4;
  assert.ok(pieces > 10, "a long street is cut so it can follow the terrain");
  assert.equal(ends.length, pieces * 6);
  for (let i = 1; i < ends.length; i += 3) {
    assert.equal(ends[i], 0.25);
  }
  assert.equal(marks[(pieces - 1) * 4], 1);
  assert.ok(marks[0] > 0 && marks[0] < 0.2);
});

test("a relief block holds its geometry and rejects an empty subject", () => {
  const block = planBlock([
    [
      [-107.4, 39.4],
      [-107.2, 39.6],
    ],
  ]);
  for (const corner of [
    [-107.4, 39.4],
    [-107.2, 39.6],
  ]) {
    const [x, z] = block.toBlock(...corner);
    assert.ok(Math.abs(x) < block.unitsX / 2 && Math.abs(z) < block.unitsZ / 2);
  }
  assert.throws(() => planBlock([]), /no geometry/);
});

test("flat country is exaggerated, mountains are drawn to scale", () => {
  const flat = chooseScales(120, 190, 15000);
  const steep = chooseScales(1700, 3300, 5000);
  assert.ok(flat.exaggeration > steep.exaggeration);
  assert.equal(steep.exaggeration, 1);
  assert.ok(flat.intervalFt < steep.intervalFt);
  assert.equal(
    describeGround({ exaggeration: 1, intervalFt: 50, minFt: 5700.4, maxFt: 8000.2 }),
    "Heights to scale, contours every 50 ft, 5,700 to 8,000 ft."
  );
});

test("terrain tiles decode to metres and only lakes read as water", () => {
  // 1,800.0 m in Mapbox terrain-RGB.
  const value = (1800 + 10000) * 10;
  const [metres] = decodeElevation([value >> 16, (value >> 8) & 255, value & 255, 255]);
  near(metres, 1800, 0.05);

  const size = 24;
  const ground = new Float32Array(size * size).map((_, i) =>
    i % size < size / 2 ? 100 : 100 + (i % size) * 3
  );
  const water = findWater(ground, size, size);
  const middle = (size / 2) * size;
  assert.ok(water[middle + 4] > 0, "the level half is a lake");
  assert.equal(water[middle + 20], 0, "the slope is not");
});

test("elevation noise is not counted as climbing", () => {
  assert.deepEqual(sumClimb([100, 104, 99, 103, 100]), { climb: 0, descent: 0 });
  assert.deepEqual(sumClimb([100, 160, 220, 150]), { climb: 120, descent: 70 });
  assert.deepEqual(sumClimb([]), { climb: 0, descent: 0 });
});
