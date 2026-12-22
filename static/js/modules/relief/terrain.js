/**
 * Ground for a relief block: real elevation cut to a rectangle around some
 * coordinates, plus the cartographer's choices printed under it (vertical
 * scale and contour interval).
 *
 * Block space: x runs east, z runs south, y is up, and the longer side of the
 * block is two units.
 */

import { getMapboxToken } from "../mapbox-token.js";
import { M_TO_FT } from "../utils/geo-math.js";

const EARTH_CIRCUMFERENCE_M = 40075016.686;
const TILE_PX = 256;
const FIELD_PX = 720;
const MAX_TILE_ZOOM = 14;
const MIN_SPAN_M = 2400;
const MAX_ASPECT = 1.55;
const TARGET_RELIEF = 0.34;
const MAX_CONTOURS = 60;
const VERTICAL_SCALES = [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10, 12];
const CONTOUR_INTERVALS_FT = [5, 10, 20, 40, 50, 100, 200, 250, 500, 1000];

const clamp = (value, min, max) => Math.max(min, Math.min(max, value));

/** Web Mercator position in 0..1, y running south. */
export function toMercator(lon, lat) {
  const s = Math.sin((lat * Math.PI) / 180);
  return [(lon + 180) / 360, 0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI)];
}

function mercatorLatitude(y) {
  return (Math.atan(Math.sinh(Math.PI * (1 - 2 * y))) * 180) / Math.PI;
}

/** The rectangle of ground to cut: the coordinates plus a margin. */
export function planBlock(lines, { margin = 0.09 } = {}) {
  let [minX, minY, maxX, maxY] = [Infinity, Infinity, -Infinity, -Infinity];
  for (const line of lines) {
    for (const [lon, lat] of line) {
      const [x, y] = toMercator(lon, lat);
      minX = Math.min(minX, x);
      maxX = Math.max(maxX, x);
      minY = Math.min(minY, y);
      maxY = Math.max(maxY, y);
    }
  }
  if (!Number.isFinite(minX)) {
    throw new Error("There is no geometry to draw a relief block around.");
  }

  const centerX = (minX + maxX) / 2;
  const centerY = (minY + maxY) / 2;
  const groundM =
    EARTH_CIRCUMFERENCE_M * Math.cos((mercatorLatitude(centerY) * Math.PI) / 180);
  const pad = Math.max(maxX - minX, maxY - minY) * margin * 2;
  const minSpan = MIN_SPAN_M / groundM;
  let width = Math.max(maxX - minX + pad, minSpan);
  let depth = Math.max(maxY - minY + pad, minSpan);
  width = Math.max(width, depth / MAX_ASPECT);
  depth = Math.max(depth, width / MAX_ASPECT);

  const scale = 2 / Math.max(width, depth);
  return {
    minX: centerX - width / 2,
    minY: centerY - depth / 2,
    width,
    depth,
    unitsX: width * scale,
    unitsZ: depth * scale,
    metersPerUnit: groundM / scale,
    toBlock(lon, lat) {
      const [x, y] = toMercator(lon, lat);
      return [(x - centerX) * scale, (y - centerY) * scale];
    },
  };
}

/** Pick a printed vertical scale and contour interval for the ground's relief. */
export function chooseScales(minM, maxM, metersPerUnit) {
  const reliefM = Math.max(maxM - minM, 1);
  const wanted = TARGET_RELIEF / (reliefM / metersPerUnit);
  const exaggeration =
    VERTICAL_SCALES.filter((step) => step <= wanted).at(-1) ?? VERTICAL_SCALES[0];
  const reliefFt = reliefM * M_TO_FT;
  const intervalFt =
    CONTOUR_INTERVALS_FT.find((step) => reliefFt / step <= MAX_CONTOURS) ??
    CONTOUR_INTERVALS_FT.at(-1);
  return { exaggeration, intervalFt };
}

/** Mapbox Terrain-RGB pixels to metres. */
export function decodeElevation(rgba, out = new Float32Array(rgba.length / 4)) {
  for (let i = 0, p = 0; i < out.length; i++, p += 4) {
    out[i] = -10000 + (rgba[p] * 65536 + rgba[p + 1] * 256 + rgba[p + 2]) * 0.1;
  }
  return out;
}

/** Separable box blur; two passes read as a gaussian. */
export function smooth(values, width, height, radius = 1, passes = 2) {
  let source = values;
  for (let pass = 0; pass < passes; pass++) {
    for (const [stepX, stepY] of [
      [1, 0],
      [0, 1],
    ]) {
      const target = new Float32Array(source.length);
      for (let y = 0; y < height; y++) {
        for (let x = 0; x < width; x++) {
          let sum = 0;
          for (let k = -radius; k <= radius; k++) {
            const sx = clamp(x + k * stepX, 0, width - 1);
            const sy = clamp(y + k * stepY, 0, height - 1);
            sum += source[sy * width + sx];
          }
          target[y * width + x] = sum / (radius * 2 + 1);
        }
      }
      source = target;
    }
  }
  return source;
}

/**
 * Standing water: elevation services flatten lakes to one exact height, which
 * open ground never holds across a whole neighbourhood.
 */
export function findWater(values, width, height, radius = 3) {
  const water = new Float32Array(values.length);
  for (let y = radius; y < height - radius; y++) {
    for (let x = radius; x < width - radius; x++) {
      const center = values[y * width + x];
      let flat = true;
      for (let k = -radius; flat && k <= radius; k++) {
        flat =
          Math.abs(values[(y + k) * width + x] - center) < 0.11 &&
          Math.abs(values[y * width + x + k] - center) < 0.11 &&
          Math.abs(values[(y + k) * width + x + k] - center) < 0.11 &&
          Math.abs(values[(y + k) * width + x - k] - center) < 0.11;
      }
      if (flat) {
        water[y * width + x] = 1;
      }
    }
  }
  return smooth(water, width, height, radius - 1, 1);
}

async function fetchTile(zoom, x, y, signal) {
  const response = await fetch(
    `https://api.mapbox.com/v4/mapbox.terrain-rgb/${zoom}/${x}/${y}.pngraw?access_token=${getMapboxToken()}`,
    { signal }
  );
  if (!response.ok) {
    throw new Error(`Elevation tile failed: HTTP ${response.status}`);
  }
  return createImageBitmap(await response.blob(), {
    colorSpaceConversion: "none",
    premultiplyAlpha: "none",
  });
}

async function readElevation(block, signal) {
  const span = Math.max(block.width, block.depth);
  const zoom = clamp(
    Math.floor(Math.log2(FIELD_PX / (span * TILE_PX))),
    5,
    MAX_TILE_ZOOM
  );
  const worldPx = TILE_PX * 2 ** zoom;
  const left = Math.floor(block.minX * worldPx);
  const top = Math.floor(block.minY * worldPx);
  const width = Math.max(2, Math.round(block.width * worldPx));
  const height = Math.max(2, Math.round(block.depth * worldPx));

  const canvas = new OffscreenCanvas(width, height);
  const context = canvas.getContext("2d", { willReadFrequently: true });
  const tiles = [];
  for (let ty = Math.floor(top / TILE_PX); ty * TILE_PX < top + height; ty++) {
    for (let tx = Math.floor(left / TILE_PX); tx * TILE_PX < left + width; tx++) {
      tiles.push(
        fetchTile(zoom, tx, ty, signal).then((bitmap) => {
          context.drawImage(bitmap, tx * TILE_PX - left, ty * TILE_PX - top);
          bitmap.close();
        })
      );
    }
  }
  await Promise.all(tiles);
  const { data } = context.getImageData(0, 0, width, height);
  return { width, height, meters: decodeElevation(data) };
}

/**
 * Load the ground under a block.
 *
 * `slopes` holds four channels per sample for the shader: the exaggerated
 * slope east and south, water, and a spare.
 */
export async function loadGround(block, { signal } = {}) {
  const raw = await readElevation(block, signal);
  const { width, height } = raw;
  const water = findWater(raw.meters, width, height);
  const meters = smooth(raw.meters, width, height);

  let [minM, maxM] = [Infinity, -Infinity];
  for (const value of meters) {
    minM = Math.min(minM, value);
    maxM = Math.max(maxM, value);
  }
  const { exaggeration, intervalFt } = chooseScales(minM, maxM, block.metersPerUnit);
  const rise = exaggeration / block.metersPerUnit;
  const stepX = block.unitsX / (width - 1);
  const stepZ = block.unitsZ / (height - 1);
  const slopes = new Float32Array(width * height * 4);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const at = y * width + x;
      const west = Math.max(x - 1, 0);
      const east = Math.min(x + 1, width - 1);
      const north = Math.max(y - 1, 0);
      const south = Math.min(y + 1, height - 1);
      slopes[at * 4] =
        ((meters[y * width + east] - meters[y * width + west]) * rise) /
        ((east - west) * stepX);
      slopes[at * 4 + 1] =
        ((meters[south * width + x] - meters[north * width + x]) * rise) /
        ((south - north) * stepZ);
      slopes[at * 4 + 2] = water[at];
    }
  }

  /** Elevation in metres at a block position. */
  const metersAt = (x, z) => {
    const fx = clamp((x / block.unitsX + 0.5) * (width - 1), 0, width - 1.001);
    const fz = clamp((z / block.unitsZ + 0.5) * (height - 1), 0, height - 1.001);
    const x0 = Math.floor(fx);
    const z0 = Math.floor(fz);
    const tx = fx - x0;
    const tz = fz - z0;
    const i = z0 * width + x0;
    return (
      (meters[i] * (1 - tx) + meters[i + 1] * tx) * (1 - tz) +
      (meters[i + width] * (1 - tx) + meters[i + width + 1] * tx) * tz
    );
  };

  const minFt = minM * M_TO_FT;
  // Count contours from a heavy one, so every fifth is still a round figure.
  const datumFt = Math.floor(minFt / (intervalFt * 5)) * intervalFt * 5;

  return {
    width,
    height,
    slopes,
    exaggeration,
    intervalFt,
    minFt,
    maxFt: maxM * M_TO_FT,
    top: (maxM - minM) * rise,
    /** A block height as a number of contour intervals above the datum. */
    levelOf: (y) => (minFt + (y / rise) * M_TO_FT - datumFt) / intervalFt,
    metersAt,
    heightAt: (x, z) => (metersAt(x, z) - minM) * rise,
    feetAt: (x, z) => metersAt(x, z) * M_TO_FT,
  };
}
