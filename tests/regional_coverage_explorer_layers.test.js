import assert from "node:assert/strict";
import test from "node:test";

import {
  applyCityVisitFeatureState,
  applyCountyVisitFeatureState,
  applyStateVisitFeatureState,
  buildCountyBorderColorExpression,
  buildCountyBorderWidthExpression,
  buildCountyFillColorExpression,
  buildCountyFillOpacityExpression,
  renderLevelLayers,
  updateStopLayerVisibility,
} from "../static/js/modules/regional-coverage-explorer/map-layers.js";
import * as RegionalCoverageExplorerState from "../static/js/modules/regional-coverage-explorer/state.js";
import MapStyles from "../static/js/modules/map-styles.js";
import { installThemeTokens } from "./helpers/theme-tokens.js";

let restoreTokens;
test.before(() => {
  restoreTokens = installThemeTokens();
  MapStyles.refreshMapStyles();
});
test.after(() => restoreTokens());

test.afterEach(() => {
  RegionalCoverageExplorerState.resetState();
});

test("county style expressions switch stopped styling on/off", () => {
  assert.deepEqual(buildCountyFillColorExpression(true), [
    "case",
    ["boolean", ["feature-state", "stopped"], false],
    "#7893a6",
    ["boolean", ["feature-state", "visited"], false],
    "#8fb1c8",
    "rgba(236, 226, 203, 0.02)",
  ]);
  assert.deepEqual(buildCountyFillOpacityExpression(true), [
    "case",
    ["boolean", ["feature-state", "stopped"], false],
    0.78,
    ["boolean", ["feature-state", "visited"], false],
    0.62,
    1,
  ]);
  assert.deepEqual(buildCountyBorderColorExpression(false), [
    "case",
    ["boolean", ["feature-state", "visited"], false],
    "#6e93ad",
    "rgba(236, 226, 203, 0.15)",
  ]);
  assert.deepEqual(buildCountyBorderWidthExpression(false), [
    "case",
    ["boolean", ["feature-state", "visited"], false],
    1.05,
    0.55,
  ]);
});

test("applyCountyVisitFeatureState clears source state and merges stop/visit flags", () => {
  const featureStateCalls = [];
  const removeCalls = [];
  const map = {
    getSource(id) {
      return id === "counties" ? { id } : null;
    },
    removeFeatureState(args) {
      removeCalls.push(args);
    },
    setFeatureState(target, state) {
      featureStateCalls.push({ target, state });
    },
  };

  applyCountyVisitFeatureState(
    map,
    { 1001: { firstVisit: "2024-01-01" }, "01003": { firstVisit: "2024-01-02" } },
    { "01003": { firstStop: "2024-01-02" }, 1005: { firstStop: "2024-01-03" } }
  );

  assert.deepEqual(removeCalls, [{ source: "counties" }]);

  const byId = Object.fromEntries(
    featureStateCalls.map((entry) => [entry.target.id, entry.state])
  );
  assert.deepEqual(byId, {
    "01001": { visited: true },
    "01003": { visited: true, stopped: true },
    "01005": { stopped: true },
  });
});

test("updateStopLayerVisibility rewrites county layer paint properties", () => {
  const paintCalls = [];
  const map = {
    getLayer(id) {
      return id === "counties-fill" || id === "counties-border";
    },
    setPaintProperty(id, property, value) {
      paintCalls.push([id, property, value]);
    },
  };

  RegionalCoverageExplorerState.setMap(map);
  RegionalCoverageExplorerState.setShowStoppedCounties(true);
  updateStopLayerVisibility();

  assert.equal(paintCalls.length, 4);
  assert.deepEqual(paintCalls[0], [
    "counties-fill",
    "fill-color",
    buildCountyFillColorExpression(true),
  ]);
  assert.deepEqual(paintCalls[2], [
    "counties-border",
    "line-color",
    buildCountyBorderColorExpression(true),
  ]);
});

test("applyStateVisitFeatureState sets percent completion per state", () => {
  const featureStateCalls = [];
  const map = {
    getSource(id) {
      return id === "states" ? { id } : null;
    },
    removeFeatureState() {},
    setFeatureState(target, state) {
      featureStateCalls.push({ target, state });
    },
  };

  applyStateVisitFeatureState(map, [
    {
      stateFips: "01",
      county: { visited: 3, total: 67, percent: 4.47 },
    },
    {
      stateFips: "02",
      county: { visited: 0, total: 29, percent: 0 },
    },
  ]);

  assert.deepEqual(featureStateCalls, [
    {
      target: { source: "states", id: "01" },
      state: { visited: true, percent: 4.47 },
    },
    {
      target: { source: "states", id: "02" },
      state: { visited: false, percent: 0 },
    },
  ]);
});

test("applyCityVisitFeatureState marks driven/stopped city IDs", () => {
  const calls = [];
  const clearCalls = [];
  const map = {
    getSource(id) {
      return id === "cities" ? { id } : null;
    },
    removeFeatureState(args) {
      clearCalls.push(args);
    },
    setFeatureState(target, state) {
      calls.push({ target, state });
    },
  };

  applyCityVisitFeatureState(
    map,
    {
      4805000: { firstVisit: "2025-01-01T00:00:00Z" },
      4807000: { firstVisit: "2025-02-01T00:00:00Z" },
    },
    {
      4807000: { firstStop: "2025-02-01T00:00:00Z" },
      4811000: { firstStop: "2025-03-01T00:00:00Z" },
    }
  );

  assert.deepEqual(clearCalls, [{ source: "cities" }]);

  const byId = Object.fromEntries(calls.map((entry) => [entry.target.id, entry.state]));
  assert.deepEqual(byId, {
    4805000: { visited: true },
    4807000: { visited: true, stopped: true },
    4811000: { stopped: true },
  });
});

test("the states view draws the state shapes from the county file", () => {
  const sources = {};
  const layers = [];
  RegionalCoverageExplorerState.setMap({
    getLayer: () => null,
    getSource: () => null,
    addSource: (id, source) => {
      sources[id] = source;
    },
    addLayer: (layer) => layers.push(layer.id),
  });
  const statesData = { type: "FeatureCollection", features: [] };
  RegionalCoverageExplorerState.setStatesData(statesData);

  renderLevelLayers("state");

  assert.equal(sources.states.data, statesData);
  assert.equal(sources.states.promoteId, "stateFips");
  assert.ok(layers.includes("states-fill"));
});
