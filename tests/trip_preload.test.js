import assert from "node:assert/strict";
import test from "node:test";
import {
  createCustomEventClass,
  createEventTarget,
  createStorageMock,
} from "./helpers/dom-fixtures.js";

globalThis.CustomEvent = createCustomEventClass();
globalThis.document = {
  ...createEventTarget(),
  body: null,
  getElementById: () => null,
  querySelector: () => null,
  querySelectorAll: () => [],
};
globalThis.localStorage = createStorageMock();
globalThis.sessionStorage = createStorageMock();
globalThis.window = {
  ...createEventTarget(),
  APP_SETTINGS_FLAGS: {},
  location: { href: "https://www.everystreet.me/map" },
  matchMedia: () => ({ matches: false }),
};
// Only the shape date-utils needs; no test here depends on the dates themselves.
globalThis.dayjs = (value) => {
  const date = {
    isValid: () => true,
    startOf: () => date,
    endOf: () => date,
    toDate: () => new Date(value),
    diff: () => 0,
  };
  return date;
};

const { default: apiClient } = await import("../static/js/modules/core/api-client.js");
const { default: store } = await import("../static/js/modules/core/store.js");
const { default: dataManager } = await import("../static/js/modules/data-manager.js");
const { default: metricsManager } = await import(
  "../static/js/modules/metrics-manager.js"
);
const { default: tripMapRenderer } = await import(
  "../static/js/modules/trip-map-renderer.js"
);

const DAY = { startDate: "2026-01-02", endDate: "2026-01-02" };
const bundle = { revision: "r1", trip_count: 0, trips: [], summary: {} };

function stubRequests(t) {
  const urls = [];
  t.mock.method(apiClient, "request", async (url) => {
    urls.push(url);
    return bundle;
  });
  t.mock.method(metricsManager, "updateTripsTableFromApi", () => {});
  const drawn = t.mock.method(tripMapRenderer, "setLayerData", async () => {});
  store.apiCache.clear();
  store.mapInitialized = true;
  return { urls, drawn };
}

test("trips requested while the map loads are drawn without a second request", async (t) => {
  const { urls, drawn } = stubRequests(t);
  store.updateFilters(DAY, { emit: false, syncUrl: false });

  dataManager.preloadTrips();
  await dataManager.fetchTrips();

  assert.deepEqual(drawn.mock.calls[0].arguments, ["trips", bundle]);
  assert.equal(urls.length, 1);
  assert.match(urls[0], /start_date=2026-01-02&end_date=2026-01-02&mode=display/);
});

test("a range picked while the map loads replaces the early request", async (t) => {
  const { urls, drawn } = stubRequests(t);
  store.updateFilters(DAY, { emit: false, syncUrl: false });
  dataManager.preloadTrips();
  store.updateFilters({ startDate: "2026-01-01" }, { emit: false, syncUrl: false });

  await dataManager.fetchTrips();

  assert.equal(drawn.mock.callCount(), 1);
  assert.equal(urls.length, 2);
  assert.match(urls[1], /start_date=2026-01-01&end_date=2026-01-02/);
});
