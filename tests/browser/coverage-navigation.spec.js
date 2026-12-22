import { test, expect } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  await page.goto("/trips");
  await page.waitForFunction(() => window.fixtureReady);
});

test("End restores historical coverage without writing the live GPS preview", async ({
  page,
}) => {
  await page.evaluate(async () => {
    const { default: Navigator } = await import(
      "/static/js/modules/live-navigation/live-navigation-navigator.js"
    );
    document.body.insertAdjacentHTML(
      "beforeend",
      `
      <div id="nav-setup" class="hidden">
        <button id="nav-start-btn">Start</button>
        <div id="nav-setup-summary"></div>
      </div>
      <span id="nav-coverage-progress-value"></span>
      <button id="nav-end-btn">End</button>`
    );
    window.requests = [];
    window.api.request = async (path, options = {}) => {
      window.requests.push([options.method || "GET", path]);
      if (path === "/api/coverage/areas/test/streets/all?render_parts=true") {
        return {
          area_version: 1,
          coverage_revision: 2,
          features: ["driven", "undriven"].map((status, i) => ({
            type: "Feature",
            id: `street:${i}`,
            properties: {
              segment_id: "street",
              status,
              length_miles: 0.14,
              section_length_miles: 0.07,
              intervals: [[0, 0.5]],
            },
            geometry: {
              type: "LineString",
              coordinates: [
                [0.001 * i, 0],
                [0.001 * (i + 1), 0],
              ],
            },
          })),
        };
      }
      return {
        success: true,
        area: { area_version: 1, coverage_revision: 2, coverage_percentage: 50 },
      };
    };
    const controller = new Navigator();
    controller.ui.cacheElements();
    controller.bindUIEvents();
    controller.selectedAreaId = "test";
    controller.coverageBaseline = { percentage: 50, complete: false };
    controller.routeLoaded = true;
    controller.isNavigating = true;
    controller.state.transitionTo("navigating");
    await controller.coverage.loadSegments("test");
    controller.coverage.checkSegmentCoverage({ lon: 0.001, lat: 0, timestamp: 0 });
    controller.coverage.checkSegmentCoverage({ lon: 0.002, lat: 0, timestamp: 10000 });
  });
  await expect(page.locator("#nav-coverage-progress-value")).toHaveText("100%");
  await page.locator("#nav-end-btn").click();
  await expect(page.locator("#nav-coverage-progress-value")).toHaveText("50.0%");
  await expect(page.locator("#nav-start-btn")).toBeEnabled();
  expect(await page.evaluate(() => window.requests)).toEqual([
    ["GET", "/api/coverage/areas/test/streets/all?render_parts=true"],
    ["GET", "/api/coverage/areas/test"],
  ]);
});

test("the map distinguishes area miles from trip time and restores normal labels", async ({
  page,
}) => {
  const labels = await page.evaluate(async () => {
    const { default: initAtlasRail } = await import(
      "/static/js/modules/features/map/atlas-rail.js"
    );
    const { default: dataManager } = await import("/static/js/modules/data-manager.js");
    const rail = document.createElement("div");
    rail.id = "atlas-rail";
    for (const [id, title] of [
      ["distance", "Miles"],
      ["avg-speed", "Avg mph"],
      ["drive-time", "Time"],
    ]) {
      rail.insertAdjacentHTML(
        "beforeend",
        `
        <div><span id="figure-${id}"></span>
        <span class="atlas-figure-label">${title}</span></div>`
      );
    }
    document.body.append(rail);
    const cleanups = [];
    initAtlasRail({ registerCleanup: (fn) => cleanups.push(fn) });
    const read = () =>
      [...rail.querySelectorAll(".atlas-figure-label")].map((el) => el.textContent);
    const summary = {
      total_distance_miles: 270,
      avg_speed: 30,
      total_driving_time: "84:01",
    };
    dataManager._updateMetricsFromTripBundle({ trip_count: 232, summary }, true);
    const clipped = read();
    dataManager._updateMetricsFromTripBundle({ trip_count: 232, summary }, false);
    const full = read();
    cleanups.forEach((fn) => fn());
    return { clipped, full };
  });
  expect(labels.clipped).toEqual(["Area miles", "Trip avg mph", "Trip time"]);
  expect(labels.full).toEqual(["Miles", "Avg mph", "Time"]);
});
