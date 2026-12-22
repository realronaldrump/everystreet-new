/** Provisional navigation progress. Historical Bouncie processing owns persistence. */
import { MI_TO_M } from "../utils/geo-math.js";
import LiveNavigationAPI from "./live-navigation-api.js";
import { toXY } from "./live-navigation-geo.js";

// The Bouncie raw GPS buffer is 25 feet. All local XY distances are meters.
const BUFFER_METERS = 25 * 0.3048;
const AMBIGUITY_METERS = 0.75;

export function mergeIntervals(intervals, tolerance = 1e-9) {
  const result = [];
  for (const [start, end] of intervals
    .map(([a, b]) => [Math.max(0, a), Math.min(1, b)])
    .filter(([a, b]) => b > a)
    .sort((a, b) => a[0] - b[0])) {
    const low = start < tolerance ? 0 : start;
    const high = 1 - end < tolerance ? 1 : end;
    const last = result.at(-1);
    if (last && low <= last[1] + tolerance) last[1] = Math.max(last[1], high);
    else result.push([low, high]);
  }
  return result;
}
const fraction = (ranges) => ranges.reduce((sum, [a, b]) => sum + b - a, 0);

function traceCandidates(
  id,
  coordinates,
  previous,
  current,
  referenceLat,
  tolerance = BUFFER_METERS
) {
  const points = coordinates.map((point) => toXY(point, referenceLat));
  const a = toXY(previous, referenceLat),
    b = toXY(current, referenceLat);
  const length = Math.hypot(b.x - a.x, b.y - a.y);
  if (length < 2 || length > 500) return [];
  const ux = (b.x - a.x) / length,
    uy = (b.y - a.y) / length;
  const lengths = points
    .slice(1)
    .map((point, i) => Math.hypot(point.x - points[i].x, point.y - points[i].y));
  const total = lengths.reduce((sum, value) => sum + value, 0);
  if (!total) return [];
  let distance = 0;
  const candidates = [];
  for (let i = 0; i < lengths.length; i++) {
    const p = points[i],
      q = points[i + 1],
      edge = lengths[i];
    if (!edge || Math.abs((q.x - p.x) * ux + (q.y - p.y) * uy) < edge * Math.SQRT1_2) {
      distance += edge;
      continue;
    }
    const along = (p.x - a.x) * ux + (p.y - a.y) * uy;
    const across = (p.x - a.x) * -uy + (p.y - a.y) * ux;
    const deltaAlong = (q.x - p.x) * ux + (q.y - p.y) * uy;
    const deltaAcross = (q.x - p.x) * -uy + (q.y - p.y) * ux;
    let low = 0,
      high = 1;
    for (const [origin, delta, min, max] of [
      [along, deltaAlong, 0, length],
      [across, deltaAcross, -tolerance, tolerance],
    ]) {
      if (Math.abs(delta) < 1e-9) {
        if (origin < min || origin > max) high = -1;
      } else {
        const bounds = [(min - origin) / delta, (max - origin) / delta].sort(
          (x, y) => x - y
        );
        low = Math.max(low, bounds[0]);
        high = Math.min(high, bounds[1]);
      }
    }
    if (high > low) {
      const t0 = along + low * deltaAlong;
      const t1 = along + high * deltaAlong;
      const base = distance;
      candidates.push({
        id,
        start: Math.min(t0, t1),
        end: Math.max(t0, t1),
        slope: deltaAcross / deltaAlong,
        offset: (t) => across + ((t - along) / deltaAlong) * deltaAcross,
        position: (t) => (base + (edge * (t - along)) / deltaAlong) / total,
      });
    }
    distance += edge;
  }
  return candidates;
}

// Compare local signed offsets using the same breakpoints as the historical
// matcher. Previously driven streets still compete with their neighbors.
function winningIntervals(candidates) {
  const cuts = new Set(candidates.flatMap((c) => [c.start, c.end]));
  for (let i = 0; i < candidates.length; i++) {
    const a = candidates[i];
    for (let j = i + 1; j < candidates.length; j++) {
      const b = candidates[j];
      const low = Math.max(a.start, b.start);
      const high = Math.min(a.end, b.end);
      if (low >= high) continue;
      for (const sign of [-1, 1]) {
        const slope = a.slope + sign * b.slope;
        if (!slope) continue;
        const delta = a.offset(low) + sign * b.offset(low);
        for (const margin of [-AMBIGUITY_METERS, AMBIGUITY_METERS]) {
          const t = low + (margin - delta) / slope;
          if (low < t && t < high) cuts.add(t);
        }
      }
    }
  }
  const points = [...cuts].sort((a, b) => a - b);
  const result = new Map();
  for (let i = 1; i < points.length; i++) {
    const low = points[i - 1];
    const high = points[i];
    if (high - low < 1e-8) continue;
    const middle = (low + high) / 2;
    const offset = (c) => Math.abs(c.offset(middle));
    const [best, second] = candidates
      .filter((c) => c.start <= middle && middle <= c.end)
      .sort((a, b) => offset(a) - offset(b));
    if (!best || (second && offset(second) - offset(best) < AMBIGUITY_METERS)) continue;
    if (!result.has(best.id)) result.set(best.id, []);
    result
      .get(best.id)
      .push([best.position(low), best.position(high)].sort((a, b) => a - b));
  }
  return result;
}

export function traceIntervals(
  coordinates,
  previous,
  current,
  referenceLat,
  tolerance
) {
  const rows = traceCandidates(
    0,
    coordinates,
    previous,
    current,
    referenceLat,
    tolerance
  );
  return mergeIntervals(winningIntervals(rows).get(0) || []);
}

export default class LiveNavigationCoverage {
  constructor() {
    this.segmentIndex = new Map();
    this.undrivenSegmentIds = new Set();
    this.remainingSections = new Map();
    this.coveredIntervals = new Map();
    this.spatialGrid = new Map();
    this.loadRevision = 0;
    this.reset();
  }
  setCallbacks({ onMapUpdate, onCoverageUpdate, onCoverageIssue }) {
    this.onMapUpdate = onMapUpdate;
    this.onCoverageUpdate = onCoverageUpdate;
    this.onCoverageIssue = onCoverageIssue;
  }
  async loadSegments(areaId) {
    this.reset();
    const revision = this.loadRevision;
    this.selectedAreaId = areaId;
    try {
      const data = await LiveNavigationAPI.fetchCoverageSegments(areaId);
      if (revision !== this.loadRevision) return;
      this.coverageRevision = data.coverage_revision;
      this.areaVersion = data.area_version;
      for (const feature of data.features) {
        const p = feature.properties;
        if (!p?.segment_id || p.status === "undriveable") continue;
        // A section's geometry is already clipped. Its parent's intervals and
        // full length must never be applied again to the individual section.
        if (!(p.section_length_miles > 0) || this.segmentIndex.has(feature.id))
          continue;
        this.segmentIndex.set(feature.id, feature);
        this.totalSegmentLength += p.section_length_miles * MI_TO_M;
      }
      this.referenceLat =
        this.segmentIndex.values().next().value?.geometry.coordinates[0][1] ?? 0;
      for (const feature of this.segmentIndex.values()) {
        const points = feature.geometry.coordinates.map((point) =>
          toXY(point, this.referenceLat)
        );
        const xs = points.map((point) => point.x),
          ys = points.map((point) => point.y);
        for (
          let x = Math.floor(Math.min(...xs) / 160);
          x <= Math.floor(Math.max(...xs) / 160);
          x++
        ) {
          for (
            let y = Math.floor(Math.min(...ys) / 160);
            y <= Math.floor(Math.max(...ys) / 160);
            y++
          ) {
            const key = `${x},${y}`;
            if (!this.spatialGrid.has(key)) this.spatialGrid.set(key, new Set());
            this.spatialGrid.get(key).add(feature.id);
          }
        }
      }
      this.discardPreview();
    } catch (error) {
      if (revision === this.loadRevision) {
        this.reset();
        this.onCoverageIssue?.({
          message: `Coverage preview is unavailable: ${error.message}`,
        });
      }
    }
  }
  discardPreview() {
    this.undrivenSegmentIds.clear();
    this.remainingSections.clear();
    this.coveredIntervals.clear();
    this.previous = null;
    this.drivenSegmentLength = 0;
    this.liveCoverageIncrease = 0;
    this.sessionSegmentsCompleted = 0;
    for (const [id, feature] of this.segmentIndex) {
      const p = feature.properties;
      if (p.status === "driven") {
        this.drivenSegmentLength += p.section_length_miles * MI_TO_M;
      } else {
        this.undrivenSegmentIds.add(id);
        const count = this.remainingSections.get(p.segment_id) || 0;
        this.remainingSections.set(p.segment_id, count + 1);
      }
    }
    this.onMapUpdate?.({ type: "init", features: [...this.segmentIndex.values()] });
    this.onCoverageUpdate?.(this.getCoverageStats());
  }
  checkSegmentCoverage(position) {
    if (!this.segmentIndex.size) return;
    const current = [position.lon, position.lat];
    const stamp = position.timestamp ?? Date.now();
    const time = typeof stamp === "string" ? Date.parse(stamp) : stamp;
    if (
      !Number.isFinite(time) ||
      !current.every(Number.isFinite) ||
      Math.abs(current[0]) > 180 ||
      Math.abs(current[1]) > 90 ||
      (Number.isFinite(position.accuracy) && position.accuracy > 50)
    ) {
      this.previous = null;
      return;
    }
    const previous = this.previous;
    if (previous && time <= previous.time) return;
    this.previous = { coordinates: current, time };
    if (!previous || time - previous.time > 120000) return;
    const a = toXY(previous.coordinates, this.referenceLat),
      b = toXY(current, this.referenceLat);
    const length = Math.hypot(b.x - a.x, b.y - a.y);
    if (length > 500 || length * 1000 > 70 * (time - previous.time)) return;
    if (length < 2) {
      this.previous = previous;
      return;
    }
    const candidates = new Set();
    for (
      let x = Math.floor((Math.min(a.x, b.x) - BUFFER_METERS) / 160);
      x <= Math.floor((Math.max(a.x, b.x) + BUFFER_METERS) / 160);
      x++
    ) {
      for (
        let y = Math.floor((Math.min(a.y, b.y) - BUFFER_METERS) / 160);
        y <= Math.floor((Math.max(a.y, b.y) + BUFFER_METERS) / 160);
        y++
      ) {
        for (const id of this.spatialGrid.get(`${x},${y}`) || []) candidates.add(id);
      }
    }
    const completed = [];
    const choices = [...candidates].flatMap((id) =>
      traceCandidates(
        id,
        this.segmentIndex.get(id).geometry.coordinates,
        previous.coordinates,
        current,
        this.referenceLat
      )
    );
    for (const [id, pieces] of winningIntervals(choices)) {
      if (!this.undrivenSegmentIds.has(id)) continue;
      const feature = this.segmentIndex.get(id);
      const old = this.coveredIntervals.get(id) || [];
      const meters = feature.properties.section_length_miles * MI_TO_M;
      if (fraction(pieces) * meters < Math.min(1, meters / 2)) continue;
      const next = mergeIntervals([...old, ...pieces], Math.min(0.05, 1 / meters));
      const gain = Math.max(0, fraction(next) - fraction(old)) * meters;
      this.coveredIntervals.set(id, next);
      this.drivenSegmentLength += gain;
      this.liveCoverageIncrease += gain;
      if (fraction(next) >= 1 - 1e-9) {
        this.undrivenSegmentIds.delete(id);
        const parent = feature.properties.segment_id;
        const remaining = this.remainingSections.get(parent) - 1;
        this.remainingSections.set(parent, remaining);
        if (remaining === 0) this.sessionSegmentsCompleted++;
        completed.push(id);
      }
    }
    if (completed.length)
      this.onMapUpdate?.({ type: "segments-driven", segmentIds: completed });
    this.onCoverageUpdate?.(this.getCoverageStats());
  }
  getCoverageStats() {
    const complete = this.totalSegmentLength > 0 && this.undrivenSegmentIds.size === 0;
    return {
      complete,
      percentage: complete
        ? 100
        : this.totalSegmentLength
          ? Math.min(100, (this.drivenSegmentLength / this.totalSegmentLength) * 100)
          : 0,
      drivenLength: this.drivenSegmentLength,
      totalLength: this.totalSegmentLength,
      sessionIncrease: this.liveCoverageIncrease,
      sessionSegments: this.sessionSegmentsCompleted,
      provisional: true,
    };
  }
  reset() {
    this.loadRevision++;
    this.selectedAreaId = null;
    this.coverageRevision = null;
    this.areaVersion = null;
    this.segmentIndex.clear();
    this.spatialGrid.clear();
    this.totalSegmentLength = 0;
    this.discardPreview();
  }
  destroy() {
    this.setCallbacks({});
    this.reset();
  }
}
