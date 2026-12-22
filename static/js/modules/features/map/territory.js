/**
 * Territory: the ground your drives have reached, printed as one flat tint
 * with a border, the way an atlas marks surveyed country.
 *
 * It is a heatmap whose ramp steps straight from nothing to the tint, so
 * the cells around every road merge into a single shape. Heatmaps cannot
 * drape over 3D ground, where this one would hide the trips, so it stays
 * off while terrain relief is on, and off satellite and street styles.
 */

import { CONFIG } from "../../core/config.js";
import store from "../../core/store.js";
import { readMapColor, readMapColorAlpha } from "../../core/theme-tokens.js";
import { SHEET_RELIEF_ID } from "../../maps/manual-sheet.js";
import tripMapRenderer from "../../trip-map-renderer.js";
import { readStoredBoolean, writeStoredBoolean } from "./preference-storage.js";
import {
  isTerrainReliefApplied,
  MAP_TERRAIN_RELIEF_APPLIED_EVENT,
} from "./terrain-relief.js";

export const MAP_TERRITORY_SETTING_EVENT = "es:map-territory-setting-changed";

const LAYER_ID = "territory";
const SOURCE_ID = "territory-cells";
// Stays above the zoom where the globe flattens: a heatmap covers the trips on
// the globe, whatever its place in the layer order.
const MIN_ZOOM = 8;
const MAX_ZOOM = 15;

let drawnCells = null;

export function getTerritoryPreference() {
  return readStoredBoolean(CONFIG.STORAGE_KEYS.mapTerritoryEnabled) ?? true;
}

export function setTerritoryPreference(enabled) {
  writeStoredBoolean(CONFIG.STORAGE_KEYS.mapTerritoryEnabled, enabled);
  document.dispatchEvent(new CustomEvent(MAP_TERRITORY_SETTING_EVENT));
}

export function isTerritorySupported(map) {
  return Boolean(map?.getLayer?.(SHEET_RELIEF_ID)) && !isTerrainReliefApplied();
}

/** One feature per trip, holding the cells that trip was first to reach. */
export function territoryFeatures({ points, trips }) {
  const cellsByTrip = new Map();
  trips.forEach((trip, cell) => {
    if (!cellsByTrip.has(trip)) {
      cellsByTrip.set(trip, []);
    }
    cellsByTrip.get(trip).push([points[cell * 2], points[cell * 2 + 1]]);
  });
  return {
    type: "FeatureCollection",
    features: [...cellsByTrip].map(([trip, coordinates]) => ({
      type: "Feature",
      id: trip,
      properties: {},
      geometry: { type: "MultiPoint", coordinates },
    })),
  };
}

function territoryPaint() {
  const tint = readMapColorAlpha("--basemap-territory-rgb", 1);
  const none = readMapColorAlpha("--basemap-territory-rgb", 0);
  const edge = readMapColor("--basemap-territory-edge");
  return {
    "heatmap-weight": ["case", ["boolean", ["feature-state", "unreached"], false], 0, 1],
    // About 700 yards either side of a road, held to a visible width when
    // zoomed far out.
    "heatmap-radius": ["interpolate", ["exponential", 2], ["zoom"], MIN_ZOOM, 6, 9, 9, 14, 280],
    "heatmap-color": [
      "interpolate",
      ["linear"],
      ["heatmap-density"],
      0,
      none,
      0.18,
      none,
      0.2,
      edge,
      0.235,
      edge,
      0.26,
      tint,
      1,
      tint,
    ],
    // Across whole states the tint would only muddy the trips, and on a
    // single street there is nothing else in sight.
    "heatmap-opacity": [
      "interpolate",
      ["linear"],
      ["zoom"],
      MIN_ZOOM,
      0,
      MIN_ZOOM + 1,
      1,
      13.5,
      1,
      MAX_ZOOM,
      0,
    ],
  };
}

function drawTerritory() {
  const { map } = store;
  const cells = tripMapRenderer.layers.get("trips")?.territory;
  if (map.getLayer(LAYER_ID)) {
    map.removeLayer(LAYER_ID);
  }
  if (!cells?.trips.length || !getTerritoryPreference() || !isTerritorySupported(map)) {
    return;
  }
  const source = map.getSource(SOURCE_ID);
  if (!source) {
    map.addSource(SOURCE_ID, {
      type: "geojson",
      data: territoryFeatures(cells),
      maxzoom: 14,
      // The tint reaches most of a tile past its cells.
      buffer: 512,
    });
  } else if (drawnCells !== cells) {
    source.setData(territoryFeatures(cells));
  }
  drawnCells = cells;
  map.addLayer(
    {
      id: LAYER_ID,
      type: "heatmap",
      source: SOURCE_ID,
      minzoom: MIN_ZOOM,
      maxzoom: MAX_ZOOM,
      paint: territoryPaint(),
    },
    SHEET_RELIEF_ID
  );
}

/** Show or hide the ground one trip was first to reach. */
export function setTerritoryReached(tripIndex, reached) {
  if (store.map.getSource(SOURCE_ID)) {
    store.map.setFeatureState({ source: SOURCE_ID, id: tripIndex }, { unreached: !reached });
  }
}

/** Show all of it again. */
export function resetTerritory() {
  if (store.map.getSource(SOURCE_ID)) {
    store.map.removeFeatureState({ source: SOURCE_ID });
  }
}

export default function initTerritory({ registerCleanup }) {
  if (typeof store.map?.getLayer !== "function") {
    return;
  }
  const redraw = [
    "es:trip-layer-drawn",
    "mapStyleLoaded",
    MAP_TERRITORY_SETTING_EVENT,
    MAP_TERRAIN_RELIEF_APPLIED_EVENT,
  ];
  redraw.forEach((name) => document.addEventListener(name, drawTerritory));
  registerCleanup(() =>
    redraw.forEach((name) => document.removeEventListener(name, drawTerritory))
  );
  drawTerritory();
}
