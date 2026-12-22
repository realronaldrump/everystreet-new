/**
 * The relief block: a rectangle of real ground with ink strokes on it, turned
 * by hand. Frames are drawn only while something is moving.
 */

import { ensureLibraries, getLoadedLibrary } from "../core/library-loader.js";
import { readToken, toMapColor } from "../core/theme-tokens.js";
import {
  GROUND_FRAGMENT,
  GROUND_VERTEX,
  STROKE_FRAGMENT,
  STROKE_VERTEX,
  WALL_FRAGMENT,
  WALL_VERTEX,
} from "./shaders.js";
import { layStrokes, STROKE_KIND } from "./strokes.js";

const MESH_STEPS = 300;
const BASE = -0.16;
const FOV = 24;
const HOME_VIEW = { yaw: -0.5, pitch: 0.66, zoom: 1, panX: 0, panZ: 0 };
const PITCH_RANGE = [0.3, 1.45];
const ZOOM_RANGE = [1, 9];
const INKING_SECONDS = 2.6;
const PICK_CELL = 0.05;
const PICK_REACH_PX = 10;
const DRAG_SLOP_PX = 4;

const clamp = (value, min, max) => Math.max(min, Math.min(max, value));
const easeOut = (t) => 1 - (1 - clamp(t, 0, 1)) ** 3;

/** A theme token as three 0..1 channels. */
function readInk(name) {
  const context = new OffscreenCanvas(1, 1).getContext("2d");
  context.fillStyle = toMapColor(readToken(name));
  context.fillRect(0, 0, 1, 1);
  return [...context.getImageData(0, 0, 1, 1).data.slice(0, 3)].map((v) => v / 255);
}

/** The sheet of ground: vertices carry height, the texture carries slope. */
function groundGeometry(THREE, block, ground) {
  const longest = Math.max(block.unitsX, block.unitsZ);
  const columns = Math.round((MESH_STEPS * block.unitsX) / longest);
  const rows = Math.round((MESH_STEPS * block.unitsZ) / longest);
  const heights = new Float32Array((columns + 1) * (rows + 1));
  const positions = new Float32Array(heights.length * 3);
  const uvs = new Float32Array(heights.length * 2);
  const levels = new Float32Array(heights.length);
  for (let row = 0; row <= rows; row++) {
    for (let column = 0; column <= columns; column++) {
      const at = row * (columns + 1) + column;
      const u = column / columns;
      const v = row / rows;
      const x = (u - 0.5) * block.unitsX;
      const z = (v - 0.5) * block.unitsZ;
      heights[at] = ground.heightAt(x, z);
      positions.set([x, heights[at], z], at * 3);
      uvs.set([u, v], at * 2);
      levels[at] = ground.levelOf(heights[at]);
    }
  }
  const indices = [];
  for (let row = 0; row < rows; row++) {
    for (let column = 0; column < columns; column++) {
      const a = row * (columns + 1) + column;
      const c = a + columns + 1;
      indices.push(a, c, a + 1, a + 1, c, c + 1);
    }
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(positions, 3));
  geometry.setAttribute("uv", new THREE.BufferAttribute(uvs, 2));
  geometry.setAttribute("level", new THREE.BufferAttribute(levels, 1));
  geometry.setIndex(indices);

  // Strokes sit on the drawn sheet, not on the finer elevation under it.
  const heightAt = (x, z) => {
    const fx = clamp((x / block.unitsX + 0.5) * columns, 0, columns - 1e-4);
    const fz = clamp((z / block.unitsZ + 0.5) * rows, 0, rows - 1e-4);
    const column = Math.floor(fx);
    const row = Math.floor(fz);
    const tx = fx - column;
    const tz = fz - row;
    const a = row * (columns + 1) + column;
    const c = a + columns + 1;
    return tx + tz <= 1
      ? heights[a] + (heights[a + 1] - heights[a]) * tx + (heights[c] - heights[a]) * tz
      : heights[c + 1] +
          (heights[c] - heights[c + 1]) * (1 - tx) +
          (heights[a + 1] - heights[c + 1]) * (1 - tz);
  };
  return { geometry, heightAt };
}

/** The four edges of the sheet, in order around the block. */
function rimOf(block, heightAt) {
  const steps = 160;
  const [x, z] = [block.unitsX / 2, block.unitsZ / 2];
  const corners = [
    [-x, z, x, z, [0, 0, 1]],
    [x, z, x, -z, [1, 0, 0]],
    [x, -z, -x, -z, [0, 0, -1]],
    [-x, -z, -x, z, [-1, 0, 0]],
  ];
  return corners.map(([x0, z0, x1, z1, normal]) => ({
    normal,
    points: Array.from({ length: steps + 1 }, (_, i) => {
      const px = x0 + ((x1 - x0) * i) / steps;
      const pz = z0 + ((z1 - z0) * i) / steps;
      return [px, heightAt(px, pz), pz];
    }),
  }));
}

/** Enough of the block's surface to frame it: a coarse grid and the feet. */
function outlineOf(block, heightAt) {
  const steps = 16;
  const points = [];
  for (let i = 0; i <= steps; i++) {
    for (let j = 0; j <= steps; j++) {
      const x = (i / steps - 0.5) * block.unitsX;
      const z = (j / steps - 0.5) * block.unitsZ;
      points.push([x, heightAt(x, z), z]);
    }
  }
  for (const x of [-block.unitsX / 2, block.unitsX / 2]) {
    for (const z of [-block.unitsZ / 2, block.unitsZ / 2]) {
      points.push([x, BASE, z]);
    }
  }
  return points;
}

function wallGeometry(THREE, rim) {
  const positions = [];
  const depths = [];
  const normals = [];
  const indices = [];
  for (const { points, normal } of rim) {
    const start = positions.length / 3;
    for (const point of points) {
      positions.push(...point, ...point);
      depths.push(0, 1);
      normals.push(...normal, ...normal);
    }
    for (let i = 0; i < points.length - 1; i++) {
      const a = start + i * 2;
      indices.push(a, a + 1, a + 2, a + 2, a + 1, a + 3);
    }
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.Float32BufferAttribute(positions, 3));
  geometry.setAttribute("depth", new THREE.Float32BufferAttribute(depths, 1));
  geometry.setAttribute("normal", new THREE.Float32BufferAttribute(normals, 3));
  geometry.setIndex(indices);
  return geometry;
}

/** Ink outline: the rim, the four corner edges, and the foot of the block. */
function frameStrokes(rim) {
  const ends = [];
  const marks = [];
  const add = (from, to, foot) => {
    ends.push(...from, ...to);
    marks.push(0, STROKE_KIND.frame, -1, foot);
  };
  for (const { points } of rim) {
    points.slice(1).forEach((point, i) => {
      add(points[i], point, 0);
    });
    add(points[0], points[0], 2);
    add(points[0], points.at(-1), 1);
  }
  return { ends: new Float32Array(ends), marks: new Float32Array(marks) };
}

function strokeGeometry(THREE, layers) {
  const total = layers.reduce((sum, layer) => sum + layer.marks.length / 4, 0);
  const ends = new Float32Array(total * 6);
  const marks = new Float32Array(total * 4);
  let at = 0;
  for (const layer of layers) {
    ends.set(layer.ends, at * 6);
    marks.set(layer.marks, at * 4);
    at += layer.marks.length / 4;
  }
  const geometry = new THREE.InstancedBufferGeometry();
  geometry.instanceCount = total;
  geometry.setAttribute(
    "corner",
    new THREE.Float32BufferAttribute([0, -1, 1, -1, 0, 1, 1, 1], 2)
  );
  geometry.setIndex([0, 1, 2, 2, 1, 3]);
  const pairs = new THREE.InstancedInterleavedBuffer(ends, 6);
  geometry.setAttribute("a", new THREE.InterleavedBufferAttribute(pairs, 3, 0));
  geometry.setAttribute("b", new THREE.InterleavedBufferAttribute(pairs, 3, 3));
  geometry.setAttribute("stroke", new THREE.InstancedBufferAttribute(marks, 4));
  return geometry;
}

/** Buckets of stroke pieces by ground position, for pointing at a street. */
function indexPieces({ ends, marks }) {
  const cells = new Map();
  for (let i = 0; i < marks.length / 4; i++) {
    const x = Math.floor((ends[i * 6] + ends[i * 6 + 3]) / 2 / PICK_CELL);
    const z = Math.floor((ends[i * 6 + 2] + ends[i * 6 + 5]) / 2 / PICK_CELL);
    const key = `${x}:${z}`;
    if (cells.has(key)) {
      cells.get(key).push(i);
    } else {
      cells.set(key, [i]);
    }
  }
  return cells;
}

/**
 * @param {HTMLCanvasElement} canvas
 * @param {object} options
 * @param {Record<string, string>} options.inks token names for `driven`,
 *   `undriven`, and `fresh`
 * @param {number[]} options.widths driven, undriven, undriveable, frame, in px
 * @param {(view: object) => void} [options.onFrame] after each drawn frame
 * @param {(hit: object | null) => void} [options.onPoint] stroke under the pointer
 */
export async function createReliefScene(
  canvas,
  { inks, widths, signal, onFrame, onPoint }
) {
  await ensureLibraries(["three"]);
  signal?.throwIfAborted();
  const THREE = getLoadedLibrary("three");

  const renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias: true });
  renderer.setClearColor(0x000000, 0);
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(FOV, 1, 0.1, 60);
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

  const uniform = (value) => ({ value });
  const shared = {
    uView: uniform(new THREE.Matrix4()),
    uSize: uniform(new THREE.Vector2(1, 1)),
    uRise: uniform(0),
    uBase: uniform(BASE),
    uPixel: uniform(1),
    uNight: uniform(1),
    uSurvey: uniform(0),
    uInked: uniform(0),
    uFresh: uniform(0),
    uHover: uniform(-10),
    uWidths: uniform(new THREE.Vector4(...widths)),
    uLight: uniform(new THREE.Vector3(-0.62, 0.6, -0.5).normalize()),
    uPaper: uniform(new THREE.Vector3()),
    uInk: uniform(new THREE.Vector3()),
    uWater: uniform(new THREE.Vector3()),
    uDriven: uniform(new THREE.Vector3()),
    uUndriven: uniform(new THREE.Vector3()),
    uFreshInk: uniform(new THREE.Vector3()),
    uSlopes: uniform(null),
  };
  const material = (vertexShader, fragmentShader, extra = {}) =>
    new THREE.RawShaderMaterial({
      glslVersion: THREE.GLSL3,
      vertexShader,
      fragmentShader,
      uniforms: shared,
      ...extra,
    });
  const groundMaterial = material(GROUND_VERTEX, GROUND_FRAGMENT, {
    polygonOffset: true,
    polygonOffsetFactor: 1,
    polygonOffsetUnits: 2,
  });
  const wallMaterial = material(WALL_VERTEX, WALL_FRAGMENT, { side: THREE.DoubleSide });
  // Halo, plain ink, driven ink, then driven ink showing through a ridge.
  const passes = [0, 1, 2, 3].map((pass) =>
    material(STROKE_VERTEX, STROKE_FRAGMENT, {
      uniforms: { ...shared, uPass: uniform(pass) },
      transparent: true,
      depthWrite: false,
      depthFunc: pass === 3 ? THREE.GreaterDepth : THREE.LessEqualDepth,
      side: THREE.DoubleSide,
    })
  );

  let model = null;
  let frame = 0;
  let lastTime = 0;
  let entrance = null;
  let hovered = null;
  let standoff = 1;
  let destroyed = false;
  const size = { width: 1, height: 1 };
  const view = { ...HOME_VIEW };
  const goal = { ...HOME_VIEW };
  const spin = { yaw: 0, pitch: 0 };

  function readTheme() {
    const set = (name, token) => shared[name].value.set(...readInk(token));
    set("uPaper", "--manual-paper");
    set("uInk", "--manual-ink");
    set("uWater", "--manual-navy");
    set("uDriven", inks.driven);
    set("uUndriven", inks.undriven);
    set("uFreshInk", inks.fresh);
    shared.uNight.value = document.documentElement.classList.contains("light-mode")
      ? 0
      : 1;
    invalidate();
  }

  const right = new THREE.Vector3();
  const up = new THREE.Vector3();
  const forward = new THREE.Vector3();
  const target = new THREE.Vector3();
  const corner = new THREE.Vector3();

  /** Stand back exactly far enough to keep the whole block in the frame. */
  function placeCamera() {
    const { ground, outline } = model;
    const top = ground.top * shared.uRise.value;
    forward.set(
      Math.sin(view.yaw) * Math.cos(view.pitch),
      -Math.sin(view.pitch),
      -Math.cos(view.yaw) * Math.cos(view.pitch)
    );
    right.set(Math.cos(view.yaw), 0, Math.sin(view.yaw));
    up.crossVectors(right, forward);

    const tanV = Math.tan((FOV * Math.PI) / 360);
    const tanH = tanV * camera.aspect;
    const middle = (top + BASE) / 2;
    let [low, high] = [Infinity, -Infinity];
    const seen = outline.map(([x, y, z]) => {
      corner.set(x, (y > 0 ? y * shared.uRise.value : y) - middle, z);
      const at = [corner.dot(right), corner.dot(up), corner.dot(forward)];
      low = Math.min(low, at[1]);
      high = Math.max(high, at[1]);
      return at;
    });
    const lift = (low + high) / 2;
    let distance = 0;
    for (const [x, y, away] of seen) {
      distance = Math.max(
        distance,
        Math.abs(x) / tanH - away,
        Math.abs(y - lift) / tanV - away
      );
    }
    distance = (distance * 1.05) / view.zoom;
    standoff = distance;
    const near = 1 / view.zoom;
    target
      .set(view.panX, middle, view.panZ)
      .addScaledVector(up, lift * near)
      .addScaledVector(forward, -distance);
    camera.position.copy(target);
    camera.up.copy(up);
    camera.lookAt(target.add(forward));
    camera.updateMatrixWorld();
    shared.uView.value.multiplyMatrices(
      camera.projectionMatrix,
      camera.matrixWorldInverse
    );
  }

  /** Block position to canvas pixels. */
  function toScreen(x, y, z) {
    corner.set(x, y * shared.uRise.value, z).project(camera);
    return [
      ((corner.x + 1) / 2) * size.width,
      ((1 - corner.y) / 2) * size.height,
      corner.z,
    ];
  }

  /** The ground under a canvas position, or null when it misses the block. */
  function groundAt(px, py) {
    const { block, sheetAt } = model;
    corner
      .set((px / size.width) * 2 - 1, 1 - (py / size.height) * 2, 0.5)
      .unproject(camera)
      .sub(camera.position)
      .normalize();
    const origin = camera.position;
    const above = (t) => {
      const x = origin.x + corner.x * t;
      const z = origin.z + corner.z * t;
      if (Math.abs(x) > block.unitsX / 2 || Math.abs(z) > block.unitsZ / 2) {
        return null;
      }
      return origin.y + corner.y * t - sheetAt(x, z) * shared.uRise.value;
    };
    const reach = 3 / view.zoom + 1;
    const middle = origin.length();
    let previous = null;
    for (let t = Math.max(0.1, middle - reach); t < middle + reach; t += 0.01) {
      const gap = above(t);
      if (gap !== null && gap <= 0 && previous !== null) {
        return [origin.x + corner.x * t, origin.z + corner.z * t];
      }
      previous = gap;
    }
    return null;
  }

  function strokeAt(px, py) {
    const hit = groundAt(px, py);
    if (!hit) {
      return null;
    }
    const { ends, marks } = model.laid;
    const cellX = Math.floor(hit[0] / PICK_CELL);
    const cellZ = Math.floor(hit[1] / PICK_CELL);
    let best = null;
    let nearest = PICK_REACH_PX;
    for (let x = cellX - 1; x <= cellX + 1; x++) {
      for (let z = cellZ - 1; z <= cellZ + 1; z++) {
        for (const i of model.cells.get(`${x}:${z}`) ?? []) {
          const [ax, ay] = toScreen(ends[i * 6], ends[i * 6 + 1], ends[i * 6 + 2]);
          const [bx, by] = toScreen(ends[i * 6 + 3], ends[i * 6 + 4], ends[i * 6 + 5]);
          const [dx, dy] = [bx - ax, by - ay];
          const t = clamp(
            ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy || 1),
            0,
            1
          );
          const away = Math.hypot(px - ax - dx * t, py - ay - dy * t);
          if (away < nearest) {
            nearest = away;
            best = marks[i * 4 + 2];
          }
        }
      }
    }
    return best;
  }

  function step(now) {
    frame = 0;
    if (destroyed || !model) {
      return;
    }
    const dt = Math.min((now - lastTime) / 1000, 0.05);
    lastTime = now;
    let moving = false;

    if (entrance) {
      const t = (now - entrance.start) / 1000;
      shared.uRise.value = easeOut(t / 1.1);
      shared.uSurvey.value =
        model.levels[0] +
        (model.levels[1] - model.levels[0]) * easeOut((t - 0.15) / 1.5);
      const inked = clamp((t - 0.7) / INKING_SECONDS, 0, 1);
      setInkedValue(
        entrance.from + (entrance.to - entrance.from) * inked,
        entrance.fresh * (1 - inked)
      );
      moving = true;
      if (inked >= 1 && t > 1.7) {
        entrance = null;
      }
    }

    if (!drag.active && (Math.abs(spin.yaw) > 0.02 || Math.abs(spin.pitch) > 0.02)) {
      goal.yaw += spin.yaw * dt;
      goal.pitch = clamp(goal.pitch + spin.pitch * dt, ...PITCH_RANGE);
      spin.yaw *= Math.exp(-dt * 4);
      spin.pitch *= Math.exp(-dt * 4);
      moving = true;
    }
    const follow = reducedMotion.matches ? 1 : 1 - Math.exp(-dt * 11);
    for (const key of Object.keys(view)) {
      const gap = goal[key] - view[key];
      if (Math.abs(gap) > 1e-4) {
        view[key] += gap * follow;
        moving = true;
      } else {
        view[key] = goal[key];
      }
    }

    placeCamera();
    renderer.render(scene, camera);
    onFrame?.({ yaw: view.yaw, zoom: view.zoom, inked: shared.uInked.value });
    if (moving) {
      invalidate();
    }
  }

  function invalidate() {
    if (!frame && !destroyed && model) {
      frame = requestAnimationFrame((now) => {
        if (now - lastTime > 100) {
          lastTime = now - 16;
        }
        step(now);
      });
    }
  }

  function setInkedValue(value, fresh) {
    shared.uInked.value = value;
    shared.uFresh.value = fresh;
  }

  function setHover(number, event) {
    if (number === hovered && !event) {
      return;
    }
    hovered = number;
    shared.uHover.value = number ?? -10;
    canvas.classList.toggle("is-pointing", number !== null);
    onPoint?.(
      number === null
        ? null
        : { stroke: model.strokes[number], x: event.offsetX, y: event.offsetY }
    );
    invalidate();
  }

  function zoomBy(factor, px = size.width / 2, py = size.height / 2) {
    const next = clamp(goal.zoom * factor, ...ZOOM_RANGE);
    const applied = next / goal.zoom;
    const hit = factor > 1 ? groundAt(px, py) : null;
    if (hit) {
      goal.panX = hit[0] + (goal.panX - hit[0]) / applied;
      goal.panZ = hit[1] + (goal.panZ - hit[1]) / applied;
    } else if (applied < 1) {
      const home = next <= 1.001 ? 0 : applied;
      goal.panX *= home;
      goal.panZ *= home;
    }
    goal.zoom = next;
    invalidate();
  }

  /** Slide the block with the pointer: the ground follows the hand. */
  function pan(dx, dy) {
    const { unitsX, unitsZ } = model.block;
    const perPixel = (2 * Math.tan((FOV * Math.PI) / 360) * standoff) / size.height;
    const across = dx * perPixel;
    const deep = (dy * perPixel) / Math.sin(view.pitch);
    const [sin, cos] = [Math.sin(view.yaw), Math.cos(view.yaw)];
    goal.panX = clamp(goal.panX - across * cos + deep * sin, -unitsX / 2, unitsX / 2);
    goal.panZ = clamp(goal.panZ - across * sin - deep * cos, -unitsZ / 2, unitsZ / 2);
    invalidate();
  }

  // --- Turning by hand -----------------------------------------------------
  const drag = { active: false, moved: false, pointers: new Map(), time: 0 };

  function onPointerDown(event) {
    if (!model || event.button > 0) {
      return;
    }
    canvas.setPointerCapture(event.pointerId);
    drag.pointers.set(event.pointerId, [event.offsetX, event.offsetY]);
    drag.active = true;
    drag.moved = false;
    drag.travel = 0;
    drag.time = event.timeStamp;
    spin.yaw = 0;
    spin.pitch = 0;
  }

  function onPointerMove(event) {
    if (!model) {
      return;
    }
    const last = drag.pointers.get(event.pointerId);
    if (!last) {
      if (event.pointerType === "mouse") {
        setHover(strokeAt(event.offsetX, event.offsetY), event);
      }
      return;
    }
    const [dx, dy] = [event.offsetX - last[0], event.offsetY - last[1]];
    if (drag.pointers.size === 2) {
      const other = [...drag.pointers].find(([id]) => id !== event.pointerId)[1];
      const before = Math.hypot(last[0] - other[0], last[1] - other[1]);
      const after = Math.hypot(event.offsetX - other[0], event.offsetY - other[1]);
      zoomBy(after / (before || 1), other[0], other[1]);
      pan(dx / 2, dy / 2);
      drag.moved = true;
    } else {
      drag.travel += Math.hypot(dx, dy);
      if (drag.travel > DRAG_SLOP_PX) {
        drag.moved = true;
        setHover(null, event);
        if (event.shiftKey) {
          pan(dx, dy);
        } else {
          goal.yaw -= dx * 0.0065;
          goal.pitch = clamp(goal.pitch + dy * 0.005, ...PITCH_RANGE);
          const dt = Math.max((event.timeStamp - drag.time) / 1000, 0.008);
          spin.yaw = clamp((-dx * 0.0065) / dt, -3, 3);
          spin.pitch = 0;
        }
        invalidate();
      }
    }
    drag.time = event.timeStamp;
    drag.pointers.set(event.pointerId, [event.offsetX, event.offsetY]);
  }

  function onPointerEnd(event) {
    if (!drag.pointers.delete(event.pointerId)) {
      return;
    }
    drag.active = drag.pointers.size > 0;
    if (event.timeStamp - drag.time > 80 || reducedMotion.matches) {
      spin.yaw = 0;
    }
    if (!drag.moved && event.type === "pointerup") {
      setHover(strokeAt(event.offsetX, event.offsetY), event);
    }
    invalidate();
  }

  function onWheel(event) {
    // A bare wheel scrolls the page; pinching or holding a modifier zooms.
    if (!model || !(event.ctrlKey || event.metaKey)) {
      return;
    }
    event.preventDefault();
    zoomBy(Math.exp(-event.deltaY * 0.01), event.offsetX, event.offsetY);
  }

  function onKeyDown(event) {
    const moves = {
      ArrowLeft: () => {
        goal.yaw += 0.25;
      },
      ArrowRight: () => {
        goal.yaw -= 0.25;
      },
      ArrowUp: () => {
        goal.pitch = clamp(goal.pitch + 0.12, ...PITCH_RANGE);
      },
      ArrowDown: () => {
        goal.pitch = clamp(goal.pitch - 0.12, ...PITCH_RANGE);
      },
      "+": () => zoomBy(1.5),
      "=": () => zoomBy(1.5),
      "-": () => zoomBy(1 / 1.5),
      0: resetView,
    };
    if (!model || event.metaKey || event.ctrlKey || !moves[event.key]) {
      return;
    }
    event.preventDefault();
    moves[event.key]();
    invalidate();
  }

  function resetView() {
    const turns = Math.round((goal.yaw - HOME_VIEW.yaw) / (Math.PI * 2));
    Object.assign(goal, HOME_VIEW, { yaw: HOME_VIEW.yaw + turns * Math.PI * 2 });
    invalidate();
  }

  const listeners = new AbortController();
  const listen = (type, handler, options = {}) =>
    canvas.addEventListener(type, handler, { signal: listeners.signal, ...options });
  listen("pointerdown", onPointerDown);
  listen("pointermove", onPointerMove);
  listen("pointerup", onPointerEnd);
  listen("pointercancel", onPointerEnd);
  listen("pointerleave", (event) => model && !drag.active && setHover(null, event));
  listen("dblclick", (event) => zoomBy(2, event.offsetX, event.offsetY));
  listen("wheel", onWheel, { passive: false });
  listen("keydown", onKeyDown);
  document.addEventListener("themeChanged", readTheme, { signal: listeners.signal });

  const observer = new ResizeObserver(() => {
    const { clientWidth, clientHeight } = canvas;
    if (!clientWidth || !clientHeight) {
      return;
    }
    const ratio = Math.min(window.devicePixelRatio || 1, 2);
    Object.assign(size, { width: clientWidth, height: clientHeight });
    renderer.setPixelRatio(ratio);
    renderer.setSize(clientWidth, clientHeight, false);
    shared.uPixel.value = ratio;
    shared.uSize.value.set(clientWidth * ratio, clientHeight * ratio);
    camera.aspect = clientWidth / clientHeight;
    camera.updateProjectionMatrix();
    invalidate();
  });
  observer.observe(canvas);
  readTheme();

  function clearModel() {
    cancelAnimationFrame(frame);
    frame = 0;
    for (const child of [...scene.children]) {
      scene.remove(child);
    }
    for (const item of model?.disposables ?? []) {
      item.dispose();
    }
    model = null;
    hovered = null;
    shared.uHover.value = -10;
  }

  return {
    /**
     * Put a block on the table.
     * @param {object} next
     * @param {object} next.block from planBlock()
     * @param {object} next.ground from loadGround()
     * @param {object[]} next.strokes
     * @param {number[]} next.span the first and last ink value
     * @param {number} next.fresh how far back the newest ink still shows
     */
    show({ block, ground, strokes, span, fresh }) {
      clearModel();
      const { geometry, heightAt } = groundGeometry(THREE, block, ground);
      const rim = rimOf(block, heightAt);
      const laid = layStrokes(strokes, block, heightAt);
      const lines = strokeGeometry(THREE, [laid, frameStrokes(rim)]);
      const walls = wallGeometry(THREE, rim);
      const texture = new THREE.DataTexture(
        Uint16Array.from(ground.slopes, THREE.DataUtils.toHalfFloat),
        ground.width,
        ground.height,
        THREE.RGBAFormat,
        THREE.HalfFloatType
      );
      texture.minFilter = THREE.LinearFilter;
      texture.magFilter = THREE.LinearFilter;
      texture.needsUpdate = true;
      shared.uSlopes.value = texture;

      const meshes = [
        new THREE.Mesh(geometry, groundMaterial),
        new THREE.Mesh(walls, wallMaterial),
        ...passes.map((pass) => new THREE.Mesh(lines, pass)),
      ];
      meshes.forEach((mesh, order) => {
        mesh.frustumCulled = false;
        mesh.renderOrder = order;
        scene.add(mesh);
      });

      model = {
        block,
        ground,
        strokes,
        laid,
        sheetAt: heightAt,
        outline: outlineOf(block, heightAt),
        cells: indexPieces(laid),
        levels: [ground.levelOf(0) - 1, ground.levelOf(ground.top) + 1],
        disposables: [geometry, walls, lines, texture],
      };
      const [from, to] = span;
      Object.assign(goal, HOME_VIEW);
      if (reducedMotion.matches) {
        Object.assign(view, HOME_VIEW);
        shared.uRise.value = 1;
        shared.uSurvey.value = model.levels[1];
        setInkedValue(to, 0);
      } else {
        Object.assign(view, HOME_VIEW, { yaw: HOME_VIEW.yaw - 0.55, pitch: 1.05 });
        shared.uRise.value = 0;
        entrance = {
          start: performance.now(),
          from,
          to,
          fresh,
        };
      }
      lastTime = performance.now();
      invalidate();
    },
    /** Show the block as inked up to `value`; `fresh` tints the newest strokes. */
    setInked(value, fresh = 0) {
      if (!model) {
        return;
      }
      if (entrance) {
        entrance = null;
        shared.uRise.value = 1;
        shared.uSurvey.value = model.levels[1];
      }
      setInkedValue(value, fresh);
      invalidate();
    },
    /** Canvas pixels for a ground position, for labels and markers. */
    locate(x, z) {
      return model ? toScreen(x, model.sheetAt(x, z), z) : null;
    },
    zoomBy,
    resetView,
    destroy() {
      destroyed = true;
      listeners.abort();
      observer.disconnect();
      clearModel();
      for (const item of [groundMaterial, wallMaterial, ...passes, renderer]) {
        item.dispose();
      }
    },
  };
}
