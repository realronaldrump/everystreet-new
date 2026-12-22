/**
 * DataManager - API Data Fetching Module
 *
 * This module handles:
 * - Fetching trip, street, and metrics data from APIs
 * - Caching and abort handling
 * - Loading indicator management
 * - Triggering layer updates after data loads
 *
 * Data flow:
 * 1. Fetch data from API
 * 2. Store in state.mapLayers[layerName].layer
 * 3. Call layerManager.updateMapLayer() to render
 * 4. Emit events for other modules to respond
 */

import { CONFIG } from "./core/config.js";
import state from "./core/store.js";
import layerManager from "./layer-manager.js";
import metricsManager from "./metrics-manager.js";
import tripMapRenderer from "./trip-map-renderer.js";
import loadingManager from "./ui/loading-manager.js";
import notificationManager from "./ui/notifications.js";
import { DateUtils, isAbortError, utils } from "./utils.js";

// ============================================================
// Data Manager
// ============================================================

const dataManager = {
  _earlyTripBundle: null,

  _readCoverageTripClipPreference() {
    const key = CONFIG.STORAGE_KEYS.mapTripsWithinCoverageOnly;
    const stored = utils.getStorage(key, null);
    if (typeof stored === "boolean") {
      return stored;
    }
    if (stored === "true") {
      return true;
    }
    if (stored === "false") {
      return false;
    }
    return globalThis?.window?.APP_SETTINGS_FLAGS?.mapTripsWithinCoverageOnly === true;
  },

  isCoverageTripClipPreferenceEnabled() {
    return this._readCoverageTripClipPreference();
  },

  getCoverageTripClipState() {
    const selectedLocationId = String(
      utils.getStorage(CONFIG.STORAGE_KEYS.selectedLocation) || ""
    ).trim();
    const preferenceEnabled = this._readCoverageTripClipPreference();
    return {
      enabled: Boolean(preferenceEnabled && selectedLocationId),
      preferenceEnabled: Boolean(preferenceEnabled),
      areaId: selectedLocationId || null,
    };
  },

  _tripBundleUrl() {
    const { start, end } = DateUtils.getCachedDateRange();
    const params = new URLSearchParams({
      start_date: start,
      end_date: end,
      mode: "display",
    });
    const coverageClip = this.getCoverageTripClipState();
    if (coverageClip.enabled && coverageClip.areaId) {
      params.set("coverage_area_id", coverageClip.areaId);
      params.set("clip_to_coverage", "true");
    }
    return `${CONFIG.API.tripMapBundle}?${params}`;
  },

  async _requestTripBundle(url) {
    performance.mark?.("trip-map:trips:fetch-start");
    const bundle = await utils.fetchWithRetry(
      url,
      {},
      CONFIG.API.retryAttempts,
      CONFIG.API.cacheTime,
      "fetchTrips"
    );
    performance.mark?.("trip-map:trips:fetch-end");
    performance.measure?.(
      "trip-map:trips:fetch",
      "trip-map:trips:fetch-start",
      "trip-map:trips:fetch-end"
    );
    return bundle;
  },

  /**
   * Request the trips while the map itself is still loading. The next
   * fetchTrips() for the same trips draws this response.
   */
  preloadTrips() {
    const url = this._tripBundleUrl();
    const request = this._requestTripBundle(url);
    request.catch(() => {}); // fetchTrips() reports the failure.
    this._earlyTripBundle = { url, request };
  },

  /**
   * Fetch trips data and update the trips layer
   * @returns {Promise<Object|null>} GeoJSON FeatureCollection or null
   */
  async fetchTrips() {
    if (!state.mapInitialized) {
      return null;
    }

    loadingManager.show("Reading your trip archive…", {
      blocking: false,
      compact: true,
    });

    try {
      const url = this._tripBundleUrl();
      const clipped = this.getCoverageTripClipState().enabled;
      loadingManager.updateMessage("Gathering recorded routes…");

      const early = this._earlyTripBundle;
      this._earlyTripBundle = null;
      const bundle = await (early?.url === url
        ? early.request
        : this._requestTripBundle(url));

      if (!this._coerceTripMapBundle(bundle)) {
        console.error("Trip bundle validation failed:", bundle);
        notificationManager.show("Failed to load valid trip map data", "danger");
        return null;
      }

      loadingManager.updateMessage(
        `Drawing ${Number(bundle.trip_count || 0).toLocaleString()} recorded trips…`
      );
      await tripMapRenderer.setLayerData("trips", bundle);

      document.dispatchEvent(
        new CustomEvent("tripsDataLoaded", {
          detail: {
            featureCount: bundle.trip_count,
            bundle,
            renderer: "mapbox",
          },
        })
      );

      this._updateMetricsFromTripBundle(bundle, clipped);
      return bundle;
    } catch (error) {
      if (isAbortError(error)) {
        return null;
      }
      notificationManager.show("Failed to load trips", "danger");
      return null;
    } finally {
      loadingManager.hide();
    }
  },

  /**
   * Fetch matched trips data and update the layer
   * @returns {Promise<Object|null>} GeoJSON FeatureCollection or null
   */
  async fetchMatchedTrips() {
    if (!state.mapInitialized) {
      return null;
    }

    loadingManager.pulse("Loading matched trips...");

    try {
      const { start, end } = DateUtils.getCachedDateRange();
      const params = new URLSearchParams({
        start_date: start,
        end_date: end,
        mode: "matched",
      });
      const coverageClip = this.getCoverageTripClipState();
      if (coverageClip.enabled && coverageClip.areaId) {
        params.set("coverage_area_id", coverageClip.areaId);
        params.set("clip_to_coverage", "true");
      }

      const bundle = await utils.fetchWithRetry(
        `${CONFIG.API.tripMapBundle}?${params}`,
        {},
        CONFIG.API.retryAttempts,
        CONFIG.API.cacheTime,
        "fetchMatchedTrips"
      );

      if (this._coerceTripMapBundle(bundle)) {
        await tripMapRenderer.setLayerData("matchedTrips", bundle);
        document.dispatchEvent(
          new CustomEvent("matchedTripsDataLoaded", {
            detail: {
              featureCount: bundle.trip_count,
              bundle,
              renderer: "mapbox",
            },
          })
        );
        return bundle;
      }

      return null;
    } catch (error) {
      if (isAbortError(error)) {
        return null;
      }
      console.error("Error fetching matched trips:", error);
      return null;
    }
  },

  _coerceTripMapBundle(data) {
    return Boolean(
      data &&
        typeof data === "object" &&
        typeof data.revision === "string" &&
        Array.isArray(data.trips) &&
        Number.isFinite(Number(data.trip_count))
    );
  },

  _updateMetricsFromTripBundle(bundle, clippedToArea) {
    const summary = bundle?.summary || {};
    const metrics = {
      clippedToArea,
      totalTrips: Number(bundle?.trip_count || 0),
      totalDistanceMiles: Number(summary.total_distance_miles || 0),
      avgDistanceMiles: Number(summary.avg_distance_miles || 0),
      avgStartTime: summary.avg_start_time || "--:--",
      totalDrivingTime: summary.total_driving_time || "--:--",
      avgSpeed: Number(summary.avg_speed || 0),
      maxSpeed: Number(summary.max_speed || 0),
    };
    metricsManager.updateTripsTableFromApi(metrics);
    const detail = {
      source: "tripMapBundle",
      updatedAt: Date.now(),
      totals: {
        totalTrips: metrics.totalTrips,
        totalDistanceMiles: metrics.totalDistanceMiles,
        avgSpeed: metrics.avgSpeed,
        maxSpeed: metrics.maxSpeed,
      },
      metrics,
    };
    // Late-created listeners (atlas rail) read the last detail from state.
    state.lastMetricsDetail = detail;
    document.dispatchEvent(new CustomEvent("metricsUpdated", { detail }));
  },

  /**
   * Normalize a layer name to match known map layer keys.
   * @private
   */
  _normalizeLayerName(layerName) {
    if (!layerName) {
      return null;
    }
    const name = String(layerName).trim();
    if (state.mapLayers?.[name]) {
      return name;
    }
    return null;
  },

  /**
   * Generic street data fetcher to avoid duplication.
   * Uses a loading flag on state to prevent concurrent duplicate requests.
   * @private
   */
  async _fetchStreets(layerKey, loadedFlag, status, label) {
    const selectedLocationId = utils.getStorage(CONFIG.STORAGE_KEYS.selectedLocation);

    if (!selectedLocationId || !state.mapInitialized || state[loadedFlag]) {
      return null;
    }

    // Set flag immediately to prevent concurrent duplicate calls (race condition fix)
    state[loadedFlag] = true;

    loadingManager.pulse(`Loading ${label}...`);

    try {
      // Split partial streets before filtering, so a gap never paints its entire parent.
      const params = new URLSearchParams({ render_parts: "true" });
      if (status) params.set("status", status);
      const data = await utils.fetchWithRetry(
        CONFIG.API.coverageAreaAllStreets(selectedLocationId, params.toString()),
        {},
        CONFIG.API.retryAttempts,
        CONFIG.API.cacheTime,
        `fetch${layerKey.charAt(0).toUpperCase() + layerKey.slice(1)}`
      );

      if (data?.type === "FeatureCollection") {
        state.mapLayers[layerKey].layer = data;
        await layerManager.updateMapLayer(layerKey, data);
        return data;
      }

      // Data was invalid, reset flag
      state[loadedFlag] = false;
      return null;
    } catch (error) {
      state[loadedFlag] = false;
      if (isAbortError(error)) {
        return null;
      }
      console.error(`Error fetching ${label}:`, error);
      return null;
    }
  },

  async fetchUndrivenStreets() {
    const streets = await this._fetchStreets(
      "undrivenStreets",
      "undrivenStreetsLoaded",
      "undriven",
      "undriven streets"
    );
    return streets;
  },

  async fetchDrivenStreets() {
    const streets = await this._fetchStreets(
      "drivenStreets",
      "drivenStreetsLoaded",
      "driven",
      "driven streets"
    );
    return streets;
  },

  async fetchAllStreets() {
    const streets = await this._fetchStreets(
      "allStreets",
      "allStreetsLoaded",
      undefined,
      "all streets"
    );
    return streets;
  },

  /**
   * Fetch metrics/analytics data
   * @returns {Promise<Object|null>}
   */
  async fetchMetrics() {
    if (this.getCoverageTripClipState().enabled) {
      return null;
    }

    try {
      const { start, end } = DateUtils.getCachedDateRange();
      const params = new URLSearchParams({ start_date: start, end_date: end });

      const data = await utils.fetchWithRetry(
        `${CONFIG.API.tripMetrics}?${params}`,
        {},
        CONFIG.API.retryAttempts,
        CONFIG.API.cacheTime,
        "fetchMetrics"
      );

      if (data) {
        const totalTrips = Number.parseInt(data.total_trips ?? 0, 10) || 0;
        const totalDistanceMiles = Number.parseFloat(data.total_distance ?? 0) || 0;
        const avgSpeed = Number.parseFloat(data.avg_speed ?? 0) || 0;
        const maxSpeed = Number.parseFloat(data.max_speed ?? 0) || 0;
        const avgDistanceMiles = Number.parseFloat(data.avg_distance ?? 0) || 0;
        const avgStartTime = data.avg_start_time ?? "--:--";
        const totalDrivingTime = data.total_driving_time ?? "--:--";

        const metrics = {
          totalTrips,
          totalDistanceMiles,
          avgDistanceMiles,
          avgStartTime,
          totalDrivingTime,
          avgSpeed,
          maxSpeed,
        };

        metricsManager.updateTripsTableFromApi(metrics);

        const detail = {
          source: "dataManager",
          updatedAt: Date.now(),
          totals: { totalTrips, totalDistanceMiles, avgSpeed, maxSpeed },
          metrics,
        };
        state.lastMetricsDetail = detail;
        document.dispatchEvent(new CustomEvent("metricsUpdated", { detail }));
        return detail;
      }

      return data;
    } catch (error) {
      if (isAbortError(error)) {
        return null;
      }
      console.error("Error fetching metrics:", error);
      return null;
    }
  },

  /**
   * Update all map data (refresh visible layers)
   * @param {boolean} fitBounds - Whether to fit bounds after loading
   */
  async updateMap(fitBounds = false) {
    if (!state.mapInitialized) {
      return;
    }

    loadingManager?.show("Updating map...");

    try {
      loadingManager?.updateMessage("Fetching map data...");
      state.cancelAllRequests();

      const promises = [];

      // A visible trips layer supplies both map data and its authoritative
      // summary. Only call /api/metrics when no trip bundle will be loaded.
      if (state.mapLayers.trips.visible) {
        promises.push(this.fetchTrips());
      } else {
        promises.push(this.fetchMetrics());
      }
      if (state.mapLayers.matchedTrips.visible) {
        promises.push(this.fetchMatchedTrips());
      }
      if (state.mapLayers.undrivenStreets.visible && !state.undrivenStreetsLoaded) {
        promises.push(this.fetchUndrivenStreets());
      }
      if (state.mapLayers.drivenStreets.visible && !state.drivenStreetsLoaded) {
        promises.push(this.fetchDrivenStreets());
      }
      if (state.mapLayers.allStreets.visible && !state.allStreetsLoaded) {
        promises.push(this.fetchAllStreets());
      }

      loadingManager?.updateMessage("Loading layer data...");
      await Promise.allSettled(promises);

      loadingManager?.updateMessage("Rendering layers...");

      // Ensure visibility is applied after data loads
      await new Promise((resolve) => {
        requestAnimationFrame(() => {
          Object.entries(state.mapLayers).forEach(([name, info]) => {
            if (info.layer) {
              const layerId = `${name}-layer`;
              if (state.map?.getLayer(layerId)) {
                state.map.setLayoutProperty(
                  layerId,
                  "visibility",
                  info.visible ? "visible" : "none"
                );
              }
            }
          });
          resolve();
        });
      });

      // Emit event for fit bounds (handled by app-controller)
      if (fitBounds) {
        document.dispatchEvent(
          new CustomEvent("mapDataLoaded", {
            detail: { fitBounds: true },
          })
        );
      }

      state.metrics.renderTime = Date.now() - state.metrics.loadStartTime;
    } catch (error) {
      console.error("Error updating map:", error);
      notificationManager.show("Error updating map data", "danger");
    } finally {
      loadingManager?.hide();
    }
  },

  /**
   * Handle layer data needed event (from layer-manager)
   * @param {string} layerName - Name of layer needing data
   */
  async handleLayerDataNeeded(layerName) {
    const normalizedLayerName = this._normalizeLayerName(layerName);
    if (!normalizedLayerName) {
      console.warn(`Unknown layer data requested: "${layerName}"`);
      return;
    }
    const fetchMap = {
      trips: () => this.fetchTrips(),
      matchedTrips: () => this.fetchMatchedTrips(),
      undrivenStreets: () => this.fetchUndrivenStreets(),
      drivenStreets: () => this.fetchDrivenStreets(),
      allStreets: () => this.fetchAllStreets(),
    };
    const fetcher = fetchMap[normalizedLayerName];
    if (fetcher) {
      await fetcher();
    } else {
      console.warn(`No fetcher for layer: "${normalizedLayerName}"`);
    }
  },
};

// Listen for layer data needed events
document.addEventListener("layerDataNeeded", (e) => {
  const { layerName } = e.detail || {};
  if (layerName) {
    dataManager.handleLayerDataNeeded(layerName);
  }
});

export default dataManager;
