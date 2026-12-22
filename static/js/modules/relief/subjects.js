/** What a relief plate can show: a coverage area over time, or one trip. */

import { formatNumber } from "../utils/formatting.js";
import { M_TO_MI } from "../utils/geo-math.js";
import { ALWAYS, linesOf, STROKE_KIND, streetStrokes } from "./strokes.js";
import { loadGround, planBlock } from "./terrain.js";

const DAY_MS = 86_400_000;
const SCALE_STEPS = 160;
/** Elevation noise smaller than this is not a climb. */
const CLIMB_STEP_FT = 12;

const formatDay = (day) =>
  new Date(day * DAY_MS).toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    year: "numeric",
  });
const feet = (value) => `${formatNumber(Math.round(value))} ft`;

/** The cartographer's note under a plate. */
export function describeGround({ exaggeration, intervalFt, minFt, maxFt }) {
  const scale =
    exaggeration === 1 ? "Heights to scale" : `Heights drawn ×${exaggeration}`;
  return `${scale}, contours every ${intervalFt} ft, ${formatNumber(
    Math.round(minFt)
  )} to ${feet(maxFt)}.`;
}

/** Miles driven by the end of `day`, from the running log of first drives. */
export function milesThrough(log, day) {
  let [low, high] = [0, log.length];
  while (low < high) {
    const middle = (low + high) >> 1;
    if (log[middle][0] <= day) {
      low = middle + 1;
    } else {
      high = middle;
    }
  }
  return low ? log[low - 1][1] : 0;
}

/** Total feet climbed and descended along an elevation series. */
export function sumClimb(elevations, step = CLIMB_STEP_FT) {
  let [climb, descent] = [0, 0];
  let level = elevations[0] ?? 0;
  for (const value of elevations) {
    const change = value - level;
    if (Math.abs(change) < step) {
      continue;
    }
    if (change > 0) {
      climb += change;
    } else {
      descent -= change;
    }
    level = value;
  }
  return { climb, descent };
}

function describeStreet({ properties, kind, at }) {
  const name = properties.street_name || "Unnamed road";
  if (kind === STROKE_KIND.driven) {
    return [name, at === ALWAYS ? "Driven" : `First driven ${formatDay(at)}`];
  }
  return [name, kind === STROKE_KIND.undriven ? "Not driven yet" : "Undriveable"];
}

/** An area's streets, inked in the order they were first driven. */
export async function surveyArea(name, collection, { signal } = {}) {
  const { strokes, log, total } = streetStrokes(collection);
  const block = planBlock(strokes.map((stroke) => stroke.line));
  const ground = await loadGround(block, { signal });
  const dated = log.filter(([day]) => day !== ALWAYS);
  const first = dated[0]?.[0] ?? 0;
  const last = dated.at(-1)?.[0] ?? 0;
  return {
    name,
    block,
    ground,
    strokes,
    // Start a day early so the first streets are seen arriving.
    span: dated.length ? [first - 1, last] : [0, 0],
    fresh: Math.max((last - first) * 0.025, 2),
    profile: Array.from({ length: SCALE_STEPS + 1 }, (_, i) => {
      const day = first - 1 + ((last - first + 1) * i) / SCALE_STEPS;
      return milesThrough(log, day) / (total || 1);
    }),
    read: (day) => [
      formatDay(day),
      `${formatNumber(milesThrough(log, day), 1)} of ${formatNumber(total, 1)} miles driven`,
    ],
    describe: describeStreet,
    pins: [],
    note: describeGround(ground),
  };
}

/** One trip, inked along the way it was driven. */
export async function surveyTrip({ geometry, miles, from, to }, { signal } = {}) {
  const lines = linesOf(geometry).filter((line) => line.length > 1);
  const block = planBlock(lines, { margin: 0.16 });
  const ground = await loadGround(block, { signal });

  let travelled = 0;
  const path = [];
  const strokes = lines.map((line) => {
    let previous = null;
    const at = line.map(([lon, lat]) => {
      const [x, z] = block.toBlock(lon, lat);
      travelled += previous ? Math.hypot(x - previous[0], z - previous[1]) : 0;
      previous = [x, z];
      path.push([travelled, x, z]);
      return travelled;
    });
    return { line, kind: STROKE_KIND.driven, at };
  });

  /** Where the car was after `distance` block units. */
  const placeAt = (distance) => {
    const next = path.findIndex(([at]) => at >= distance);
    if (next <= 0) {
      return (next === 0 ? path[0] : path.at(-1)).slice(1);
    }
    const [a, b] = [path[next - 1], path[next]];
    const t = b[0] > a[0] ? (distance - a[0]) / (b[0] - a[0]) : 1;
    return [a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];
  };
  const elevations = Array.from({ length: SCALE_STEPS + 1 }, (_, i) =>
    ground.feetAt(...placeAt((travelled * i) / SCALE_STEPS))
  );
  const low = Math.min(...elevations);
  const range = Math.max(Math.max(...elevations) - low, 40);
  const { climb, descent } = sumClimb(elevations);
  const length = miles || travelled * block.metersPerUnit * M_TO_MI;

  return {
    name: `${from} to ${to}`,
    block,
    ground,
    strokes,
    span: [0, travelled],
    fresh: travelled * 0.06,
    profile: elevations.map((value) => 0.12 + ((value - low) / range) * 0.8),
    read: (distance) => [
      `Mile ${((length * distance) / (travelled || 1)).toFixed(1)} of ${length.toFixed(1)}`,
      `${feet(ground.feetAt(...placeAt(distance)))} above sea level`,
    ],
    describe: null,
    pins: [
      { text: from, place: () => placeAt(0) },
      { text: to, place: () => placeAt(travelled) },
      { place: placeAt },
    ],
    note: `Climbs ${feet(climb)}, descends ${feet(descent)}. ${describeGround(ground)}`,
  };
}
