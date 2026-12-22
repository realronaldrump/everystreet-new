/** Turn street and trip geometry into pen strokes that lie on the ground. */

import { haversineDistance, M_TO_MI } from "../utils/geo-math.js";

export const STROKE_KIND = { undriven: 0, driven: 1, undriveable: 2, frame: 3 };

const MIN_STEP = 0.0018;
const MAX_STEP = 0.022;
/** Streets driven before dates were recorded are inked from the start. */
export const ALWAYS = -1e6;

const DAY_MS = 86_400_000;

/** Days since the Unix epoch, small enough for a 32-bit float. */
export function toDays(value) {
  const ms = value ? Date.parse(String(value).replace(" ", "T")) : Number.NaN;
  return Number.isFinite(ms) ? ms / DAY_MS : null;
}

export function linesOf(geometry) {
  if (geometry?.type === "LineString") {
    return [geometry.coordinates];
  }
  return geometry?.type === "MultiLineString" ? geometry.coordinates : [];
}

function milesOf(line) {
  let meters = 0;
  for (let i = 1; i < line.length; i++) {
    const [lon, lat] = line[i];
    const [lastLon, lastLat] = line[i - 1];
    meters += haversineDistance(lastLat, lastLon, lat, lon);
  }
  return meters * M_TO_MI;
}

/**
 * Coverage features as strokes. `log` is the running mileage of first drives,
 * `[day, miles so far]` in order, and `total` the miles that can be driven.
 */
export function streetStrokes(collection) {
  const strokes = [];
  const log = [];
  let total = 0;
  for (const { geometry, properties = {} } of collection?.features ?? []) {
    const kind = STROKE_KIND[properties.status];
    if (kind === undefined) {
      continue;
    }
    const driven = kind === STROKE_KIND.driven;
    const at = driven ? (toDays(properties.first_driven_at) ?? ALWAYS) : ALWAYS;
    for (const line of linesOf(geometry)) {
      strokes.push({ line, kind, at, properties });
      const miles = kind === STROKE_KIND.undriveable ? 0 : milesOf(line);
      total += miles;
      if (driven) {
        log.push([at, miles]);
      }
    }
  }
  log.sort((a, b) => a[0] - b[0]);
  let driven = 0;
  for (const entry of log) {
    driven += entry[1];
    entry[1] = driven;
  }
  return { strokes, log, total };
}

/**
 * Lay strokes on the ground. Returns flat instance arrays: pairs of end points
 * and (inked at, kind, stroke number, 0) for each straight piece. `at` is one
 * value for the whole stroke, or one per point to ink it along its length.
 */
export function layStrokes(strokes, block, heightAt) {
  const ends = [];
  const marks = [];
  strokes.forEach((stroke, number) => {
    const atPoint = (index) =>
      Array.isArray(stroke.at) ? stroke.at[index] : stroke.at;
    let previous = null;
    let from = atPoint(0);
    const points = stroke.line.map(([lon, lat]) => block.toBlock(lon, lat));
    points.forEach(([x, z], index) => {
      if (!previous) {
        previous = [x, heightAt(x, z), z];
        return;
      }
      const length = Math.hypot(x - previous[0], z - previous[2]);
      if (length < MIN_STEP && index < points.length - 1) {
        return;
      }
      const pieces = Math.max(1, Math.ceil(length / MAX_STEP));
      const [fromX, , fromZ] = previous;
      const to = atPoint(index);
      for (let piece = 1; piece <= pieces; piece++) {
        const px = fromX + ((x - fromX) * piece) / pieces;
        const pz = fromZ + ((z - fromZ) * piece) / pieces;
        const next = [px, heightAt(px, pz), pz];
        ends.push(...previous, ...next);
        marks.push(from + ((to - from) * piece) / pieces, stroke.kind, number, 0);
        previous = next;
      }
      from = to;
    });
  });
  return { ends: new Float32Array(ends), marks: new Float32Array(marks) };
}
