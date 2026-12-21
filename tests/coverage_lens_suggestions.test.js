import assert from "node:assert/strict";
import test from "node:test";

import store from "../static/js/modules/core/store.js";
import createCoverageLens from "../static/js/modules/features/map/lens-coverage.js";
import { utils } from "../static/js/modules/utils.js";

test("the coverage lens follows a new map center and ignores stale responses", async () => {
  const oldDocument = globalThis.document;
  const oldMap = store.map;
  const oldFetch = utils.fetchWithRetry;
  const oldStorage = utils.getStorage;
  const cleanups = [];
  const listeners = new Map();
  const locations = [];
  const list = {
    replaceChildren() {
      this.count = (this.count || 0) + 1;
    },
  };
  const elements = {
    "streets-location": { value: "area" },
    "coverage-suggestions-block": {},
    "coverage-suggestions": list,
    "coverage-suggestions-hint": {},
  };
  const doc = new EventTarget();
  doc.getElementById = (id) => elements[id] || null;
  doc.querySelectorAll = () => [];
  let center = { lat: 37, lng: -96 };
  let releaseFirst;
  try {
    globalThis.document = doc;
    utils.getStorage = () => ({ undriven: true });
    store.map = {
      getCenter: () => center,
      on: (name, handler) => listeners.set(name, handler),
      off: (name) => listeners.delete(name),
    };
    utils.fetchWithRetry = async (url) => {
      locations.push(new URL(url, "https://example.com").searchParams);
      if (locations.length === 1) {
        await new Promise((resolve) => {
          releaseFirst = resolve;
        });
      }
      return { status: "no_streets", message: "No nearby streets" };
    };
    const lens = createCoverageLens({ registerCleanup: (fn) => cleanups.push(fn) });
    lens.activate();
    center = { lat: 39.3892, lng: -107.2156 };
    listeners.get("moveend")();
    await new Promise(setImmediate);
    releaseFirst();
    await new Promise(setImmediate);
    assert.equal(locations.length, 2);
    assert.equal(locations[1].get("current_lat"), "39.389200");
    assert.equal(locations[1].get("current_lon"), "-107.215600");
    assert.equal(list.count, 1);
    lens.deactivate();
    listeners.get("moveend")();
    assert.equal(locations.length, 2);
  } finally {
    cleanups.forEach((fn) => fn());
    utils.fetchWithRetry = oldFetch;
    utils.getStorage = oldStorage;
    globalThis.document = oldDocument;
    store.map = oldMap;
  }
  assert.equal(listeners.size, 0);
});
