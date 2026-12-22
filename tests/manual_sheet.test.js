import assert from "node:assert/strict";
import { afterEach, beforeEach, test } from "node:test";

import { basemapLayers } from "../static/js/modules/maps/manual-basemap.js";
import {
  engraveSheet,
  isSheetLayer,
  letteringFor,
} from "../static/js/modules/maps/manual-sheet.js";
import { installThemeTokens } from "./helpers/theme-tokens.js";

const STYLE = [
  ["land", "background"],
  ["waterway", "line"],
  ["water", "fill"],
  ["road-street", "line"],
  ["road-label-simple", "symbol"],
  ["water-point-label", "symbol"],
  ["settlement-major-label", "symbol"],
];

let restoreTokens;

beforeEach(() => {
  const pen = new Proxy({}, { get: () => () => ({}), set: () => true });
  globalThis.document = {
    documentElement: {},
    createElement: () => ({ getContext: () => pen }),
  };
  restoreTokens = installThemeTokens();
});

afterEach(() => {
  restoreTokens();
  delete globalThis.document;
});

/** A map that keeps its layers in drawing order. */
function createMap() {
  const layers = STYLE.map(([id, type]) => ({ id, type, source: "composite" }));
  const images = new Map();
  const fonts = {};
  return {
    layers,
    images,
    fonts,
    getStyle: () => ({ sources: { composite: { type: "vector" } }, layers }),
    getLayer: (id) => layers.find((layer) => layer.id === id),
    removeLayer: (id) =>
      layers.splice(
        layers.findIndex((layer) => layer.id === id),
        1
      ),
    addLayer: (layer, beforeId) =>
      layers.splice(
        layers.findIndex(({ id }) => id === beforeId),
        0,
        layer
      ),
    hasImage: (name) => images.has(name),
    removeImage: (name) => images.delete(name),
    addImage: (name, image) => images.set(name, image),
    setLayoutProperty: (id, _name, font) => {
      fonts[id] = font[0];
    },
  };
}

const ids = (map) => map.layers.map((layer) => layer.id);

test("the sheet goes under the water, along the shore, and under the names", () => {
  const map = createMap();
  engraveSheet(map, basemapLayers(map.getStyle()));

  assert.deepEqual(ids(map), [
    "land",
    "sheet-relief",
    "sheet-contour",
    "waterway",
    "water",
    "sheet-shore-1",
    "sheet-shore-2",
    "sheet-shore-3",
    "road-street",
    "sheet-contour-height",
    "sheet-shield",
    "road-label-simple",
    "water-point-label",
    "settlement-major-label",
  ]);
  assert.equal(map.images.size, 6);
  assert.deepEqual(map.fonts, {
    "road-label-simple": "Overpass Regular",
    "water-point-label": "PT Serif Italic",
    "settlement-major-label": "PT Serif Bold",
  });
});

test("reprinting replaces the sheet instead of stacking another", () => {
  const map = createMap();
  engraveSheet(map, basemapLayers(map.getStyle()));
  const first = ids(map);
  engraveSheet(map, basemapLayers(map.getStyle()));

  assert.deepEqual(ids(map), first);
  assert.ok(basemapLayers(map.getStyle()).every(({ id }) => !isSheetLayer(id)));
});

test("a style without water or names is left alone", () => {
  const map = createMap();
  engraveSheet(
    map,
    basemapLayers(map.getStyle()).filter((layer) => layer.type !== "symbol")
  );
  assert.equal(ids(map).some(isSheetLayer), false);
});

test("lettering follows the kind of place", () => {
  assert.equal(letteringFor("natural-line-label")[0], "PT Serif Italic");
  assert.equal(letteringFor("settlement-minor-label")[0], "PT Serif Regular");
  assert.equal(letteringFor("country-label")[0], "PT Serif Bold");
  assert.equal(letteringFor("state-label")[0], "Overpass Bold");
});
