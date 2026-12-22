import assert from "node:assert/strict";
import test from "node:test";

import LiveNavigationGPS from "../static/js/modules/live-navigation/live-navigation-gps.js";
import LiveNavigationNavigator, {
  resolveLiveCoveragePercent,
} from "../static/js/modules/live-navigation/live-navigation-navigator.js";
import LiveNavigationState from "../static/js/modules/live-navigation/live-navigation-state.js";
import { NAV_STATES } from "../static/js/modules/live-navigation/live-navigation-config.js";
import LiveNavigationUI from "../static/js/modules/live-navigation/live-navigation-ui.js";

test("live navigation preserves an explicit zero GPS speed", () => {
  const gps = new LiveNavigationGPS();
  gps.lastPosition = { lat: 31.5, lon: -97.1 };
  gps.lastPositionTime = 1_000;

  const speed = gps.resolveSpeed({
    lat: 31.5001,
    lon: -97.1,
    speed: 0,
    timestamp: 2_000,
  });

  assert.equal(speed, 0);
});

test("live navigation retains confirmed coverage when segment truth is unavailable", () => {
  assert.equal(resolveLiveCoveragePercent(50, { totalLength: 0, percentage: 0 }), 50);
  assert.equal(
    resolveLiveCoveragePercent(50, { totalLength: 1_000, percentage: 55 }),
    55
  );
});

test("live navigation duration rounding carries sixty minutes into hours", () => {
  const ui = new LiveNavigationUI();
  assert.equal(ui.formatDuration(7_199), "2h 0min");
});

test("north is a heading and ISO time fixes yield speed without bridging an outage", () => {
  const gps = new LiveNavigationGPS();
  gps.resolveSpeed({ lon: 0, lat: 0, timestamp: "2026-01-01T12:00:00Z" });
  assert.equal(gps.resolveHeading({ lon: 0.001, lat: 0, heading: 0 }), 0);
  const speed = gps.resolveSpeed({
    lon: 0.001,
    lat: 0,
    timestamp: "2026-01-01T12:00:10Z",
  });
  assert.ok(Math.abs(speed - 11.12) < 0.01);
  assert.equal(
    gps.resolveSpeed({ lon: 1, lat: 0, timestamp: "2026-01-01T12:00:08Z" }),
    speed
  );
  assert.equal(gps.lastPosition.lon, 0.001);
  assert.equal(
    gps.resolveSpeed({ lon: 1, lat: 0, timestamp: "2026-01-01T12:10:08Z" }),
    null
  );
});

test("the smoothing window only includes accepted progress and cannot undo the speed limit", () => {
  const gps = new LiveNavigationGPS({ maxSpeedMps: 30 });
  gps.resetSmoothing(100, 0);
  const first = gps.smoothProgress(10000, 1000);
  assert.ok(first <= 130);
  assert.equal(gps.smoothProgress(10000, 1000), first);
  assert.equal(gps.smoothProgress(1, 2000), first);
  assert.ok(gps.smoothProgress(135, 3000) <= 135);
  assert.ok(gps.progressHistory.every((m) => m >= 100 && m <= 135));
  gps.smoothProgress(10, 4000);
  gps.smoothProgress(10, 5000);
  assert.equal(gps.smoothProgress(10, 6000), 10);
});

test("start and resume project onto road interiors between distant vertices", () => {
  const state = new LiveNavigationState();
  const road = [
    [0, 0],
    [0.02, 0],
  ];
  const start = state.findSmartStartPoint({ lon: 0.01, lat: 0 }, road);
  assert.equal(start.isAtStart, true);
  assert.deepEqual(start.point, [0.01, 0]);
  const ahead = state.findNearestPointAhead([0.01, 0], road, 0);
  assert.equal(ahead.t, 0.5);
  assert.equal(ahead.distance, 0);
});

test("a far-away projection onto the end cannot trigger arrival", () => {
  const state = new LiveNavigationState();
  state.transitionTo(NAV_STATES.ACTIVE_NAVIGATION);
  state.handleNavigationStateTransitions(300, 0, true, { distance: 130 });
  assert.equal(state.getState(), NAV_STATES.OFF_ROUTE);
  state.handleNavigationStateTransitions(300, 0, false, { distance: 47 });
  assert.equal(state.getState(), NAV_STATES.ACTIVE_NAVIGATION);
  state.handleNavigationStateTransitions(300, 0, false, { distance: 10 });
  assert.equal(state.getState(), NAV_STATES.ARRIVED);
});

test("an exact retrace advances along the return pass and draws only accepted mileage", () => {
  const nav = Object.create(LiveNavigationNavigator.prototype);
  nav.routeCoords = [
    [0, 0],
    [0.001, 0],
    [0.002, 0],
    [0.001, 0],
    [0, 0],
  ];
  nav.buildRouteMetrics();
  const positions = nav.routeCoords.map((point) => {
    nav.lastProjection = nav.findClosestPoint(point);
    return nav.lastProjection.along;
  });
  assert.deepEqual(positions, nav.routeDistances);
  assert.deepEqual(nav.progressLine(positions[1] / 2), [
    [0, 0],
    [0.0005, 0],
  ]);
  assert.deepEqual(nav.progressLine(nav.totalDistance), nav.routeCoords);
});

test("a nearly finished area reports remaining coverage until the last section is complete", () => {
  const ui = new LiveNavigationUI();
  ui.elements.coverageProgressValue = {};
  ui.updateCoverageProgress(99.9, 99.999, false);
  assert.equal(ui.elements.coverageProgressValue.textContent, "99.9%");
  ui.updateCoverageProgress(99.9, 100, true);
  assert.equal(ui.elements.coverageProgressValue.textContent, "100%");
});
