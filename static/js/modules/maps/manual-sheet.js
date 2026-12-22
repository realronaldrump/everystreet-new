/**
 * Engraves the printed sheet over the recoloured basemap: hill shading,
 * contour lines, shore lines, highway shields, and atlas lettering.
 *
 * Mapbox's light and dark styles already load all of this (terrain, water,
 * and road numbers share the roads' vector tiles) without drawing it, so the
 * sheet costs no extra map data. maps/manual-basemap.js calls it once per
 * style, right after inking the basemap.
 */

import { readMapColor } from "../core/theme-tokens.js";

const SHEET_PREFIX = "sheet-";

/** Trips' territory prints directly beneath the hill shading. */
export const SHEET_RELIEF_ID = `${SHEET_PREFIX}relief`;

const FEET_PER_METER = 3.28084;

// Mapbox hosts these beside its own faces. PT Serif matches the app's text;
// Overpass descends from the lettering on American highway signs.
const SERIF = ["PT Serif Regular", "Arial Unicode MS Regular"];
const SERIF_ITALIC = ["PT Serif Italic", "Arial Unicode MS Regular"];
const SERIF_BOLD = ["PT Serif Bold", "Arial Unicode MS Bold"];
const SIGN = ["Overpass Regular", "Arial Unicode MS Regular"];
const SIGN_BOLD = ["Overpass Bold", "Arial Unicode MS Bold"];

/** Every fifth or tenth contour is an index contour, printed heavier. */
const IS_INDEX_CONTOUR = ["match", ["get", "index"], [5, 10], true, false];

export function isSheetLayer(id) {
  return String(id).startsWith(SHEET_PREFIX);
}

/** Atlas lettering: water and hills lean, towns stand, roads use sign type. */
export function letteringFor(id) {
  if (/water|natural/.test(id)) {
    return SERIF_ITALIC;
  }
  if (/settlement-major|country/.test(id)) {
    return SERIF_BOLD;
  }
  if (/settlement-minor|continent/.test(id)) {
    return SERIF;
  }
  return id.includes("state") ? SIGN_BOLD : SIGN;
}

/** Water lined along its shore, each line fainter and further out. */
function shoreLine(number, distance, opacity, ink) {
  return {
    id: `${SHEET_PREFIX}shore-${number}`,
    type: "line",
    source: "composite",
    "source-layer": "water",
    minzoom: 9,
    paint: {
      "line-color": ink,
      "line-width": 0.7,
      "line-opacity": ["interpolate", ["linear"], ["zoom"], 9, opacity * 0.5, 11, opacity],
      "line-offset": [
        "interpolate",
        ["linear"],
        ["zoom"],
        9,
        distance * 0.6,
        14,
        distance * 1.6,
      ],
    },
  };
}

function groundLayers() {
  return [
    {
      id: SHEET_RELIEF_ID,
      type: "fill",
      source: "composite",
      "source-layer": "hillshade",
      paint: {
        "fill-color": [
          "match",
          ["get", "class"],
          "shadow",
          readMapColor("--basemap-relief-shade"),
          readMapColor("--basemap-relief-light"),
        ],
        "fill-opacity": ["interpolate", ["linear"], ["zoom"], 4, 0.6, 14, 1],
        "fill-antialias": false,
      },
    },
    {
      id: `${SHEET_PREFIX}contour`,
      type: "line",
      source: "composite",
      "source-layer": "contour",
      minzoom: 9,
      filter: [">", ["get", "ele"], 0],
      paint: {
        "line-color": readMapColor("--basemap-contour"),
        "line-opacity": ["case", IS_INDEX_CONTOUR, 0.55, 0.25],
        "line-width": ["case", IS_INDEX_CONTOUR, 0.9, 0.5],
      },
    },
  ];
}

function shoreLayers() {
  const ink = readMapColor("--basemap-label-water");
  return [shoreLine(1, 0, 0.45, ink), shoreLine(2, 3, 0.25, ink), shoreLine(3, 6.5, 0.14, ink)];
}

function markLayers() {
  return [
    {
      id: `${SHEET_PREFIX}contour-height`,
      type: "symbol",
      source: "composite",
      "source-layer": "contour",
      minzoom: 12,
      filter: ["all", [">", ["get", "ele"], 0], IS_INDEX_CONTOUR],
      layout: {
        "symbol-placement": "line",
        "symbol-spacing": 480,
        "text-field": [
          "number-format",
          ["round", ["*", ["get", "ele"], FEET_PER_METER]],
          {},
        ],
        "text-font": SERIF_ITALIC,
        "text-size": 9.5,
      },
      paint: {
        "text-color": readMapColor("--basemap-contour"),
        "text-halo-color": readMapColor("--basemap-halo"),
        "text-halo-width": 1.2,
      },
    },
    {
      id: `${SHEET_PREFIX}shield`,
      type: "symbol",
      source: "composite",
      "source-layer": "road",
      minzoom: 5.5,
      filter: [
        "all",
        ["has", "reflen"],
        ["<=", ["get", "reflen"], 4],
        ["match", ["get", "class"], ["motorway", "trunk", "primary", "secondary"], true, false],
      ],
      layout: {
        "symbol-placement": ["step", ["zoom"], "point", 11, "line"],
        "symbol-spacing": 420,
        "icon-image": [
          "concat",
          SHEET_PREFIX,
          [
            "match",
            ["get", "shield"],
            "us-interstate",
            "interstate",
            "us-highway",
            "us",
            "state",
          ],
          ["case", [">", ["get", "reflen"], 2], "-wide", ""],
        ],
        "icon-rotation-alignment": "viewport",
        "text-rotation-alignment": "viewport",
        "text-field": ["get", "ref"],
        "text-font": SIGN_BOLD,
        "text-size": 10.5,
        "text-offset": [0, 0.15],
      },
      paint: {
        "text-color": [
          "match",
          ["get", "shield"],
          "us-interstate",
          readMapColor("--manual-paper"),
          readMapColor("--basemap-sign-ink"),
        ],
      },
    },
  ];
}

const SHIELD_HEIGHT = 22;
const SHIELD_WIDTHS = { "": 24, "-wide": 30 };
const SHIELD_PIXEL_RATIO = 2;

/** The outlines stand in a box `w` wide and 22 tall. */
const SHIELD_OUTLINES = {
  interstate(pen, w) {
    pen.moveTo(3, 2.5);
    pen.quadraticCurveTo(w * 0.25, 5, w / 2, 2);
    pen.quadraticCurveTo(w * 0.75, 5, w - 3, 2.5);
    pen.bezierCurveTo(w + 1, 11, w - 4, 17, w / 2, 21);
    pen.bezierCurveTo(4, 17, -1, 11, 3, 2.5);
  },
  us(pen, w) {
    pen.moveTo(4, 2);
    pen.quadraticCurveTo(w * 0.3, 4.5, w / 2, 2);
    pen.quadraticCurveTo(w * 0.7, 4.5, w - 4, 2);
    pen.lineTo(w - 1.5, 5.5);
    pen.bezierCurveTo(w - 4, 9, w + 1, 14, w - 5, 17.5);
    pen.quadraticCurveTo(w * 0.65, 18, w / 2, 20.5);
    pen.quadraticCurveTo(w * 0.35, 18, 5, 17.5);
    pen.bezierCurveTo(-1, 14, 4, 9, 1.5, 5.5);
  },
  state(pen, w) {
    pen.roundRect(1, 2.5, w - 2, 17, 8.5);
  },
};

function drawShield(kind, width) {
  const canvas = document.createElement("canvas");
  canvas.width = width * SHIELD_PIXEL_RATIO;
  canvas.height = SHIELD_HEIGHT * SHIELD_PIXEL_RATIO;
  const pen = canvas.getContext("2d");
  pen.scale(SHIELD_PIXEL_RATIO, SHIELD_PIXEL_RATIO);
  pen.beginPath();
  SHIELD_OUTLINES[kind](pen, width);
  pen.closePath();
  const isInterstate = kind === "interstate";
  pen.fillStyle = readMapColor(isInterstate ? "--manual-navy" : "--basemap-sign");
  pen.fill();
  if (isInterstate) {
    pen.save();
    pen.clip();
    pen.fillStyle = readMapColor("--manual-rust");
    pen.fillRect(0, 0, width, 6.4);
    pen.restore();
  }
  pen.lineWidth = 1.2;
  pen.strokeStyle = readMapColor(isInterstate ? "--manual-paper" : "--basemap-sign-ink");
  pen.stroke();
  return pen.getImageData(0, 0, canvas.width, canvas.height);
}

function addShields(map) {
  for (const kind of Object.keys(SHIELD_OUTLINES)) {
    for (const [suffix, width] of Object.entries(SHIELD_WIDTHS)) {
      const name = `${SHEET_PREFIX}${kind}${suffix}`;
      if (map.hasImage(name)) {
        map.removeImage(name);
      }
      map.addImage(name, drawShield(kind, width), { pixelRatio: SHIELD_PIXEL_RATIO });
    }
  }
}

/**
 * Lay the sheet into a freshly inked style: relief under the rivers, shore
 * lines on the water, and road shields under the names, which leaves the
 * app's own layers between the ground and the lettering.
 *
 * @param {object} map
 * @param {object[]} layers the style's own layers, bottom to top
 */
export function engraveSheet(map, layers) {
  const ids = layers.map((layer) => layer.id);
  const water = ids.indexOf("water");
  const labels = layers.filter((layer) => layer.type === "symbol");
  if (water < 0 || !labels.length) {
    return;
  }

  const lay = (sheetLayers, beforeId) => {
    for (const layer of sheetLayers) {
      if (map.getLayer(layer.id)) {
        map.removeLayer(layer.id);
      }
      map.addLayer(layer, beforeId);
    }
  };
  addShields(map);
  lay(groundLayers(), ids.includes("waterway") ? "waterway" : "water");
  lay(shoreLayers(), ids[water + 1]);
  lay(markLayers(), labels[0].id);

  for (const { id } of labels) {
    map.setLayoutProperty(id, "text-font", letteringFor(id));
  }
}
