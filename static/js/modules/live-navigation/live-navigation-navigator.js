import { updateUrlHistory } from "../core/url-history.js";
/**
 * Live Navigation Controller
 * Coordinates the live navigation modules.
 */

import { loadCoverageAreasWithCache } from "../features/navigation-core/coverage-areas.js";
import { MI_TO_M, MPS_TO_MPH } from "../utils/geo-math.js";
import LiveNavigationAPI from "./live-navigation-api.js";
import {
  DISTANCE_THRESHOLDS,
  LIVE_NAVIGATION_DEFAULTS,
  NAV_STATES,
  ZOOM_LEVELS,
  ZOOM_THRESHOLDS,
} from "./live-navigation-config.js";
import LiveNavigationCoverage from "./live-navigation-coverage.js";
import {
  angleDelta,
  bearing,
  classifyTurn,
  distanceMeters,
  formatDistance,
  projectToSegment,
} from "./live-navigation-geo.js";
import LiveNavigationGPS, { fixTime } from "./live-navigation-gps.js";
import LiveNavigationMap from "./live-navigation-map.js";
import LiveNavigationState from "./live-navigation-state.js";
import LiveNavigationUI from "./live-navigation-ui.js";

export function resolveLiveCoveragePercent(baselinePercent, coverageStats) {
  const baseline = Number(baselinePercent);
  const safeBaseline = Number.isFinite(baseline)
    ? Math.min(100, Math.max(0, baseline))
    : 0;
  const totalLength = Number(coverageStats?.totalLength);
  const livePercent = Number(coverageStats?.percentage);
  if (totalLength > 0 && Number.isFinite(livePercent)) {
    return Math.min(100, Math.max(0, livePercent));
  }
  return safeBaseline;
}

/**
 * Main live navigation controller.
 */
class LiveNavigationNavigator {
  constructor(options = {}) {
    this.config = { ...LIVE_NAVIGATION_DEFAULTS, ...options };

    // Initialize sub-modules
    this.map = new LiveNavigationMap();
    this.ui = new LiveNavigationUI(this.config);
    this.gps = new LiveNavigationGPS(this.config);
    this.state = new LiveNavigationState(this.config);
    this.coverage = new LiveNavigationCoverage(this.config);

    // Coverage area data
    this.coverageAreas = [];
    this.selectedAreaId = null;
    this.selectedRouteId = null;
    this.currentRouteData = null;
    this.selectedAreaName = null;

    // Route data
    this.routeCoords = [];
    this.routeDistances = [];
    this.segmentLengths = [];
    this.totalDistance = 0;
    this.maneuvers = [];
    this.routeName = "Coverage Route";

    // Coverage baseline
    this.coverageBaseline = {
      percentage: 0,
      complete: false,
    };

    // Navigation flags
    this.routeLoaded = false;
    this.isNavigating = false;
    this.followMode = true;
    this.overviewMode = false;
    this.needsStartSeed = false;

    // Route preview
    this.estimatedDriveTime = null;
    this.navigateToStartRoute = null;
    this.optimalRouteStats = null;

    // Route generation
    this.generationTaskId = null;
    this.generationEventSource = null;

    // Index tracking
    this.lastClosestIndex = 0;
    this.onLiveTracking = (event) => this.handleLiveTrackingUpdate(event);

    // Setup callbacks
    this.setupCallbacks();
  }

  /**
   * Setup callbacks between modules
   */
  setupCallbacks() {
    // State change callback
    this.state.setStateChangeCallback((newState) => {
      this.ui.updateForState(newState, this.getStateData(newState));

      if (newState === NAV_STATES.ROUTE_PREVIEW) {
        // Show a usable start action immediately, then refine based on proximity.
        this.ui.showBeginButton();
        this.checkStartProximity();
      }

      if (newState === NAV_STATES.GENERATING) {
        this.ui.setNavStatus("Generating route...");
      }
    });

    // Coverage map update callback
    this.coverage.setCallbacks({
      onMapUpdate: (update) => {
        this.map.updateCoverageMapLayers(update);
      },
      onCoverageUpdate: (stats) => {
        const { percentage, complete } = this.coverageBaseline;
        this.ui.updateCoverageProgress(
          percentage,
          resolveLiveCoveragePercent(percentage, stats),
          stats.totalLength > 0 ? stats.complete : complete
        );
      },
      onCoverageIssue: (issue) => {
        this.handleCoverageIssue(issue);
      },
    });
  }

  handleCoverageIssue(issue) {
    if (issue?.message) this.ui.setNavStatus(issue.message, true);
  }

  /**
   * Get data for state-based UI updates
   */
  getStateData(state) {
    switch (state) {
      case NAV_STATES.GENERATING:
        return { stage: "Starting...", progress: 0 };
      case NAV_STATES.ROUTE_PREVIEW:
        return {
          totalDistance: this.totalDistance,
          estimatedTime: this.estimatedDriveTime,
          turnCount: Math.max(this.maneuvers.length - 2, 0),
          coveragePercent: this.coverageBaseline.percentage,
          coverageComplete: this.coverageBaseline.complete,
        };
      case NAV_STATES.NAVIGATING_TO_START:
        return {
          distanceToStart: this.state.smartStartDistance,
        };
      default:
        return {};
    }
  }

  /**
   * Initialize the navigator
   */
  async init() {
    // Cache DOM elements and bind events
    this.ui.cacheElements();
    this.bindUIEvents();

    // Initialize map
    try {
      await this.map.initMap(this.config.mapContainerId);
      this.map.setupMapInteractions(() => {
        this.followMode = false;
        this.overviewMode = false;
        this.ui.updateControlStates(this.overviewMode, this.followMode);
      });
    } catch (error) {
      this.ui.setSetupStatus(error.message, true);
      return;
    }

    // Load coverage areas
    await this.loadCoverageAreas();

    // Update control states
    this.ui.updateControlStates(this.overviewMode, this.followMode);

    // Apply initial selection from URL/storage
    await this.applyInitialSelection();

    // Live tracking default event
    document.addEventListener("liveTrackingUpdated", this.onLiveTracking);
  }

  /**
   * Bind UI event handlers
   */
  bindUIEvents() {
    this.ui.bindEvents({
      onAreaChange: () => this.handleAreaChange(),
      onLoadRoute: () => this.loadRoute(),
      onStartNavigation: () => this.beginNavigation(),
      onEndNavigation: () => this.endNavigation(),
      onToggleOverview: () => this.toggleOverview(),
      onRecenter: () => this.recenter(),
      onToggleSetupPanel: () => this.ui.toggleSetupPanel(),
      onNavigateToStart: () => this.startNavigatingToStart(),
      onBeginNavigation: () => this.beginNavigation(),
      onShowSetup: () => this.state.transitionTo(NAV_STATES.SETUP),
      onResumeFromAhead: () => this.resumeFromAhead(),
      onDismissResume: () => this.dismissResumePrompt(),
      onCancelGeneration: () => this.cancelGeneration(),
      onRegenerateRoute: () => this.regenerateRoute(),
      onDismissStale: () => this.ui.hideStaleBanner(),
    });
  }

  /**
   * Load coverage areas from API or window
   */
  async loadCoverageAreas() {
    try {
      this.coverageAreas = await loadCoverageAreasWithCache(() =>
        LiveNavigationAPI.fetchCoverageAreas()
      );
      this.ui.populateAreaSelect(this.coverageAreas);
    } catch (error) {
      this.ui.setSetupStatus(`Unable to load areas: ${error.message}`, true);
    }
  }

  /**
   * Apply initial area selection from URL or localStorage
   */
  async applyInitialSelection() {
    const params = new URLSearchParams(window.location.search);
    const queryArea = params.get("areaId");
    const storedArea = window.localStorage.getItem("liveNavigationAreaId");
    let areaId = queryArea || storedArea;
    this.selectedRouteId = params.get("routeId");
    if (this.selectedRouteId) {
      try {
        const route = await LiveNavigationAPI.fetchGeneratedRoute(this.selectedRouteId);
        areaId = route.area_id;
      } catch (error) {
        this.ui.setSetupStatus(error.message, true);
        this.ui.setStartEnabled(false);
        return;
      }
    }

    if (!areaId) {
      return;
    }

    const selectedArea = this.findCoverageAreaById(areaId);
    if (!selectedArea) {
      this.invalidateSelectedArea(areaId, {
        message: "Selected coverage area is no longer available.",
      });
      return;
    }

    const selectedAreaId = String(selectedArea.id);
    this.ui.setAreaSelectValue(selectedAreaId);
    this.selectedAreaId = selectedAreaId;
    this.selectedAreaName = this.getCoverageAreaName(selectedArea);

    // Check for in-progress generation first
    const activeTask = this.selectedRouteId
      ? null
      : params.get("taskId")
        ? { task_id: params.get("taskId") }
        : await LiveNavigationAPI.checkActiveTask(selectedAreaId);
    if (activeTask) {
      this.reconnectToGeneration(activeTask.task_id);
      return;
    }

    // Auto-load route
    await this.loadRoute();
  }

  /**
   * Handle area selection change
   */
  async handleAreaChange() {
    this.selectedRouteId = null;
    this.currentRouteData = null;
    const selectedValue = this.ui.getSelectedAreaId();

    if (!selectedValue) {
      await this.cancelGeneration();
      this.resetRouteState();
      this.selectedAreaId = null;
      this.selectedAreaName = null;
      this.ui.setLoadRouteEnabled(false);
      this.ui.setStartEnabled(false);
      this.ui.setSetupStatus("Select an area to continue.");
      return;
    }

    await this.cancelGeneration();
    this.resetRouteState();
    this.selectedAreaId = selectedValue;
    this.selectedAreaName = this.ui.getSelectedAreaName();
    this.updateRouteUrl();
    window.localStorage.setItem("liveNavigationAreaId", selectedValue);

    this.ui.setLoadRouteEnabled(true);

    // Auto-load route immediately on area selection
    await this.loadRoute();
  }

  /**
   * Load the optimal route for selected area
   */
  async loadRoute() {
    if (!this.selectedAreaId) {
      this.ui.setSetupStatus("Select a coverage area first.", true);
      return;
    }

    const loadEpoch = (this.routeLoadEpoch || 0) + 1;
    this.routeLoadEpoch = loadEpoch;
    const requestedRouteId = this.selectedRouteId;
    const requestedAreaId = this.selectedAreaId;
    this.ui.setSetupStatus("Loading route...");
    this.ui.setNavStatus("Loading route...");
    this.ui.setLoadRouteLoading(true);
    this.ui.setStartEnabled(false);
    this.routeLoaded = false;
    this.ui.resetGuidanceUI();

    try {
      // Validate selected area first so stale ids do not trigger repeated route 404s.
      const coverageData = await LiveNavigationAPI.fetchCoverageArea(
        this.selectedAreaId
      );

      // If no route exists yet, skip route fetches and go straight to generation.
      if (loadEpoch !== this.routeLoadEpoch || requestedAreaId !== this.selectedAreaId)
        return;
      if (!requestedRouteId && coverageData?.has_optimal_route === false) {
        await this.autoGenerateRoute();
        return;
      }

      const routeData = requestedRouteId
        ? await LiveNavigationAPI.fetchGeneratedRoute(requestedRouteId)
        : await LiveNavigationAPI.fetchOptimalRoute(requestedAreaId);
      if (loadEpoch !== this.routeLoadEpoch || requestedAreaId !== this.selectedAreaId)
        return;
      if (
        !routeData?.route_id ||
        String(routeData.area_id) !== String(requestedAreaId)
      ) {
        throw new Error("The saved route does not match this coverage area.");
      }
      const coords = routeData.coordinates;
      const name = routeData.location_name;
      if (!Array.isArray(coords) || coords.length < 2)
        throw new Error("The saved route is empty.");
      this.selectedRouteId = routeData.route_id;
      this.currentRouteData = routeData;
      this.updateRouteUrl();

      // Process coverage baseline
      if (coverageData) {
        this.coverageBaseline = {
          percentage: coverageData.coverage_percentage || 0,
          complete: coverageData.is_complete === true,
        };
      }
      this.optimalRouteStats = routeData
        ? {
            total_distance_m: routeData.total_distance_m ?? null,
            required_distance_m: routeData.required_distance_m ?? null,
            deadhead_distance_m: routeData.deadhead_distance_m ?? null,
            deadhead_percentage: routeData.deadhead_percentage ?? null,
          }
        : null;

      this.routeCoords = coords;
      this.routeName = this.selectedAreaName || name || "Coverage Route";
      this.buildRouteMetrics();
      this.buildManeuvers();
      this.map.updateRouteLayers(this.routeCoords);
      this.map.addRouteMarkers(
        this.routeCoords[0],
        this.routeCoords[this.routeCoords.length - 1]
      );

      this.ui.updateSetupSummary(
        this.totalDistance,
        Math.max(this.maneuvers.length - 2, 0),
        this.coverageBaseline.percentage,
        this.coverageBaseline.complete
      );

      this.routeLoaded = true;
      this.lastClosestIndex = 0;
      this.ui.setSetupStatus("Route loaded. Ready to navigate.");
      this.ui.setNavStatus("Route loaded.");
      this.ui.updateRouteProgress(0, this.totalDistance, this.routeName);
      this.ui.updateRemaining(this.totalDistance);

      window.localStorage.setItem("liveNavigationAreaId", this.selectedAreaId);

      if (this.map.mapReady) {
        this.map.fitBounds(this.routeCoords, { padding: 80 });
      }

      // Initialize coverage display
      this.ui.initializeCoverageDisplay(
        this.coverageBaseline.percentage,
        this.coverageBaseline.complete
      );

      // Load coverage segments for real-time tracking
      await this.coverage.loadSegments(this.selectedAreaId);
      if (loadEpoch !== this.routeLoadEpoch || requestedAreaId !== this.selectedAreaId)
        return;
      this.ui.setStartEnabled(true);

      // Fetch ETA and show preview
      await this.fetchRouteETA();
      if (
        loadEpoch !== this.routeLoadEpoch ||
        requestedAreaId !== this.selectedAreaId ||
        this.isNavigating
      )
        return;
      this.state.transitionTo(NAV_STATES.ROUTE_PREVIEW);

      // Check if route is stale
      this.checkRouteStale(routeData);
    } catch (error) {
      if (loadEpoch !== this.routeLoadEpoch || requestedAreaId !== this.selectedAreaId)
        return;
      this.map.clearRouteLayers();
      this.ui.resetGuidanceUI();
      this.routeLoaded = false;

      if (requestedRouteId) {
        this.ui.setSetupStatus(error.message, true);
        this.ui.setNavStatus(
          "Return to Route Planner to choose or regenerate this route.",
          true
        );
        return;
      }
      if (this.isNotFoundError(error)) {
        this.invalidateSelectedArea(this.selectedAreaId, {
          message: "Selected coverage area is no longer available.",
        });
        return;
      }

      // Auto-generate if no route exists.
      const isNoRoute = error.message?.includes("No optimal route");
      if (isNoRoute && this.selectedAreaId) {
        this.ui.setLoadRouteLoading(false);
        await this.autoGenerateRoute();
        return;
      }

      this.ui.setSetupStatus(error.message, true);
      this.ui.setNavStatus(error.message, true);
    } finally {
      this.ui.setLoadRouteLoading(false);
    }
  }

  // === Route Generation ===

  /**
   * Auto-generate a route when none exists
   */
  updateRouteUrl() {
    const url = new URL(window.location.href);
    for (const [key, value] of Object.entries({
      areaId: this.selectedAreaId,
      routeId: this.selectedRouteId,
      taskId: this.generationTaskId,
    })) {
      if (value) url.searchParams.set(key, value);
      else url.searchParams.delete(key);
    }
    updateUrlHistory(url);
    const plannerParams = new URLSearchParams();
    if (this.selectedAreaId) plannerParams.set("area", this.selectedAreaId);
    if (this.selectedRouteId) plannerParams.set("routeId", this.selectedRouteId);
    if (this.generationTaskId) plannerParams.set("taskId", this.generationTaskId);
    this.ui.elements?.plannerLink?.setAttribute(
      "href",
      `/coverage-route-planner?${plannerParams}`
    );
  }

  async autoGenerateRoute(segmentIds = null, startCoords = null) {
    if (!this.selectedAreaId) {
      return;
    }

    try {
      const areaId = this.selectedAreaId;
      const epoch = this.routeLoadEpoch;
      const taskId = await LiveNavigationAPI.startRouteGeneration(areaId, {
        segmentIds,
        startCoords,
      });
      if (this.selectedAreaId !== areaId || this.routeLoadEpoch !== epoch) return;
      this.selectedRouteId = null;
      this.generationTaskId = taskId;
      this.updateRouteUrl();
      this.state.transitionTo(NAV_STATES.GENERATING);

      this.generationEventSource = LiveNavigationAPI.connectProgressSSE(taskId, {
        onProgress: (data) => this.handleGenerationProgress(data),
        onComplete: () => this.handleGenerationComplete(),
        onError: (err) => this.handleGenerationError(err),
      });
    } catch (error) {
      this.ui.setSetupStatus(`Failed to start generation: ${error.message}`, true);
      this.ui.setNavStatus(error.message, true);
      this.state.transitionTo(NAV_STATES.SETUP);
    }
  }

  /**
   * Reconnect to an in-progress generation task
   */
  reconnectToGeneration(taskId) {
    // Close any existing connection first
    if (this.generationEventSource) {
      if (typeof this.generationEventSource.close === "function") {
        this.generationEventSource.close();
      } else if (typeof this.generationEventSource.cancel === "function") {
        this.generationEventSource.cancel();
      }
    }

    this.generationTaskId = taskId;
    this.state.transitionTo(NAV_STATES.GENERATING);

    this.generationEventSource = LiveNavigationAPI.connectProgressSSE(taskId, {
      onProgress: (data) => this.handleGenerationProgress(data),
      onComplete: () => this.handleGenerationComplete(),
      onError: (err) => this.handleGenerationError(err),
    });
  }

  /**
   * Handle generation progress updates from SSE
   */
  handleGenerationProgress(data) {
    this.ui.updateGenerationProgress(data);
  }

  /**
   * Handle generation completion
   */
  async handleGenerationComplete() {
    const taskId = this.generationTaskId;
    if (!taskId) return;
    try {
      const route = await LiveNavigationAPI.fetchTaskResult(taskId);
      if (this.generationTaskId !== taskId) return;
      this.selectedRouteId = route.route_id;
      this.generationTaskId = null;
      this.generationEventSource = null;
      this.updateRouteUrl();
      await this.loadRoute();
    } catch (error) {
      this.handleGenerationError(error);
    }
  }

  /**
   * Handle generation error
   */
  handleGenerationError(err) {
    this.generationTaskId = null;
    this.generationEventSource = null;
    const msg = typeof err === "string" ? err : err?.message || "Generation failed";
    this.ui.setSetupStatus(msg, true);
    this.ui.setNavStatus(msg, true);
    this.state.transitionTo(NAV_STATES.SETUP);
  }

  /**
   * Cancel in-progress route generation
   */
  async cancelGeneration() {
    if (this.generationEventSource) {
      if (typeof this.generationEventSource.close === "function") {
        this.generationEventSource.close();
      } else if (typeof this.generationEventSource.cancel === "function") {
        this.generationEventSource.cancel();
      }
      this.generationEventSource = null;
    }

    if (this.generationTaskId) {
      try {
        await LiveNavigationAPI.cancelRouteGeneration(this.generationTaskId);
      } catch {
        // Ignore cancel errors
      }
      this.generationTaskId = null;
    }

    if (this.state.isGenerating()) {
      this.state.transitionTo(NAV_STATES.SETUP);
    }
  }

  /**
   * Check if the loaded route is stale and show banner if so
   */
  checkRouteStale(routeData) {
    if (routeData?.coverage_changed) {
      this.ui.showStaleBanner(
        "Coverage has changed since this route was planned. Tap to regenerate this route."
      );
      return;
    }
    this.ui.hideStaleBanner();

    if (!routeData) {
      return;
    }

    const generatedAt = routeData.generated_at;
    if (!generatedAt) {
      return;
    }

    const generatedTime = new Date(generatedAt).getTime();
    if (!Number.isFinite(generatedTime)) {
      return;
    }

    const ageMs = Date.now() - generatedTime;
    const ageHours = ageMs / (1000 * 60 * 60);

    // Show stale banner if route is older than 24 hours
    if (ageHours > 24) {
      const ageDays = Math.floor(ageHours / 24);
      const label = ageDays === 1 ? "1 day" : `${ageDays} days`;
      this.ui.showStaleBanner(`Route generated ${label} ago. Tap to regenerate.`);
    }
  }

  /**
   * Regenerate the route (triggered from stale banner)
   */
  async regenerateRoute() {
    this.ui.hideStaleBanner();
    const route = this.currentRouteData;
    this.resetRouteState();
    await this.autoGenerateRoute(
      route?.kind === "cluster" ? route.selected_segment_ids : null,
      route?.start_coords
    );
  }

  /**
   * Fetch estimated drive time
   */
  async fetchRouteETA() {
    const duration = await LiveNavigationAPI.fetchRouteETA(this.routeCoords);

    if (duration) {
      this.estimatedDriveTime = duration;
    } else {
      // Default: assume 25 mph average
      this.estimatedDriveTime = (this.totalDistance / MI_TO_M / 25) * 3600;
    }
  }

  /**
   * Parse GPX text to coordinates
   */

  isNotFoundError(error) {
    if (!error) {
      return false;
    }
    if (Number(error.status) === 404) {
      return true;
    }
    const message = String(error.message || "").toLowerCase();
    return message.includes("404") || message.includes("not found");
  }

  findCoverageAreaById(areaId) {
    if (!areaId || !Array.isArray(this.coverageAreas)) {
      return null;
    }
    const target = String(areaId);
    return this.coverageAreas.find((area) => String(area.id) === target) || null;
  }

  getCoverageAreaName(area) {
    return area.display_name;
  }

  clearPersistedAreaSelection(areaId) {
    const target = String(areaId || "");

    if (target && window.localStorage.getItem("liveNavigationAreaId") === target) {
      window.localStorage.removeItem("liveNavigationAreaId");
    }

    const url = new URL(window.location.href);
    if (target && url.searchParams.get("areaId") === target) {
      url.searchParams.delete("areaId");
      const next = `${url.pathname}${url.search}${url.hash}`;
      updateUrlHistory(next);
    }
  }

  invalidateSelectedArea(areaId, { message } = {}) {
    this.clearPersistedAreaSelection(areaId);
    this.selectedAreaId = null;
    this.selectedAreaName = null;
    this.ui.setAreaSelectValue("");
    this.resetRouteState();
    this.ui.setLoadRouteEnabled(false);
    this.ui.setStartEnabled(false);
    this.ui.setSetupStatus(
      message || "Selected coverage area is no longer available.",
      true
    );
    this.ui.setNavStatus("Select an area to continue.", true);
  }

  /**
   * Build route distance metrics
   */
  buildRouteMetrics() {
    this.routeDistances = [0];
    this.segmentLengths = [];
    let total = 0;

    for (let i = 1; i < this.routeCoords.length; i++) {
      const dist = distanceMeters(this.routeCoords[i - 1], this.routeCoords[i]);
      this.segmentLengths.push(dist);
      total += dist;
      this.routeDistances.push(total);
    }

    this.totalDistance = total;
  }

  /**
   * Build maneuver list from route
   */
  buildManeuvers() {
    const maneuvers = [];
    const { minTurnDistance } = DISTANCE_THRESHOLDS;
    const minAngle = DISTANCE_THRESHOLDS.minTurnAngle;
    let lastDistance = 0;

    for (let i = 1; i < this.routeCoords.length - 1; i++) {
      const inbound = bearing(this.routeCoords[i - 1], this.routeCoords[i]);
      const outbound = bearing(this.routeCoords[i], this.routeCoords[i + 1]);
      const delta = angleDelta(inbound, outbound);
      const absDelta = Math.abs(delta);
      const along = this.routeDistances[i];

      if (absDelta < minAngle) {
        continue;
      }
      if (along - lastDistance < minTurnDistance) {
        continue;
      }
      if (this.segmentLengths[i - 1] < 8 || this.segmentLengths[i] < 8) {
        continue;
      }

      maneuvers.push({
        index: i,
        distanceAlong: along,
        delta,
        type: classifyTurn(delta),
      });
      lastDistance = along;
    }

    maneuvers.unshift({ index: 0, distanceAlong: 0, delta: 0, type: "depart" });
    maneuvers.push({
      index: this.routeCoords.length - 1,
      distanceAlong: this.totalDistance,
      delta: 0,
      type: "arrive",
    });

    this.maneuvers = maneuvers;
  }

  /**
   * Check user proximity to start for preview
   */
  async checkStartProximity() {
    if (!this.routeLoaded || this.routeCoords.length < 2) {
      return;
    }

    const epoch = this.routeLoadEpoch;
    try {
      const position = await this.gps.getCurrentPosition();
      if (this.isNavigating || epoch !== this.routeLoadEpoch) return;
      this.gps.lastPosition = position;

      const startInfo = this.state.findSmartStartPoint(position, this.routeCoords);

      if (startInfo.isAtStart) {
        this.ui.updateStartStatus("at-start", "You're on the route");
        this.ui.showBeginButton();
      } else {
        const directions = await LiveNavigationAPI.fetchDirectionsToPoint(
          [position.lon, position.lat],
          startInfo.point
        );
        if (this.isNavigating || epoch !== this.routeLoadEpoch) return;

        if (directions) {
          const distText = formatDistance(directions.distance);
          const timeText = this.ui.formatDuration(directions.duration);
          this.ui.updateStartStatus("away", `${distText} away (${timeText} to route)`);
          this.navigateToStartRoute = directions.geometry;
        } else {
          const distText = formatDistance(startInfo.distanceFromUser);
          this.ui.updateStartStatus("away", `${distText} from route`);
        }
        this.ui.showNavigateToStartButton();
      }
    } catch {
      if (this.isNavigating || epoch !== this.routeLoadEpoch) return;
      this.ui.updateStartStatus("unknown", "Location unavailable");
      this.ui.showBeginButton();
    }
  }

  /**
   * Start navigating to the route start point
   */
  async startNavigatingToStart() {
    if (!this.gps.lastPosition || !this.state.smartStartPoint) {
      this.beginNavigation();
      return;
    }

    this.needsStartSeed = true;
    this.lastProjection = null;
    const epoch = this.routeLoadEpoch;
    this.gps.resetSmoothing();
    this.ui.setNavToStartLoading(true);

    try {
      if (!this.navigateToStartRoute) {
        const directions = await LiveNavigationAPI.fetchDirectionsToPoint(
          [this.gps.lastPosition.lon, this.gps.lastPosition.lat],
          this.state.smartStartPoint
        );

        if (epoch !== this.routeLoadEpoch || this.isNavigating) return;
        if (directions) {
          this.navigateToStartRoute = directions.geometry;
        }
      }

      if (this.navigateToStartRoute) {
        this.map.setNavigateToStartRoute(this.navigateToStartRoute);
      }

      this.state.transitionTo(NAV_STATES.NAVIGATING_TO_START);
      this.isNavigating = true;
      this.startGeolocation();
    } finally {
      this.ui.setNavToStartLoading(false);
    }
  }

  /**
   * Begin navigation from start point
   */
  beginNavigation() {
    this.state.transitionTo(NAV_STATES.ACTIVE_NAVIGATION);
    this.startNavigation();
  }

  /**
   * Start navigation
   */
  startNavigation() {
    if (!this.routeLoaded) {
      this.ui.setNavStatus("Load a route first.", true);
      return;
    }

    this.needsStartSeed = true;
    this.lastProjection = null;
    this.gps.resetSmoothing();

    if (!LiveNavigationGPS.isAvailable()) {
      this.isNavigating = true;
      this.followMode = true;
      this.overviewMode = false;
      this.ui.updateControlStates(this.overviewMode, this.followMode);
      this.ui.hideSetupPanel();
      this.ui.setNavStatus(
        "Device GPS unavailable. Enable location access to navigate.",
        true
      );
      return;
    }

    this.isNavigating = true;
    this.followMode = true;
    this.overviewMode = false;
    this.ui.updateControlStates(this.overviewMode, this.followMode);
    this.ui.hideSetupPanel();
    this.startGeolocation();
  }

  /**
   * End navigation
   */
  async endNavigation(issue = null) {
    if (!this.isNavigating) return;
    const areaId = this.selectedAreaId;
    const epoch = (this.routeLoadEpoch || 0) + 1;
    this.routeLoadEpoch = epoch;
    this.isNavigating = false;
    this.gps.reset();
    this.lastClosestIndex = 0;
    this.lastProjection = null;
    this.state.clearResumeAheadData();
    this.state.transitionTo(NAV_STATES.SETUP);
    this.map.clearNavigateToStartRoute();
    this.map.updateProgressLine([]);
    this.navigateToStartRoute = null;
    this.ui.resetGuidanceUI();
    this.ui.updateRouteProgress(0, this.totalDistance, this.routeName);
    this.ui.setNavStatus(issue || "Navigation ended.", Boolean(issue));

    // Only processed Bouncie history can confirm a drive. Drop the preview
    // immediately, including the previous GPS fix, even when offline.
    this.coverage.discardPreview();
    if (!areaId) return;
    this.ui.setStartEnabled(false);
    const current = () =>
      this.routeLoadEpoch === epoch &&
      this.selectedAreaId === areaId &&
      !this.isNavigating;
    try {
      const area = await LiveNavigationAPI.fetchCoverageArea(areaId);
      if (!current()) return;
      if (
        this.coverage.areaVersion != null &&
        area.area_version !== this.coverage.areaVersion
      ) {
        this.resetRouteState();
        this.ui.setSetupStatus("The street network changed. Load a new route.");
        return;
      }
      const percentage = area.coverage_percentage;
      const complete = area.is_complete === true;
      this.coverageBaseline = { percentage, complete };
      this.ui.initializeCoverageDisplay(percentage, complete);
      this.ui.updateSetupSummary(
        this.totalDistance,
        Math.max(this.maneuvers.length - 2, 0),
        percentage,
        complete
      );
      if (this.coverage.coverageRevision !== area.coverage_revision) {
        await this.coverage.loadSegments(areaId);
      }
    } catch {
      if (current())
        this.ui.setSetupStatus("Could not refresh confirmed coverage.", true);
    } finally {
      if (current()) this.ui.setStartEnabled(this.routeLoaded);
    }
  }

  /**
   * Start geolocation watching
   */
  startGeolocation() {
    this.ui.setNavStatus("Waiting for GPS...");
    this.gps.startGeolocation(
      (fix) => this.handlePosition(fix),
      (error) => this.handleGeolocationError(error)
    );
  }

  /**
   * Handle GPS position update
   */
  handlePosition(fix) {
    if (!this.isNavigating) return;
    this.ui.updateSignal(fix.accuracy);
    this.updateNavigation(fix);
  }

  /**
   * Handle geolocation error
   */
  handleGeolocationError(error) {
    return this.endNavigation(error?.message || "Unable to fetch location.");
  }

  /**
   * Handle live tracking event (default for when GPS isn't available)
   */
  handleLiveTrackingUpdate(event) {
    if (!this.isNavigating || this.gps.watchId !== null) {
      return;
    }

    const coords = event.detail?.coords || event.detail?.trip?.coordinates || [];
    if (!coords.length) {
      return;
    }

    const lastCoord = coords[coords.length - 1];
    if (!Number.isFinite(lastCoord?.lat) || !Number.isFinite(lastCoord?.lon)) {
      return;
    }

    const fix = {
      lat: lastCoord.lat,
      lon: lastCoord.lon,
      accuracy: null,
      heading: null,
      speed: null,
      timestamp: lastCoord.timestamp ?? Date.now(),
    };

    this.updateNavigation(fix);
  }

  /**
   * Main navigation update loop
   */
  updateNavigation(fix) {
    if (!this.map.mapReady || !this.routeLoaded) {
      return;
    }

    const time = fixTime(fix.timestamp ?? Date.now());
    if (
      !Number.isFinite(time) ||
      (this.gps.lastPositionTime !== null && time <= this.gps.lastPositionTime)
    )
      return;
    const current = [fix.lon, fix.lat];
    this.map.updatePositionMarker(current);

    this.coverage.checkSegmentCoverage({ ...fix, timestamp: time });

    // Handle NAVIGATING_TO_START state
    if (this.state.getState() === NAV_STATES.NAVIGATING_TO_START) {
      const distToStart = distanceMeters(current, this.state.smartStartPoint);
      this.state.smartStartDistance = distToStart;

      const distEl = this.ui.getElement("distanceToTurn");
      if (distEl) {
        distEl.textContent = formatDistance(distToStart);
      }

      if (distToStart <= this.config.startThresholdMeters) {
        this.state.transitionTo(NAV_STATES.ARRIVED_AT_START);

        // Auto-transition after brief pause
        setTimeout(() => {
          if (this.state.getState() === NAV_STATES.ARRIVED_AT_START) {
            this.map.clearNavigateToStartRoute();
            this.state.transitionTo(NAV_STATES.ACTIVE_NAVIGATION);
          }
        }, 1500);
      }
      return;
    }

    if (this.state.getState() === NAV_STATES.ARRIVED_AT_START) return;
    if (this.needsStartSeed) {
      this.lastClosestIndex = 0;
    }

    const closest = this.findClosestPoint(current);
    if (!closest) {
      return;
    }

    const offRoute = closest.distance > this.config.offRouteThresholdMeters;
    if (!offRoute) {
      if (this.needsStartSeed) {
        this.gps.resetSmoothing(closest.along, time);
        this.needsStartSeed = false;
      } else {
        this.gps.smoothProgress(closest.along, time);
      }
      this.lastProjection = closest;
      this.lastClosestIndex = closest.index;
    }
    const smoothedProgress = Math.min(this.totalDistance, this.gps.lastValidProgress);
    const remainingDistance = Math.max(this.totalDistance - smoothedProgress, 0);

    // Handle state transitions
    this.state.handleNavigationStateTransitions(
      smoothedProgress,
      remainingDistance,
      offRoute,
      closest,
      () => this.offerResumeFromAhead(current)
    );

    // A rejected GPS jump must not paint the route ahead of the progress bar.
    this.map.updateProgressLine(this.progressLine(smoothedProgress));

    // Update progress bars
    this.ui.updateRouteProgress(smoothedProgress, this.totalDistance, this.routeName);

    // Update remaining distance
    this.ui.updateRemaining(remainingDistance);

    // Calculate heading and speed
    const heading = this.gps.resolveHeading(fix, closest, this.routeCoords);
    const speedMps = this.gps.resolveSpeed({ ...fix, timestamp: time });

    this.ui.updateEta(remainingDistance, speedMps);
    this.ui.updateSpeed(speedMps);

    // Update instruction
    const nextManeuver = this.getNextManeuver(smoothedProgress);
    if (nextManeuver) {
      const distanceTo = Math.max(nextManeuver.distanceAlong - smoothedProgress, 0);
      this.ui.updateInstruction(
        nextManeuver.type,
        distanceTo,
        this.routeName,
        offRoute,
        closest
      );
    }

    // Update marker heading
    this.map.updateMarkerHeading(heading);

    // Update camera
    if (this.followMode && !this.overviewMode) {
      const zoom = this.getDynamicZoom(speedMps);
      this.map.updateCamera(current, heading, zoom, {
        offset: [0, Math.min(180, Math.max(110, window.innerHeight * 0.18))],
      });
    }
  }

  /**
   * Get next maneuver after current progress
   */
  getNextManeuver(progressDistance) {
    return this.maneuvers.find((m) => m.distanceAlong > progressDistance + 5);
  }

  progressLine(distance) {
    let low = 0;
    let high = this.routeDistances.length;
    while (low < high) {
      const middle = Math.floor((low + high) / 2);
      if (this.routeDistances[middle] <= distance) low = middle + 1;
      else high = middle;
    }
    const line = this.routeCoords.slice(0, low);
    const start = low - 1;
    if (low < this.routeCoords.length && distance > this.routeDistances[start]) {
      const t = (distance - this.routeDistances[start]) / this.segmentLengths[start];
      const [x, y] = this.routeCoords[start];
      const [endX, endY] = this.routeCoords[low];
      line.push([x + t * (endX - x), y + t * (endY - y)]);
    }
    return line;
  }

  /**
   * Get dynamic zoom based on speed
   */
  getDynamicZoom(speedMps) {
    const speedMph = speedMps ? speedMps * MPS_TO_MPH : 0;
    let zoom = ZOOM_LEVELS.default;

    if (speedMph > ZOOM_THRESHOLDS.highway) {
      zoom = ZOOM_LEVELS.highway;
    } else if (speedMph > ZOOM_THRESHOLDS.arterial) {
      zoom = ZOOM_LEVELS.arterial;
    } else if (speedMph > ZOOM_THRESHOLDS.city) {
      zoom = ZOOM_LEVELS.city;
    }

    return zoom;
  }

  /**
   * Find closest point on route
   */
  findClosestPoint(current) {
    if (!this.routeCoords.length) {
      return null;
    }

    const totalSegments = this.routeCoords.length - 1;
    let startIndex = 0;
    let endIndex = totalSegments - 1;

    if (this.lastClosestIndex) {
      startIndex = Math.max(0, this.lastClosestIndex - 120);
      endIndex = Math.min(totalSegments - 1, this.lastClosestIndex + 240);
    }

    // A coverage route often drives the same street in both directions.
    // For coincident projections, follow the pass nearest the expected
    // distance along the route instead of jumping back to the first pass.
    const previous = this.lastProjection;
    const expected = previous
      ? previous.along + distanceMeters(previous.point, current)
      : 0;
    const searchRange = (from, to) => {
      let closest = null;

      for (let i = from; i <= to; i++) {
        const proj = projectToSegment(
          current,
          this.routeCoords[i],
          this.routeCoords[i + 1]
        );

        const along = this.routeDistances[i] + proj.t * this.segmentLengths[i];
        if (
          !closest ||
          proj.distance < closest.distance - 1e-6 ||
          (Math.abs(proj.distance - closest.distance) <= 1e-6 &&
            Math.abs(along - expected) < Math.abs(closest.along - expected))
        ) {
          closest = {
            index: i,
            distance: proj.distance,
            point: proj.point,
            along,
          };
        }
      }

      return closest;
    };

    let best = searchRange(startIndex, endIndex);
    if (!best || best.distance > 250) {
      best = searchRange(0, totalSegments - 1);
    }

    return best;
  }

  /**
   * Offer resume from ahead when significantly off-route
   */
  async offerResumeFromAhead(current) {
    const aheadResult = this.state.findNearestPointAhead(
      current,
      this.routeCoords,
      this.lastClosestIndex
    );

    if (!aheadResult) {
      this.state.transitionTo(NAV_STATES.OFF_ROUTE);
      return;
    }

    const epoch = this.routeLoadEpoch;
    const directions = await LiveNavigationAPI.fetchDirectionsToPoint(
      current,
      aheadResult.point
    );
    if (epoch !== this.routeLoadEpoch || !this.isNavigating) return;

    if (directions) {
      this.state.setResumeAheadData({
        index: aheadResult.index,
        along:
          this.routeDistances[aheadResult.index] +
          aheadResult.t * this.segmentLengths[aheadResult.index],
        point: aheadResult.point,
        distance: directions.distance,
        duration: directions.duration,
        geometry: directions.geometry,
      });

      const distText = formatDistance(directions.distance);
      const timeText = this.ui.formatDuration(directions.duration);
      this.ui.updateResumeDistance(`${distText} (${timeText})`);

      this.state.transitionTo(NAV_STATES.RESUME_AHEAD);
    } else {
      this.state.transitionTo(NAV_STATES.OFF_ROUTE);
    }
  }

  /**
   * Resume navigation from ahead point
   */
  resumeFromAhead() {
    const resumeData = this.state.getResumeAheadData();
    if (!resumeData) {
      return;
    }

    this.lastClosestIndex = resumeData.index;
    this.needsStartSeed = false;
    this.lastProjection = resumeData;
    this.gps.resetSmoothing(resumeData.along);

    this.state.clearResumeAheadData();
    this.state.transitionTo(NAV_STATES.ACTIVE_NAVIGATION);
  }

  /**
   * Dismiss resume prompt
   */
  dismissResumePrompt() {
    this.state.clearResumeAheadData();
    this.state.transitionTo(NAV_STATES.OFF_ROUTE);
  }

  /**
   * Toggle overview mode
   */
  toggleOverview() {
    if (!this.map.mapReady || !this.routeLoaded) {
      return;
    }

    this.overviewMode = !this.overviewMode;

    if (this.overviewMode) {
      this.followMode = false;
      this.map.fitBounds(this.routeCoords, { padding: 80 });
    } else if (this.gps.lastPosition) {
      this.followMode = true;
      this.map.updateCamera(
        [this.gps.lastPosition.lon, this.gps.lastPosition.lat],
        this.gps.lastHeading,
        ZOOM_LEVELS.default
      );
    }

    this.ui.updateControlStates(this.overviewMode, this.followMode);
  }

  /**
   * Recenter on user position
   */
  recenter() {
    if (!this.gps.lastPosition) {
      return;
    }

    this.followMode = true;
    this.overviewMode = false;
    this.ui.updateControlStates(this.overviewMode, this.followMode);
    this.map.updateCamera(
      [this.gps.lastPosition.lon, this.gps.lastPosition.lat],
      this.gps.lastHeading,
      ZOOM_LEVELS.default
    );
  }

  /**
   * Reset route state
   */
  resetRouteState() {
    this.routeLoadEpoch = (this.routeLoadEpoch || 0) + 1;
    this.selectedRouteId = null;
    this.currentRouteData = null;
    this.routeCoords = [];
    this.routeDistances = [];
    this.segmentLengths = [];
    this.totalDistance = 0;
    this.maneuvers = [];
    this.routeLoaded = false;
    this.lastClosestIndex = 0;
    this.optimalRouteStats = null;

    this.gps.reset();
    this.state.reset();
    this.coverageBaseline = { percentage: 0, complete: false };
    this.coverage.reset();

    this.isNavigating = false;
    this.navigateToStartRoute = null;
    this.needsStartSeed = false;

    this.map.clearRouteLayers();
    this.map.clearNavigateToStartRoute();

    this.ui.resetGuidanceUI();
    this.ui.hideStaleBanner();
    this.ui.setNavStatus("Waiting for route");
    this.state.transitionTo(NAV_STATES.SETUP);
  }

  /**
   * Cleanup resources
   */
  destroy() {
    this.isNavigating = false;
    this.routeLoadEpoch = (this.routeLoadEpoch || 0) + 1;
    document.removeEventListener("liveTrackingUpdated", this.onLiveTracking);
    this.cancelGeneration();
    this.gps.reset();
    this.coverage.destroy();
    this.map.destroy();
  }
}

export default LiveNavigationNavigator;
