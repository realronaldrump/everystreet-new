/**
 * Trip territory: the ground a set of drives has reached.
 *
 * The country is ruled into small cells and each cell remembers the first
 * trip that crossed it, so the map can tint everywhere the drives have been
 * and grow that tint trip by trip. This module is pure and runs inside the
 * trip map worker.
 */

/** Cell edge in degrees, about 800 ft of latitude. */
export const TERRITORY_CELL_DEGREES = 0.0022;

const ROWS = 1 << 18;

/**
 * @param {{positions: Float64Array, startIndices: Uint32Array, tripIndices: Uint32Array, length: number}} decoded
 * @param {{start_time: string}[]} trips the bundle's trips, in any order
 * @returns {{points: Float64Array, trips: Uint32Array}} Cell centres as
 *   lon, lat pairs, and for each the index of the trip that reached it first.
 *   Cells are listed in the order they were reached.
 */
export function territoryCells(decoded, trips) {
  const { positions, startIndices, tripIndices, length } = decoded;
  const startOf = (path) => String(trips[tripIndices[path]]?.start_time || "");
  const paths = Array.from({ length }, (_, path) => path).sort((a, b) =>
    startOf(a).localeCompare(startOf(b))
  );
  const reached = new Set();
  const points = [];
  const firstTrips = [];

  const reach = (lon, lat, trip) => {
    const column = Math.round(lon / TERRITORY_CELL_DEGREES);
    const row = Math.round(lat / TERRITORY_CELL_DEGREES);
    const key = column * ROWS + row;
    if (!reached.has(key)) {
      reached.add(key);
      points.push(column * TERRITORY_CELL_DEGREES, row * TERRITORY_CELL_DEGREES);
      firstTrips.push(trip);
    }
  };

  for (const path of paths) {
    const trip = tripIndices[path];
    let lon = positions[startIndices[path] * 2];
    let lat = positions[startIndices[path] * 2 + 1];
    reach(lon, lat, trip);
    for (let point = startIndices[path] + 1; point < startIndices[path + 1]; point += 1) {
      const nextLon = positions[point * 2];
      const nextLat = positions[point * 2 + 1];
      const span = Math.max(Math.abs(nextLon - lon), Math.abs(nextLat - lat));
      const steps = Math.max(1, Math.ceil(span / TERRITORY_CELL_DEGREES));
      for (let step = 1; step <= steps; step += 1) {
        reach(
          lon + ((nextLon - lon) * step) / steps,
          lat + ((nextLat - lat) * step) / steps,
          trip
        );
      }
      lon = nextLon;
      lat = nextLat;
    }
  }
  return { points: Float64Array.from(points), trips: Uint32Array.from(firstTrips) };
}
