import assert from "node:assert/strict";
import test from "node:test";

import { territoryFeatures } from "../static/js/modules/features/map/territory.js";
import {
  TERRITORY_CELL_DEGREES as CELL,
  territoryCells,
} from "../static/js/modules/trip-territory.js";

/** The worker's decoded layout from `[tripIndex, [lon, lat][]]` paths. */
function decode(paths) {
  const positions = [];
  const startIndices = [0];
  for (const [, points] of paths) {
    positions.push(...points.flat());
    startIndices.push(positions.length / 2);
  }
  return {
    positions,
    startIndices,
    tripIndices: paths.map(([trip]) => trip),
    length: paths.length,
  };
}

const at = (column, row) => [column * CELL, row * CELL];
const columns = ({ points }) =>
  Array.from(points)
    .filter((_, index) => index % 2 === 0)
    .map((lon) => Math.round(lon / CELL));

test("a long straight segment reaches every cell it crosses", () => {
  const cells = territoryCells(decode([[0, [at(-100, 50), at(-95, 50)]]]), [
    { start_time: "2026-01-01T00:00:00Z" },
  ]);

  assert.deepEqual(columns(cells), [-100, -99, -98, -97, -96, -95]);
  assert.deepEqual([...cells.trips], [0, 0, 0, 0, 0, 0]);
});

test("ground belongs to the earliest trip over it, not the first one listed", () => {
  const trips = [
    { start_time: "2026-03-01T00:00:00Z" },
    { start_time: "2026-01-01T00:00:00Z" },
  ];
  const cells = territoryCells(
    decode([
      [0, [at(10, 5), at(13, 5)]],
      [1, [at(10, 5), at(11, 5)]],
    ]),
    trips
  );

  assert.deepEqual(columns(cells), [10, 11, 12, 13]);
  assert.deepEqual([...cells.trips], [1, 1, 0, 0]);
});

test("territory features gather each trip's new ground under its index", () => {
  const { features } = territoryFeatures({
    points: Float64Array.from([1, 2, 3, 4, 5, 6]),
    trips: Uint32Array.from([4, 4, 7]),
  });

  assert.deepEqual(
    features.map(({ id, geometry }) => [id, geometry.type, geometry.coordinates]),
    [
      [
        4,
        "MultiPoint",
        [
          [1, 2],
          [3, 4],
        ],
      ],
      [7, "MultiPoint", [[5, 6]]],
    ]
  );
});
