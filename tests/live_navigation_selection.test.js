import assert from "node:assert/strict";
import test from "node:test";

import LiveNavigationAPI from "../static/js/modules/live-navigation/live-navigation-api.js";
import LiveNavigationNavigator from "../static/js/modules/live-navigation/live-navigation-navigator.js";

const originalWindow = global.window;
const originalLocation = global.location;

function createWindowMock({ search = "", storedArea = null } = {}) {
  const storage = new Map();
  if (storedArea !== null) {
    storage.set("liveNavigationAreaId", storedArea);
  }

  return {
    location: {
      href: `https://www.everystreet.me/live-navigation${search}`,
      search,
      pathname: "/live-navigation",
      hash: "",
    },
    history: {
      replaceState() {},
    },
    localStorage: {
      getItem(key) {
        return storage.has(key) ? storage.get(key) : null;
      },
      setItem(key, value) {
        storage.set(key, String(value));
      },
      removeItem(key) {
        storage.delete(key);
      },
    },
  };
}

test.beforeEach(() => {
  global.window = createWindowMock();
  global.location = global.window.location;
});

test.afterEach(() => {
  global.window = originalWindow;
  global.location = originalLocation;
});

test("clearPersistedAreaSelection removes stale selection from storage and URL", () => {
  global.window = createWindowMock({
    search: "?areaId=stale-area&autoStart=true",
    storedArea: "stale-area",
  });
  global.location = global.window.location;

  let replacedPath = null;
  global.window.history.replaceState = (_state, _title, nextPath) => {
    replacedPath = nextPath;
  };

  LiveNavigationNavigator.prototype.clearPersistedAreaSelection.call({}, "stale-area");

  assert.equal(global.window.localStorage.getItem("liveNavigationAreaId"), null);
  assert.equal(replacedPath, "/live-navigation?autoStart=true");
});

test("applyInitialSelection invalidates stale area ids before route loading", async () => {
  global.window = createWindowMock({ search: "?areaId=stale-area" });
  global.location = global.window.location;

  const calls = {
    invalidated: null,
    loaded: 0,
  };

  const fake = {
    coverageAreas: [{ id: "valid-area", display_name: "Valid Area" }],
    selectedAreaId: null,
    selectedAreaName: null,
    ui: {
      setAreaSelectValue() {},
      getSelectedAreaName() {
        return "";
      },
    },
    findCoverageAreaById: LiveNavigationNavigator.prototype.findCoverageAreaById,
    invalidateSelectedArea(id, payload) {
      calls.invalidated = { id, payload };
    },
    loadRoute: async () => {
      calls.loaded += 1;
    },
  };

  await LiveNavigationNavigator.prototype.applyInitialSelection.call(fake);

  assert.deepEqual(calls.invalidated, {
    id: "stale-area",
    payload: { message: "Selected coverage area is no longer available." },
  });
  assert.equal(calls.loaded, 0);
});

test("loadRoute auto-generates when selected area has no optimal route", async () => {
  const originalFetchCoverageArea = LiveNavigationAPI.fetchCoverageArea;
  const originalFetchOptimalRouteGpx = LiveNavigationAPI.fetchOptimalRouteGpx;

  let gpxFetches = 0;
  let autoGenerateCalls = 0;

  LiveNavigationAPI.fetchCoverageArea = async () => ({
    success: true,
    area: { id: "area-1" },
    has_optimal_route: false,
  });
  LiveNavigationAPI.fetchOptimalRouteGpx = async () => {
    gpxFetches += 1;
    return "";
  };

  const fake = {
    selectedAreaId: "area-1",
    routeLoaded: false,
    ui: {
      setSetupStatus() {},
      setNavStatus() {},
      setLoadRouteLoading() {},
      setStartEnabled() {},
      resetGuidanceUI() {},
    },
    autoGenerateRoute: async () => {
      autoGenerateCalls += 1;
    },
    map: {
      clearRouteLayers() {},
    },
  };

  try {
    await LiveNavigationNavigator.prototype.loadRoute.call(fake);
    assert.equal(autoGenerateCalls, 1);
    assert.equal(gpxFetches, 0);
  } finally {
    LiveNavigationAPI.fetchCoverageArea = originalFetchCoverageArea;
    LiveNavigationAPI.fetchOptimalRouteGpx = originalFetchOptimalRouteGpx;
  }
});

function activeNavigator() {
  global.window.matchMedia = () => ({ matches: false });
  const controller = new LiveNavigationNavigator();
  controller.routeLoaded = true;
  controller.selectedAreaId = "area";
  controller.isNavigating = true;
  controller.ui.elements.coverageProgressValue = {};
  controller.ui.elements.startBtn = {};
  controller.ui.elements.setupStatus = { style: {} };
  return controller;
}

test("ending navigation discards provisional credit and reloads changed history", async (t) => {
  const controller = activeNavigator();
  const road = {
    type: "Feature",
    id: "a",
    geometry: {
      type: "LineString",
      coordinates: [
        [-107, 39],
        [-106.999, 39],
      ],
    },
    properties: { segment_id: "a", section_length_miles: 0.054, status: "undriven" },
  };
  let loads = 0;
  t.mock.method(LiveNavigationAPI, "fetchCoverageSegments", async () => {
    loads++;
    const extra = {
      ...road,
      id: "b",
      properties: {
        ...road.properties,
        segment_id: "b",
        status: "driven",
      },
    };
    return {
      features: loads === 1 ? [road] : [road, extra],
      area_version: 1,
      coverage_revision: loads,
    };
  });
  t.mock.method(LiveNavigationAPI, "fetchCoverageArea", async () => ({
    coverage_percentage: 50,
    coverage_revision: 2,
    area_version: 1,
  }));
  await controller.coverage.loadSegments("area");
  controller.coverage.checkSegmentCoverage({ lon: -107, lat: 39, timestamp: 1000 });
  controller.coverage.checkSegmentCoverage({
    lon: -106.999,
    lat: 39,
    timestamp: 10000,
  });
  assert.equal(controller.coverage.getCoverageStats().sessionSegments, 1);

  await controller.endNavigation();
  assert.equal(controller.isNavigating, false);
  assert.equal(controller.coverage.getCoverageStats().sessionIncrease, 0);
  assert.equal(controller.coverage.getCoverageStats().percentage, 50);
  assert.equal(controller.ui.elements.coverageProgressValue.textContent, "50.0%");
  assert.equal(controller.ui.elements.startBtn.disabled, false);
  assert.equal(loads, 2);
});

test("an offline stop resets the preview without losing confirmed progress", async (t) => {
  const controller = activeNavigator();
  controller.coverageBaseline = { percentage: 42, complete: false };
  controller.coverage.previous = { coordinates: [-107, 39], time: 1234 };
  t.mock.method(LiveNavigationAPI, "fetchCoverageArea", async () => {
    throw new Error("offline");
  });
  await controller.endNavigation();
  assert.equal(controller.coverage.previous, null);
  assert.equal(controller.ui.elements.coverageProgressValue.textContent, "42.0%");
  assert.equal(controller.ui.elements.startBtn.disabled, false);
  assert.match(controller.ui.elements.setupStatus.textContent, /refresh/i);
});

test("a late End response cannot replace the next area's baseline", async (t) => {
  const controller = activeNavigator();
  let resolveRequest;
  t.mock.method(
    LiveNavigationAPI,
    "fetchCoverageArea",
    () =>
      new Promise((resolve) => {
        resolveRequest = resolve;
      })
  );
  const pending = controller.endNavigation();
  controller.selectedAreaId = "next";
  controller.coverageBaseline = { percentage: 12, complete: false };
  resolveRequest({ coverage_percentage: 100, is_complete: true });
  await pending;
  assert.equal(controller.coverageBaseline.percentage, 12);
});

test("a location error cannot bridge the previous GPS fix into the next session", async (t) => {
  const controller = activeNavigator();
  controller.ui.elements.navStatus = { style: {} };
  controller.coverage.previous = { coordinates: [-107, 39], time: 1234 };
  t.mock.method(LiveNavigationAPI, "fetchCoverageArea", async () => ({
    coverage_percentage: 0,
    coverage_revision: null,
  }));
  await controller.handleGeolocationError(new Error("Location request timeout."));
  assert.equal(
    controller.ui.elements.navStatus.textContent,
    "Location request timeout."
  );
  assert.equal(controller.coverage.previous, null);
  assert.equal(controller.isNavigating, false);
});
