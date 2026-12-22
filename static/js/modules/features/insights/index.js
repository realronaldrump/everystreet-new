import { CONFIG } from "../../core/config.js";
import store from "../../core/store.js";
import { fetchMovement, loadAllData } from "../../insights/api.js";
import {
  defaultView,
  destroyCharts,
  pageOffset,
  renderHours,
  renderTrends,
} from "../../insights/charts.js";
import { deriveInsightsSnapshot } from "../../insights/derived-insights.js";
import {
  calculateDaysDiff,
  dateLabel,
  formatDate,
  getDateRange,
  parseCalendarDate,
} from "../../insights/formatters.js";
import { renderObservations, renderRecap } from "../../insights/metrics.js";
import {
  destroyTripModal,
  loadAndShowTripsForDrilldown,
  loadAndShowTripsForTimePeriod,
} from "../../insights/modal.js";
import {
  bindMovementControls,
  destroyMovementInsights,
  renderMovementInsights,
} from "../../insights/movement.js";
import { renderAllStorySections } from "../../insights/story-sections.js";
import dateManager from "../../ui/date-manager.js";
import { isAbortError, setStorage } from "../../utils.js";

export default async function initInsightsPage({ signal, cleanup } = {}) {
  const byId = (id) => document.getElementById(id);
  const root = byId("insights-page");
  const content = byId("insights-content");
  if (!root || !content || signal?.aborted) return;
  const status = byId("insights-status");
  const refresh = byId("insights-refresh");
  const streets = byId("recap-streets");
  const layout = byId("movement-layout");
  const mapStatus = byId("movement-status");
  const retry = byId("movement-retry");
  const life = new AbortController();
  const options = { signal: life.signal };
  let request;
  let movement;
  let model;
  let lastReport;
  let interval;
  let refreshMap = false;

  function teardown() {
    if (life.signal.aborted) return;
    life.abort();
    request?.abort();
    movement?.abort();
    clearInterval(interval);
    destroyTripModal();
    destroyCharts();
    destroyMovementInsights();
  }
  signal?.addEventListener("abort", teardown, { once: true });
  cleanup?.(teardown);

  function setStatus(message = "") {
    status.textContent = message;
    status.hidden = !message;
  }

  function resetMap() {
    movement?.abort();
    movement = null;
    destroyMovementInsights();
    layout.hidden = true;
    retry.hidden = true;
    mapStatus.textContent = "";
    byId("movement-method-note").textContent = "";
  }

  async function showMap() {
    if (!streets.open || !model || movement || content.hidden) return;
    movement = new AbortController();
    const active = movement.signal;
    retry.hidden = true;
    mapStatus.textContent = "Finding streets on your saved routes…";
    try {
      const payload = await fetchMovement(model.currentRange, active, refreshMap);
      if (active.aborted) return;
      layout.hidden = false;
      mapStatus.textContent = "";
      renderMovementInsights({
        ...payload,
        total_historical_trips: model.insights.total_trips,
      });
    } catch (error) {
      if (active.aborted || isAbortError(error)) return;
      resetMap();
      mapStatus.textContent =
        "The street map couldn’t load. Your trip totals are still available.";
      retry.hidden = false;
    }
  }

  function updateChart() {
    if (!model || model.snapshot.consistency.spanDays === 1) return;
    for (const button of root.querySelectorAll("[data-view],[data-measure]")) {
      const { view, measure } = button.dataset;
      button.setAttribute(
        "aria-pressed",
        String(view ? model.view === view : model.measure === measure)
      );
    }
    renderTrends(model);
  }

  async function load({ force = false, quiet = false } = {}) {
    if (
      life.signal.aborted ||
      (quiet &&
        (request ||
          document.hidden ||
          byId("tripDetailsModal")?.classList.contains("show")))
    )
      return;
    request?.abort();
    request = new AbortController();
    const active = request.signal;
    const range = { ...getDateRange(), asOf: formatDate(new Date()) };
    const same =
      model &&
      ["start", "end", "imei", "asOf"].every(
        (key) => model.currentRange[key] === range[key]
      );
    const span = calculateDaysDiff(range.start, range.end);
    if (!same) {
      model = null;
      lastReport = null;
      content.hidden = true;
      destroyCharts();
      destroyTripModal();
      resetMap();
      setStatus("Gathering your trips…");
    }
    for (const button of root.querySelectorAll("[data-recap-range]")) {
      const days = { today: 1, "last-week": 7, "last-month": 30 }[
        button.dataset.recapRange
      ];
      button.setAttribute(
        "aria-pressed",
        String(range.end === range.asOf && days === span)
      );
    }
    content.setAttribute("aria-busy", "true");
    refresh.disabled = true;
    try {
      if (
        !parseCalendarDate(range.start) ||
        !parseCalendarDate(range.end) ||
        range.start > range.end
      ) {
        setStatus("Choose a valid date range to explore your drives.");
        return;
      }
      const data = await loadAllData(range, active);
      if (active.aborted) return;
      const { insights, analytics } = data;
      if (!insights.total_trips) {
        content.hidden = true;
        model = null;
        resetMap();
        destroyCharts();
        setStatus(
          `No saved trips ${range.imei ? "for the vehicle chosen on Trips " : ""}on ${dateLabel(range.start, range.end)}.`
        );
        if (range.imei) {
          const everyVehicle = document.createElement("button");
          everyVehicle.type = "button";
          everyVehicle.className = "btn btn-secondary";
          everyVehicle.dataset.everyVehicle = "";
          everyVehicle.textContent = "Show every vehicle";
          status.append(everyVehicle);
        }
        return;
      }
      setStatus();
      // Keep focus, expanded places and scroll position on routine refreshes.
      const signature = JSON.stringify(insights);
      if (same && signature === lastReport) {
        if (force) {
          resetMap();
          refreshMap = true;
          void showMap();
        }
        return;
      }
      resetMap();
      refreshMap = force;
      const snapshot = deriveInsightsSnapshot({ ...data, currentRange: range });
      model = {
        ...data,
        snapshot,
        currentRange: range,
        view: model?.view ?? defaultView(span),
        measure: model?.measure ?? "distance",
        offset: 0,
      };
      renderRecap(insights, snapshot, range);
      renderObservations(insights, snapshot);
      renderAllStorySections(insights, snapshot);
      content.hidden = false;
      updateChart();
      if (span > 1) renderHours(analytics, snapshot.timeSignature);
      lastReport = signature;
      void showMap();
    } catch (error) {
      if (active.aborted || isAbortError(error)) return;
      console.error("Unable to load Insights", error);
      setStatus(
        content.hidden
          ? "Couldn’t load your trips. Try Refresh insights or choose another date range."
          : "Refresh failed. Showing the last available trip summary."
      );
    } finally {
      if (!active.aborted) {
        request = null;
        refresh.disabled = false;
        content.setAttribute("aria-busy", "false");
      }
    }
  }

  root.addEventListener(
    "click",
    (event) => {
      const button = event.target.closest("button");
      if (!button || button.disabled) return;
      const { recapRange, view, measure, page, day, hour, start, end, drilldown } =
        button.dataset;
      if (recapRange) {
        void dateManager.setRange(recapRange, { notify: false });
      } else if (button.id === "recap-calendar") {
        event.stopPropagation();
        byId("date-picker-trigger")?.click();
      } else if ("everyVehicle" in button.dataset) {
        setStorage(CONFIG.STORAGE_KEYS.selectedVehicle, null);
        store.updateFilters({ vehicle: null }, { source: "vehicle" });
      } else if (button === refresh) {
        void load({ force: true });
      } else if (button === retry) {
        refreshMap = true;
        void showMap();
      } else if (model && (view || measure || page)) {
        if (view) {
          model.view = view;
          model.offset = 0;
        }
        if (measure) model.measure = measure;
        if (page) model.offset = pageOffset(model.offset, page);
        updateChart();
      } else if (day != null || hour != null) {
        const type = day == null ? "hour" : hour == null ? "day" : "cell";
        void loadAndShowTripsForTimePeriod(type, Number(hour ?? day), Number(day));
      } else if (drilldown || start) {
        void loadAndShowTripsForDrilldown(drilldown, start ? { start, end } : {});
      }
    },
    options
  );

  bindMovementControls(life.signal);
  streets.addEventListener("toggle", showMap, options);
  document.addEventListener("filtersApplied", () => void load(), options);
  document.addEventListener(
    "historicalTripsUpdated",
    () => void load({ force: true }),
    options
  );
  document.addEventListener("themeChanged", updateChart, options);
  interval = setInterval(() => void load({ quiet: true }), 5 * 60 * 1000);
  await load();
  return cleanup ? undefined : teardown;
}
