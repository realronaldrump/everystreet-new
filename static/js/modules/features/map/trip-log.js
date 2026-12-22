/**
 * The trip log: every trip in range on one time scale along the map's lower
 * edge. Play it and the trips ink themselves in the order they were driven,
 * each stroke drying from fresh ink to old while the territory grows around
 * it; drag the scale and the map shows the drives up to that date.
 *
 * At the end of the scale the log steps aside and the map draws as usual.
 */

import store from "../../core/store.js";
import tripMapRenderer from "../../trip-map-renderer.js";
import { tripWallTime } from "../../utils.js";
import destinationBloom from "./destination-bloom.js";
import { isGoogleProvider } from "./map-style.js";
import particleFlow from "./particle-flow.js";
import { resetTerritory, setTerritoryReached } from "./territory.js";

const HOUR = 3_600_000;
const DAY = 24 * HOUR;
const LAYER_ID = "trip-log";
const SOURCE_ID = "trip-log-trips";
const SUPPRESS_KEY = "trip-log";
const DRYING_MS = 900;
/** Map clicks reach this far for a trip, as a thin line is hard to hit. */
const PICK_RADIUS = 6;
const TICK_WIDTH = 48;

const TICK_UNITS = { hour: HOUR, day: DAY, month: 30.44 * DAY, year: 365.25 * DAY };
const TICK_STEPS = [
  ["hour", 3],
  ["hour", 6],
  ["hour", 12],
  ["day", 1],
  ["day", 2],
  ["day", 7],
  ["day", 14],
  ["month", 1],
  ["month", 3],
  ["month", 6],
  ["year", 1],
  ["year", 2],
  ["year", 5],
];

const inUtc = (options) =>
  new Intl.DateTimeFormat("en-US", { ...options, timeZone: "UTC" });
const DATE = inUtc({ month: "short", day: "numeric", year: "numeric" });
const DATE_AND_TIME = inUtc({
  weekday: "short",
  month: "short",
  day: "numeric",
  hour: "numeric",
  minute: "2-digit",
});
const TICK_FORMATS = {
  hour: inUtc({ hour: "numeric" }),
  day: inUtc({ month: "short", day: "numeric" }),
  month: inUtc({ month: "short" }),
  year: inUtc({ year: "numeric" }),
};

/**
 * Trips in the order they were driven, on their own clocks, each with the
 * miles driven up to and including it. `index` is the trip's place in the
 * bundle.
 */
export function logEntries(trips) {
  let total = 0;
  return trips
    .map((trip, index) => ({
      index,
      at: tripWallTime(trip.start_time, trip.start_time_zone),
      miles: Number(trip.coverage_distance_miles ?? trip.distance_miles) || 0,
    }))
    .filter((entry) => entry.at !== null)
    .sort((a, b) => a.at - b.at)
    .map((entry) => {
      total += entry.miles;
      return { ...entry, total };
    });
}

/** The whole days the trips fall in. */
export function logSpan(entries) {
  const dayOf = (entry) => Math.floor(entry.at / DAY) * DAY;
  return [dayOf(entries[0]), dayOf(entries.at(-1)) + DAY];
}

/** Miles per hour of a short range, or per day (or few days) of a long one. */
export function logBars(entries, [from, to]) {
  const days = (to - from) / DAY;
  const width = days <= 3 ? HOUR : Math.ceil(days / 370) * DAY;
  const bars = new Array(Math.ceil((to - from) / width)).fill(0);
  for (const { at, miles } of entries) {
    bars[Math.floor((at - from) / width)] += miles;
  }
  return bars;
}

/** At most `most` round dates or hours along the span, with their labels. */
export function logTicks([from, to], most) {
  const [unit, step] =
    TICK_STEPS.find(([name, count]) => (to - from) / (TICK_UNITS[name] * count) <= most) ??
    TICK_STEPS.at(-1);
  const start = new Date(from);
  const [year, month] = [start.getUTCFullYear(), start.getUTCMonth()];
  const at = {
    hour: (i) => from + i * step * HOUR,
    day: (i) => from + i * step * DAY,
    month: (i) => Date.UTC(year, Math.floor(month / step) * step + i * step, 1),
    year: (i) => Date.UTC(Math.floor(year / step) * step + i * step, 0, 1),
  }[unit];
  const spansYears = new Date(to - 1).getUTCFullYear() > year;
  const ticks = [];
  for (let i = 0; at(i) < to; i += 1) {
    if (at(i) >= from) {
      const isNewYear = unit === "month" && spansYears && new Date(at(i)).getUTCMonth() === 0;
      ticks.push({ at: at(i), label: TICK_FORMATS[isNewYear ? "year" : unit].format(at(i)) });
    }
  }
  return ticks;
}

/** A day plays in 8 seconds, a year in about 24, and nothing takes over 36. */
export function playSeconds([from, to]) {
  return Math.min(36, Math.max(8, 5 + Math.sqrt((to - from) / DAY)));
}

/** Bars as one path in a 100 by 100 box, on a square-root scale so that a
    day of errands still shows beside a day of driving across the country. */
function barsPath(bars) {
  const most = Math.max(...bars, 1);
  const width = 100 / bars.length;
  return bars
    .map((miles, i) => {
      if (!miles) {
        return "";
      }
      const left = (i * width).toFixed(3);
      const right = ((i + 0.85) * width).toFixed(3);
      return `M${left} 100V${(100 - 94 * Math.sqrt(miles / most)).toFixed(2)}H${right}V100Z`;
    })
    .join("");
}

const count = (value, noun) =>
  `${value.toLocaleString("en-US")} ${noun}${value === 1 ? "" : "s"}`;
const milesText = (miles) => `${Math.round(miles).toLocaleString("en-US")} mi`;

function logPaint() {
  const inks = tripMapRenderer.heatInks();
  // -1 is undrawn, 0 is dry, and 1 is fresh from the pen.
  const ink = ["number", ["feature-state", "ink"], -1];
  const byInk = (dry, wet) => ["interpolate", ["linear"], ink, 0, dry, 1, wet];
  return {
    "line-color": byInk(inks[1], inks[4]),
    "line-opacity": ["case", ["<", ink, 0], 0, byInk(0.5, 1)],
    "line-width": [
      "interpolate",
      ["linear"],
      ["zoom"],
      5,
      byInk(0.9, 2.5),
      14,
      byInk(2.4, 6),
    ],
  };
}

function sourceReady(map) {
  return new Promise((resolve) => {
    const check = () => {
      if (map.getSource(SOURCE_ID) && map.isSourceLoaded(SOURCE_ID)) {
        map.off("sourcedata", check);
        resolve();
      }
    };
    map.on("sourcedata", check);
    check();
  });
}

export default function initTripLog({ registerCleanup }) {
  const strip = document.getElementById("trip-log");
  const { map } = store;
  if (!strip || isGoogleProvider() || typeof map?.setFeatureState !== "function") {
    return;
  }
  const part = (name) => strip.querySelector(`[data-log="${name}"]`);
  const range = part("range");
  const stillMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

  let entries = [];
  let span = [0, DAY];
  /** Where the scale stands, 0 to 1. At 1 the log is closed. */
  let value = 1;
  /** How many entries the open log has inked. */
  let inked = 0;
  let isOpen = false;
  let opening = null;
  let playing = null;
  let frame = 0;
  const wet = new Map();

  const on = (target, eventName, handler) => {
    target.addEventListener(eventName, handler);
    registerCleanup(() => target.removeEventListener(eventName, handler));
  };

  const timeAt = (fraction) => span[0] + (span[1] - span[0]) * fraction;

  const countThrough = (at) => {
    let low = 0;
    let high = entries.length;
    while (low < high) {
      const middle = (low + high) >> 1;
      if (entries[middle].at <= at) {
        low = middle + 1;
      } else {
        high = middle;
      }
    }
    return low;
  };

  const printReading = () => {
    const shown = value < 1 ? countThrough(timeAt(value)) : entries.length;
    const miles = milesText(entries[shown - 1]?.total ?? 0);
    const format = span[1] - span[0] <= 3 * DAY ? DATE_AND_TIME : DATE;
    const [reading, detail] =
      value < 1
        ? [format.format(timeAt(value)), `${count(shown, "trip")} · ${miles}`]
        : [`All ${count(shown, "trip")}`, miles];
    part("reading").textContent = reading;
    part("detail").textContent = detail;
    range.value = String(value);
    range.setAttribute("aria-valuetext", `${reading}, ${detail}`);
    strip.style.setProperty("--at", value);
  };

  const printPlay = () => {
    const button = part("play");
    button.setAttribute("aria-label", playing ? "Pause" : "Play trips in order");
    button.firstElementChild.className = `fas ${playing ? "fa-pause" : "fa-play"}`;
  };

  const setInk = (entry, ink) =>
    map.setFeatureState({ source: SOURCE_ID, id: entry.index }, { ink });

  const inkThrough = (at) => {
    const target = countThrough(at);
    for (; inked < target; inked += 1) {
      const entry = entries[inked];
      setTerritoryReached(entry.index, true);
      setInk(entry, stillMotion.matches ? 0 : 1);
      if (!stillMotion.matches) {
        wet.set(entry, performance.now());
      }
    }
    for (; inked > target; inked -= 1) {
      const entry = entries[inked - 1];
      setTerritoryReached(entry.index, false);
      setInk(entry, -1);
      wet.delete(entry);
    }
  };

  const close = () => {
    cancelAnimationFrame(frame);
    frame = 0;
    opening = null;
    playing = null;
    wet.clear();
    inked = 0;
    value = 1;
    if (isOpen) {
      isOpen = false;
      tripMapRenderer.restoreTripLayers(SUPPRESS_KEY);
      resetTerritory();
    }
    if (map.getLayer(LAYER_ID)) {
      map.removeLayer(LAYER_ID);
    }
    if (map.getSource(SOURCE_ID)) {
      map.removeFeatureState({ source: SOURCE_ID });
    }
    printPlay();
    printReading();
  };

  const pause = () => {
    playing = null;
    printPlay();
  };

  const tick = (now) => {
    frame = 0;
    if (playing) {
      value = Math.min(1, playing.from + (now - playing.begun) / (playSeconds(span) * 1000));
      printReading();
      inkThrough(timeAt(value));
      if (value === 1) {
        pause();
      }
    }
    for (const [entry, begun] of wet) {
      const ink = Math.max(0, 1 - (now - begun) / DRYING_MS);
      setInk(entry, ink);
      if (!ink) {
        wet.delete(entry);
      }
    }
    if (playing || wet.size) {
      frame = requestAnimationFrame(tick);
    } else if (value === 1) {
      close();
    }
  };

  const animate = () => {
    frame ||= requestAnimationFrame(tick);
  };

  /** Hand the map over from the trip layers to the log. */
  const open = async () => {
    if (isOpen || opening) {
      return opening;
    }
    if (!map.getSource(SOURCE_ID)) {
      const { tripById } = tripMapRenderer.layers.get("trips");
      map.addSource(SOURCE_ID, {
        type: "geojson",
        tolerance: 0.375,
        data: {
          type: "FeatureCollection",
          features: tripMapRenderer
            .getFeatureCollection("trips")
            .features.map(({ id, geometry }) => ({
              type: "Feature",
              id: tripById.get(id).index,
              properties: {},
              geometry,
            })),
        },
      });
    }
    map.addLayer(
      {
        id: LAYER_ID,
        type: "line",
        source: SOURCE_ID,
        layout: { "line-join": "round", "line-cap": "round" },
        paint: logPaint(),
      },
      tripMapRenderer.getBeforeLayerId()
    );
    const ready = sourceReady(map);
    opening = ready;
    await ready;
    if (opening !== ready) {
      return;
    }
    opening = null;
    isOpen = true;
    entries.forEach((entry) => setTerritoryReached(entry.index, false));
    tripMapRenderer.suppressTripLayers(SUPPRESS_KEY);
    inkThrough(timeAt(value));
    animate();
  };

  const play = async () => {
    if (value >= 1) {
      value = 0;
    }
    playing = { from: value, begun: Number.POSITIVE_INFINITY };
    const run = playing;
    printPlay();
    printReading();
    await open();
    if (playing === run && isOpen) {
      run.begun = performance.now();
      animate();
    }
  };

  const scrub = () => {
    pause();
    if (Number(range.value) >= 1) {
      close();
      return;
    }
    value = Number(range.value);
    printReading();
    if (isOpen) {
      inkThrough(timeAt(value));
      animate();
    } else {
      open();
    }
  };

  const drawTicks = () => {
    const most = Math.max(2, Math.floor(part("ticks").clientWidth / TICK_WIDTH));
    part("ticks").replaceChildren(
      ...logTicks(span, most).map(({ at, label }) => {
        const tick = document.createElement("span");
        tick.textContent = label;
        tick.style.left = `${((at - span[0]) / (span[1] - span[0])) * 100}%`;
        return tick;
      })
    );
  };

  const showStrip = () => {
    strip.hidden =
      entries.length < 2 || particleFlow.isActive() || destinationBloom.isActive();
    if (!strip.hidden) {
      drawTicks();
    }
  };

  const load = () => {
    entries = logEntries(tripMapRenderer.layers.get("trips")?.bundle?.trips || []);
    close();
    if (map.getSource(SOURCE_ID)) {
      map.removeSource(SOURCE_ID);
    }
    if (entries.length) {
      span = logSpan(entries);
      const path = barsPath(logBars(entries, span));
      strip.querySelectorAll("path").forEach((bars) => bars.setAttribute("d", path));
      printReading();
    }
    showStrip();
  };

  const pickTrip = (event) => {
    if (!isOpen) {
      return;
    }
    const { x, y } = event.point;
    const hit = map
      .queryRenderedFeatures(
        [
          [x - PICK_RADIUS, y - PICK_RADIUS],
          [x + PICK_RADIUS, y + PICK_RADIUS],
        ],
        { layers: [LAYER_ID] }
      )
      .find((feature) => feature.state.ink >= 0);
    if (hit) {
      const trip = tripMapRenderer.layers.get("trips").bundle.trips[hit.id];
      close();
      tripMapRenderer.pickTrip(event, "trips", trip.id);
    }
  };

  on(part("play"), "click", () => (playing ? pause() : play()));
  on(range, "input", scrub);
  on(window, "resize", showStrip);
  on(document, "es:trip-layer-drawn", (event) => {
    if (event.detail.layerName === "trips") {
      load();
    }
  });
  // A new style drops the log's layers, and a chosen trip needs the real ones.
  on(document, "mapStyleLoaded", close);
  on(document.getElementById("trip-journal"), "click", close);
  for (const scene of ["particleFlow", "destinationBloom"]) {
    on(document, `${scene}:activated`, () => {
      close();
      showStrip();
    });
    on(document, `${scene}:deactivated`, showStrip);
  }
  map.on("click", pickTrip);
  registerCleanup(() => map.off("click", pickTrip));
  registerCleanup(close);
  load();
}
