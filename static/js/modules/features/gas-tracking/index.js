
import { createFeatureApi } from "../../core/feature-api.js";
import { readMapColor } from "../../core/theme-tokens.js";
import { createMap } from "../../map-core.js";
import confirmationDialog from "../../ui/confirmation-dialog.js";
import notificationManager from "../../ui/notifications.js";
import {
  formatInteger,
  formatVehicleName,
  getStorage,
  setStorage,
} from "../../utils.js";
import { destroyFuelCharts, renderFuelCharts } from "./chart.js";

/**
 * Gas Tracking Module - Redesigned for better UX
 * Handles gas fill-up recording, MPG calculation, and statistics
 */

// State
let map = null;
let marker = null;
let currentLocation = null;
let vehicles = [];
let recentFillups = [];
let vehicleDiscoveryAttempted = false;
let pageSignal = null;
let featureApi = createFeatureApi();
const DEFAULT_ODOMETER_SOURCE = "manual";
const LISTED_FILLUPS = 10;
const apiRaw = (url, options = {}) => featureApi.raw(url, options);

// Use shared notification manager
const showSuccess = (msg) => notificationManager.show(msg, "success");
const showError = (msg) => notificationManager.show(msg, "danger");

export default async function initGasTrackingPage({ signal, cleanup, api } = {}) {
  pageSignal = signal || null;
  featureApi = api || createFeatureApi({ signal: pageSignal });
  try {
    await initializePage(signal, cleanup);
  } catch (e) {
    showError(`Critical Error: ${e.message}`);
  }
}

/**
 * Initialize the page
 */
async function initializePage(signal, cleanup) {
  const noopTeardown = () => {};
  try {
    // Initialize map (but don't show it immediately)
    await initializeMap();

    // Load vehicles
    await loadVehicles();

    // Load statistics
    await loadStatistics();

    // Load recent fill-ups
    await loadRecentFillups();

    // Set up event listeners
    setupEventListeners(signal);

    // Set current time as default
    setCurrentTime();
    syncMpgRuleControls();
    updateMpgReadiness();

    document.addEventListener(
      "themeChanged",
      () => renderFuelCharts(recentFillups),
      signal ? { signal } : false
    );

    const teardown = () => {
      pageSignal = null;
      destroyFuelCharts();
      if (marker) {
        try {
          marker.remove();
        } catch {
          // Ignore cleanup errors.
        }
        marker = null;
      }
      if (map) {
        try {
          map.remove();
        } catch {
          // Ignore cleanup errors.
        }
        map = null;
      }
    };

    if (typeof cleanup === "function") {
      cleanup(teardown);
    }
    return teardown;
  } catch {
    showError("Failed to initialize page");
    return noopTeardown;
  }
}

/**
 * Initialize Mapbox map
 */
async function initializeMap() {
  map = createMap("fillup-map", {
    center: [-95.7129, 37.0902],
    zoom: 4,
  });

  // Wait for map to load
  await new Promise((resolve) => map.on("load", resolve));
}

/**
 * Update inline vehicle status helper
 */
function setVehicleStatus(message, tone = "muted") {
  const statusEl = document.getElementById("vehicle-status");
  if (!statusEl) {
    return;
  }

  const toneClassMap = {
    success: "text-success",
    warning: "text-warning",
    danger: "text-danger",
    muted: "form-hint",
    info: "text-info",
  };

  const toneClass = toneClassMap[tone] || toneClassMap.muted;
  statusEl.className = toneClass;
  statusEl.textContent = message;
}

/**
 * Toggle vehicle loading indicator and selection state
 */
function toggleVehicleLoading(isLoading, _message = "Detecting vehicles...") {
  const loadingEl = document.getElementById("vehicle-loading-state");
  const vehicleSelect = document.getElementById("vehicle-select");

  if (loadingEl) {
    loadingEl.style.display = isLoading ? "flex" : "none";
  }
  if (vehicleSelect) {
    vehicleSelect.disabled = isLoading && !vehicleSelect.value;
  }
}

/**
 * Load vehicles from API
 */
async function loadVehicles(options = {}) {
  const { skipDiscovery = false } = options;
  const vehicleSelect = document.getElementById("vehicle-select");

  try {
    toggleVehicleLoading(true, "Loading vehicles...");
    setVehicleStatus("Loading your vehicles...", "muted");

    const response = await apiRaw("/api/vehicles?active_only=true");
    if (!response.ok) {
      throw new Error("Failed to load vehicles");
    }

    vehicles = await response.json();

    vehicleSelect.innerHTML = '<option value="">Choose your vehicle...</option>';

    if (vehicles.length === 0 && !vehicleDiscoveryAttempted && !skipDiscovery) {
      vehicleDiscoveryAttempted = true;
      const discovered = await attemptVehicleDiscovery();
      if (discovered) {
        return loadVehicles({ skipDiscovery: true });
      }
    }

    if (vehicles.length === 0) {
      vehicleSelect.innerHTML =
        '<option value="">No vehicles found. Go to Profile to sync/add.</option>';
      setVehicleStatus(
        "No vehicles detected. Try syncing from your Profile page.",
        "warning"
      );
      return vehicles;
    }

    vehicles.forEach((vehicle) => {
      const option = document.createElement("option");
      option.value = vehicle.imei;
      option.textContent = formatVehicleName(vehicle);
      option.dataset.vin = vehicle.vin || "";
      vehicleSelect.appendChild(option);
    });

    const savedImei = getStorage("selectedVehicleImei");
    if (savedImei && vehicles.some((vehicle) => vehicle.imei === savedImei)) {
      vehicleSelect.value = savedImei;
      await updateLocationAndOdometer();
      setVehicleStatus(
        `Loaded ${formatVehicleName(vehicles.find((v) => v.imei === savedImei))}`,
        "success"
      );
      return vehicles;
    }

    // If only one vehicle, auto-select it
    if (vehicles.length === 1) {
      vehicleSelect.value = vehicles[0].imei;
      await updateLocationAndOdometer();
      setVehicleStatus(`Auto-selected ${formatVehicleName(vehicles[0])}`, "success");
      return vehicles;
    }
    if (vehicles.length > 0) {
      setVehicleStatus(
        `${vehicles.length} vehicles available. Select one to continue.`,
        "success"
      );
    }
    return vehicles;
  } catch {
    setVehicleStatus("Could not load vehicles. Please sync from Profile.", "danger");
    showError("Failed to load vehicles");
    return [];
  } finally {
    toggleVehicleLoading(false);
  }
}

/**
 * Attempt to auto-discover vehicles via Bouncie or trip history
 */
async function attemptVehicleDiscovery() {
  const discoverySteps = [
    {
      label: "Connecting to Bouncie…",
      url: "/api/profile/bouncie-credentials/sync-vehicles",
      method: "POST",
      successMessage: "Pulled vehicles directly from Bouncie.",
      tolerateStatuses: [400, 401],
      hasVehicles: (data) => Array.isArray(data?.vehicles) && data.vehicles.length > 0,
    },
    {
      label: "Scanning trip history…",
      url: "/api/vehicles/sync-from-trips",
      method: "POST",
      successMessage: "Created vehicles from your recorded trips.",
      hasVehicles: (data) =>
        (data?.synced ?? 0) > 0 ||
        (data?.updated ?? 0) > 0 ||
        (data?.total_vehicles ?? 0) > 0,
    },
  ];

  for (const step of discoverySteps) {
    try {
      toggleVehicleLoading(true, step.label);
      const response = await apiRaw(step.url, { method: step.method });

      if (!response.ok) {
        if (step.tolerateStatuses?.includes(response.status)) {
          continue;
        }
        continue;
      }

      const data = await response.json().catch(() => ({}));
      if (step.hasVehicles?.(data)) {
        setVehicleStatus(step.successMessage, "success");
        showSuccess(step.successMessage);
        return true;
      }
    } catch {
      // Vehicle discovery error, continue to next step
    }
  }

  return false;
}

/**
 * Update location and odometer based on selected time and vehicle
 */
async function updateLocationAndOdometer() {
  const vehicleSelect = document.getElementById("vehicle-select");
  const fillupTime = document.getElementById("fillup-time").value;
  const locationText = document.getElementById("location-text");
  const odometerDisplay = document.getElementById("odometer-display");
  const odometerInput = document.getElementById("odometer");

  if (!vehicleSelect.value) {
    clearAutoManagedOdometer({ force: true });
    if (locationText) {
      locationText.textContent = "Select a vehicle to see location";
    }
    if (odometerDisplay) {
      odometerDisplay.textContent = "Last known: --";
    }
    updateMpgReadiness();
    return;
  }

  try {
    if (locationText) {
      locationText.textContent = "Loading location...";
    }
    if (odometerDisplay) {
      odometerDisplay.textContent = "Loading...";
    }

    // Determine if we should use "now" or a specific timestamp
    const useNow = !fillupTime || isNearCurrentTime(fillupTime);

    let url = `/api/vehicle-location?imei=${encodeURIComponent(vehicleSelect.value)}`;
    if (useNow) {
      url += "&use_now=true";
    } else {
      url += `&timestamp=${encodeURIComponent(new Date(fillupTime).toISOString())}`;
    }

    const response = await apiRaw(url);

    if (!response.ok) {
      // Handle specific error cases
      if (response.status === 404) {
        // No trip data for this vehicle
        if (locationText) {
          locationText.textContent = "No trip data available";
        }
        if (odometerDisplay) {
          odometerDisplay.textContent = "Enter odometer reading";
        }
        if (odometerInput) {
          odometerInput.placeholder = "Enter miles";
        }
        if (map && marker) {
          marker.remove();
        }
        currentLocation = null;
        return;
      }
      const errorData = await response.json().catch(() => ({}));
      throw new Error(
        errorData.detail || `Failed to fetch location (${response.status})`
      );
    }

    const data = await response.json();
    currentLocation = data;

    // Update map
    if (data.latitude != null && data.longitude != null) {
      updateMap(data.latitude, data.longitude);
      if (locationText) {
        locationText.textContent = data.address
          ? truncateText(data.address, 40)
          : `${data.latitude.toFixed(4)}, ${data.longitude.toFixed(4)}`;
      }
    } else {
      if (locationText) {
        locationText.textContent = "Location not available";
      }
      if (map && marker) {
        marker.remove();
      }
    }

    if (odometerDisplay) {
      odometerDisplay.textContent = "Use estimate or enter odometer";
    }
    if (odometerInput) {
      odometerInput.placeholder = "Enter miles";
    }
  } catch {
    if (locationText) {
      locationText.textContent = "Error loading location";
    }
    if (odometerDisplay) {
      odometerDisplay.textContent = "Last known: --";
    }
    currentLocation = null;
  } finally {
    updateMpgReadiness();
  }
}

/**
 * Truncate text with ellipsis
 */
function truncateText(text, maxLength) {
  if (!text || text.length <= maxLength) {
    return text;
  }
  return `${text.substring(0, maxLength - 3)}...`;
}

/**
 * Check if a datetime string is near the current time (within 5 minutes)
 */
function isNearCurrentTime(datetimeString) {
  const inputTime = new Date(datetimeString);
  const now = new Date();
  const diff = Math.abs(now - inputTime);
  return diff < 5 * 60 * 1000; // 5 minutes in milliseconds
}

/**
 * Update map with location
 */
function updateMap(lat, lon) {
  if (!map) {
    return;
  }

  // Remove existing marker
  if (marker) {
    marker.remove();
  }

  // Add new marker
  marker = new mapboxgl.Marker({ color: readMapColor("--manual-navy") }).setLngLat([lon, lat]).addTo(map);

  // Fly to location
  map.flyTo({
    center: [lon, lat],
    zoom: 14,
    duration: 1000,
  });
}

/**
 * Calculate total cost
 */
function calculateTotalCost() {
  const gallons = parseFloat(document.getElementById("gallons").value) || 0;
  const pricePerGallon =
    parseFloat(document.getElementById("price-per-gallon").value) || 0;
  const totalCostInput = document.getElementById("total-cost");

  if (gallons > 0 && pricePerGallon > 0) {
    totalCostInput.value = (gallons * pricePerGallon).toFixed(2);
  } else {
    totalCostInput.value = "";
  }
}

function parseOptionalNumber(value) {
  const n = parseFloat(value);
  return Number.isFinite(n) ? n : null;
}

function clearOdometerSourceState(odometerInput) {
  if (!odometerInput) {
    return;
  }
  delete odometerInput.dataset.autoOdometerValue;
  delete odometerInput.dataset.odometerSource;
  delete odometerInput.dataset.odometerEstimated;
}

function isAutoManagedOdometer(odometerInput) {
  if (!odometerInput) {
    return false;
  }
  const autoValue = odometerInput.dataset.autoOdometerValue;
  return (
    !odometerInput.value || (autoValue != null && odometerInput.value === autoValue)
  );
}

function clearAutoManagedOdometer({ force = false } = {}) {
  const odometerInput = document.getElementById("odometer");
  if (!odometerInput) {
    return;
  }
  if (force || isAutoManagedOdometer(odometerInput)) {
    odometerInput.value = "";
    clearOdometerSourceState(odometerInput);
  }
}

function setOdometerFromSource(value, source, { estimated = false } = {}) {
  const odometerInput = document.getElementById("odometer");
  if (!odometerInput) {
    return;
  }
  const normalizedValue = String(value);
  odometerInput.value = normalizedValue;
  odometerInput.dataset.autoOdometerValue = normalizedValue;
  odometerInput.dataset.odometerSource = source || DEFAULT_ODOMETER_SOURCE;
  odometerInput.dataset.odometerEstimated = estimated ? "true" : "false";
}

function markOdometerManual() {
  const odometerInput = document.getElementById("odometer");
  if (!odometerInput || !odometerInput.value) {
    clearOdometerSourceState(odometerInput);
    return;
  }
  delete odometerInput.dataset.autoOdometerValue;
  odometerInput.dataset.odometerSource = DEFAULT_ODOMETER_SOURCE;
  odometerInput.dataset.odometerEstimated = "false";
}

function getOdometerSourcePayload(odometerValue, isNoOdo) {
  if (isNoOdo || odometerValue == null) {
    return {
      odometer_source: null,
      odometer_is_estimated: false,
    };
  }

  const odometerInput = document.getElementById("odometer");
  const source = odometerInput?.dataset.odometerSource || DEFAULT_ODOMETER_SOURCE;
  return {
    odometer_source: source,
    odometer_is_estimated:
      source === "estimated" || odometerInput?.dataset.odometerEstimated === "true",
  };
}

function getMpgReadinessData(override = null) {
  const isNoOdo =
    override?.isNoOdo ?? document.getElementById("odometer-not-recorded").checked;
  const odometer =
    override?.odometer ??
    parseOptionalNumber(document.getElementById("odometer").value);
  const gallons =
    override?.gallons ?? parseOptionalNumber(document.getElementById("gallons").value);
  const isFullTank =
    override?.isFullTank ?? document.getElementById("full-tank").checked;
  const missedPrevious =
    override?.missedPrevious ?? document.getElementById("missed-previous").checked;

  return {
    hasGallons: Number.isFinite(gallons) && gallons > 0,
    hasOdometer: !isNoOdo && Number.isFinite(odometer) && odometer >= 0,
    isFullTank,
    missedPrevious,
  };
}

function getMpgReadiness(override = null) {
  const state = getMpgReadinessData(override);

  if (!state.hasGallons) {
    return {
      state: "warning",
      title: "Enter gallons to continue",
      body: "Gallons are required before this fill-up can be saved.",
    };
  }

  if (state.missedPrevious) {
    return {
      state: "warning",
      title: "MPG paused for this entry",
      body: state.isFullTank
        ? "You marked a missed fill-up, so MPG is intentionally not calculated for accuracy."
        : "This partial fill will also break the MPG chain until the next complete full-tank anchor.",
    };
  }

  if (!state.isFullTank) {
    return {
      state: "info",
      title: "Saved as a partial fill",
      body: "Costs and gallons will be tracked, but MPG is skipped for partial/top-off fill-ups.",
    };
  }

  if (!state.hasOdometer) {
    return {
      state: "warning",
      title: "Add an odometer reading",
      body: "MPG needs an odometer reading on this fill-up.",
    };
  }

  return {
    state: "success",
    title: "MPG eligible on save",
    body: "This entry can calculate MPG using your latest full-tank anchor.",
  };
}

function syncMpgRuleControls() {
  const fullTank = document.getElementById("full-tank");
  const missedPrevious = document.getElementById("missed-previous");
  const missedLabel = document.getElementById("missed-previous-label");
  if (!fullTank || !missedPrevious) {
    return;
  }

  missedPrevious.disabled = false;
  if (missedLabel) {
    missedLabel.classList.remove("is-disabled");
  }
}

function updateMpgReadiness(override = null) {
  const container = document.getElementById("mpg-readiness");
  const title = document.getElementById("mpg-readiness-title");
  const body = document.getElementById("mpg-readiness-body");
  if (!container || !title || !body) {
    return;
  }

  const readiness = getMpgReadiness(override);
  container.dataset.state = readiness.state;
  title.textContent = readiness.title;
  body.textContent = readiness.body;
}

/**
 * Set current time in datetime input
 */
function setCurrentTime() {
  const now = new Date();
  const offset = now.getTimezoneOffset();
  const localTime = new Date(now.getTime() - offset * 60 * 1000);
  const timeString = localTime.toISOString().slice(0, 16);
  document.getElementById("fillup-time").value = timeString;
  updateMpgReadiness();
}

/**
 * Set up event listeners
 */
function setupEventListeners(signal) {
  // Vehicle selection change
  document.getElementById("vehicle-select").addEventListener(
    "change",
    async (event) => {
      const selected = event.target.value || null;
      setStorage("selectedVehicleImei", selected);
      clearAutoManagedOdometer({ force: true });
      currentLocation = null;
      await updateLocationAndOdometer();
      await loadRecentFillups();
      await loadStatistics();
    },
    signal ? { signal } : false
  );

  // Fill-up time change
  document.getElementById("fillup-time").addEventListener(
    "change",
    () => {
      clearAutoManagedOdometer();
      updateLocationAndOdometer();
    },
    signal ? { signal } : false
  );

  // Use Now button
  document.getElementById("use-now-btn").addEventListener(
    "click",
    () => {
      setCurrentTime();
      clearAutoManagedOdometer();
      updateLocationAndOdometer();
    },
    signal ? { signal } : false
  );

  // Calculate total cost when price or gallons change
  document.getElementById("gallons").addEventListener(
    "input",
    () => {
      calculateTotalCost();
      updateMpgReadiness();
    },
    signal ? { signal } : false
  );
  document.getElementById("price-per-gallon").addEventListener(
    "input",
    () => {
      calculateTotalCost();
      updateMpgReadiness();
    },
    signal ? { signal } : false
  );

  // Form submission
  document
    .getElementById("gas-fillup-form")
    .addEventListener("submit", handleFormSubmit, signal ? { signal } : false);

  // Cancel edit
  document
    .getElementById("cancel-edit-btn")
    .addEventListener("click", resetFormState, signal ? { signal } : false);

  // Odometer Not Recorded toggle
  document.getElementById("odometer-not-recorded").addEventListener(
    "change",
    (e) => {
      const odoInput = document.getElementById("odometer");
      if (e.target.checked) {
        odoInput.value = "";
        clearOdometerSourceState(odoInput);
        odoInput.disabled = true;
        odoInput.placeholder = "Not recorded";
      } else {
        odoInput.disabled = false;
        odoInput.placeholder = "Miles";
      }
      updateMpgReadiness();
    },
    signal ? { signal } : false
  );

  document.getElementById("odometer").addEventListener(
    "input",
    () => {
      markOdometerManual();
      updateMpgReadiness();
    },
    signal ? { signal } : false
  );

  document.getElementById("full-tank").addEventListener(
    "change",
    () => {
      syncMpgRuleControls();
      updateMpgReadiness();
    },
    signal ? { signal } : false
  );

  document
    .getElementById("missed-previous")
    .addEventListener("change", updateMpgReadiness, signal ? { signal } : false);

  // Auto-calc Odometer
  document
    .getElementById("auto-calc-odometer")
    .addEventListener("click", autoCalcOdometer, signal ? { signal } : false);

  // Fill-up list actions (edit/delete)
  const fillupList = document.getElementById("fillup-list");
  fillupList?.addEventListener(
    "click",
    (event) => {
      const target =
        event.target instanceof Element ? event.target : event.target?.parentElement;
      const button = target?.closest("[data-action]");
      if (!button) {
        return;
      }
      const action = button.getAttribute("data-action");
      const fillupId = button.getAttribute("data-fillup-id");
      if (!fillupId) {
        return;
      }
      if (action === "edit") {
        editFillup(fillupId);
      } else if (action === "delete") {
        deleteFillup(fillupId);
      }
    },
    signal ? { signal } : false
  );

  // Advanced section toggle
  const advancedToggle = document.getElementById("advanced-toggle");
  const advancedContent = document.getElementById("advanced-content");

  if (advancedToggle && advancedContent) {
    advancedToggle.addEventListener(
      "click",
      () => {
        const isExpanded = advancedToggle.getAttribute("aria-expanded") === "true";
        advancedToggle.setAttribute("aria-expanded", !isExpanded);
        // Use classList toggle for better CSS control
        if (isExpanded) {
          advancedContent.classList.remove("is-expanded");
          advancedContent.style.display = "none";
        } else {
          advancedContent.style.display = "flex";
          advancedContent.classList.add("is-expanded");
        }

        // Resize map when shown
        if (!isExpanded && map) {
          setTimeout(() => map.resize(), 100);
        }
      },
      signal ? { signal } : false
    );
  }

  syncMpgRuleControls();
  updateMpgReadiness();
}

/**
 * Auto-calculate odometer
 */
async function autoCalcOdometer() {
  const imei = document.getElementById("vehicle-select").value;
  const fillupTime = document.getElementById("fillup-time").value;
  const odoInput = document.getElementById("odometer");
  const odoCheck = document.getElementById("odometer-not-recorded");
  const autoCalcBtn = document.getElementById("auto-calc-odometer");

  if (!imei) {
    showError("Please select a vehicle first");
    return;
  }
  if (odoCheck.checked) {
    showError("Please uncheck 'Not Recorded' first");
    return;
  }

  try {
    // Show loading state
    autoCalcBtn.innerHTML =
      '<span class="spinner-border spinner-border-sm" role="status" aria-hidden="true"></span>';
    autoCalcBtn.disabled = true;

    const timestamp = new Date(fillupTime).toISOString();
    const response = await apiRaw(
      `/api/vehicles/estimate-odometer?imei=${encodeURIComponent(imei)}&timestamp=${encodeURIComponent(timestamp)}`
    );

    if (!response.ok) {
      throw new Error("Failed to estimate odometer");
    }

    const result = await response.json();

    if (result.estimated_odometer !== null) {
      const isExactManualAnchor = result.confidence === "exact";
      setOdometerFromSource(
        result.estimated_odometer,
        isExactManualAnchor ? "manual" : "estimated",
        {
          estimated: !isExactManualAnchor,
        }
      );
      // Visual feedback
      odoInput.classList.add("is-valid");
      setTimeout(() => {
        odoInput.classList.remove("is-valid");
      }, 1000);
      if (isExactManualAnchor) {
        showSuccess("Trusted odometer (exact manual reading)");
      } else {
        const confidence =
          result.confidence === "calibrated" ? "calibrated" : "low confidence";
        showSuccess(
          `Estimated odometer (${confidence}, ${result.distance_diff} mi from anchor)`
        );
      }
      updateMpgReadiness();
    } else {
      showError("Could not estimate: No previous/next trusted odometer found.");
    }
  } catch {
    showError("Failed to auto-calculate odometer");
  } finally {
    // Restore button
    autoCalcBtn.innerHTML = '<i class="fas fa-magic"></i>';
    autoCalcBtn.disabled = false;
    updateMpgReadiness();
  }
}

/**
 * Handle form submission
 */
async function handleFormSubmit(e) {
  e.preventDefault();

  const submitButton = document.getElementById("submit-btn");
  const spinner = document.getElementById("submit-spinner");
  const fillupId = document.getElementById("fillup-id").value;
  const isEdit = Boolean(fillupId);

  try {
    // Show loading state
    submitButton.disabled = true;
    spinner.style.display = "inline-block";

    // Gather form data
    const isNoOdo = document.getElementById("odometer-not-recorded").checked;
    const odometerValue = isNoOdo
      ? null
      : parseOptionalNumber(document.getElementById("odometer").value);
    const odometerPayload = getOdometerSourcePayload(odometerValue, isNoOdo);

    const formData = {
      imei: document.getElementById("vehicle-select").value,
      fillup_time: new Date(document.getElementById("fillup-time").value).toISOString(),
      gallons: parseFloat(document.getElementById("gallons").value),
      price_per_gallon: parseOptionalNumber(
        document.getElementById("price-per-gallon").value
      ),
      total_cost: parseOptionalNumber(document.getElementById("total-cost").value),
      odometer: odometerValue,
      ...odometerPayload,
      latitude: currentLocation?.latitude ?? null,
      longitude: currentLocation?.longitude ?? null,
      is_full_tank: document.getElementById("full-tank").checked,
      missed_previous: document.getElementById("missed-previous").checked,
    };
    const readinessBeforeSave = getMpgReadiness({
      isNoOdo,
      odometer: formData.odometer,
      gallons: formData.gallons,
      isFullTank: formData.is_full_tank,
      missedPrevious: formData.missed_previous,
    });

    // Validate
    if (!formData.imei) {
      throw new Error("Please select a vehicle");
    }
    if (!formData.gallons || formData.gallons <= 0) {
      throw new Error("Please enter a valid amount of gallons");
    }

    // Submit to API
    let url = "/api/gas-fillups";
    let method = "POST";

    if (isEdit) {
      url += `/${fillupId}`;
      method = "PUT";
    }

    const response = await apiRaw(url, {
      method,
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify(formData),
    });

    if (!response.ok) {
      const error = await response.json();
      throw new Error(
        error.detail || `Failed to ${isEdit ? "update" : "save"} fill-up`
      );
    }

    const result = await response.json();

    // Show success message
    showSuccess(`Fill-up ${isEdit ? "updated" : "recorded"} successfully!`);

    // Show calculated MPG if available
    if (result.calculated_mpg) {
      const mpgDisplay = document.getElementById("calculated-mpg");
      const mpgValue = document.getElementById("mpg-value");
      mpgValue.textContent = result.calculated_mpg.toFixed(2);
      mpgDisplay.style.display = "flex";

      setTimeout(() => {
        mpgDisplay.style.display = "none";
      }, 5000);
    } else if (readinessBeforeSave.state !== "success") {
      notificationManager.show(
        `Saved without MPG: ${readinessBeforeSave.body}`,
        "info"
      );
    } else {
      notificationManager.show(
        "Saved. MPG will appear once a valid previous full-tank anchor is available.",
        "info"
      );
    }

    // Reset form
    resetFormState();

    // Reload data
    await Promise.all([loadRecentFillups(), loadStatistics()]);
  } catch (error) {
    showError(error.message || `Failed to ${isEdit ? "update" : "save"} fill-up`);
  } finally {
    submitButton.disabled = false;
    spinner.style.display = "none";
  }
}

/**
 * Reset form state (clear fields, exit edit mode)
 */
function resetFormState() {
  // Preserve vehicle selection across form reset.
  const vehicleSelect = document.getElementById("vehicle-select");
  const selectedVehicle = vehicleSelect?.value || "";

  document.getElementById("gas-fillup-form").reset();

  // Clear ID and reset buttons
  document.getElementById("fillup-id").value = "";
  document.getElementById("cancel-edit-btn").style.display = "none";
  document.getElementById("submit-btn-text").textContent = "Save Fill-up";
  document.getElementById("form-badge").style.display = "none";

  // Reset Odometer check
  const odoInput = document.getElementById("odometer");
  const odoCheck = document.getElementById("odometer-not-recorded");
  odoCheck.checked = false;
  odoInput.disabled = false;
  odoInput.placeholder = "Miles";
  clearOdometerSourceState(odoInput);

  // Reset helper text
  document.getElementById("location-text").textContent =
    "Select a vehicle to see location";
  document.getElementById("odometer-display").textContent = "Last known: --";
  document.getElementById("calculated-mpg").style.display = "none";
  syncMpgRuleControls();

  // Collapse advanced section
  const advancedToggle = document.getElementById("advanced-toggle");
  const advancedContent = document.getElementById("advanced-content");
  if (advancedToggle && advancedContent) {
    advancedToggle.setAttribute("aria-expanded", "false");
    advancedContent.style.display = "none";
  }

  if (selectedVehicle) {
    // Re-select it after a tick because reset clears it
    setTimeout(() => {
      vehicleSelect.value = selectedVehicle;
      setCurrentTime(); // Reset time to now
      currentLocation = null; // Clear old location data
      if (marker) {
        marker.remove();
      }
      updateLocationAndOdometer(); // Fetch fresh "now" data
      updateMpgReadiness();
    }, 0);
  } else {
    setCurrentTime();
    updateMpgReadiness();
  }
}

/**
 * Load recent fill-ups
 */
async function loadRecentFillups() {
  const vehicleSelect = document.getElementById("vehicle-select");
  const fillupList = document.getElementById("fillup-list");
  const historyCount = document.getElementById("history-count");

  try {
    let url = "/api/gas-fillups?limit=100";
    if (vehicleSelect.value) {
      url += `&imei=${encodeURIComponent(vehicleSelect.value)}`;
    }

    const response = await apiRaw(url);
    if (!response.ok) {
      throw new Error("Failed to load fill-ups");
    }

    const fillups = await response.json();
    recentFillups = fillups; // Store globally
    renderFuelCharts(fillups);
    const listed = fillups.slice(0, LISTED_FILLUPS);

    // Update count badge
    if (historyCount) {
      historyCount.textContent = listed.length;
    }

    if (fillups.length === 0) {
      fillupList.innerHTML = `
        <div class="empty-state" id="empty-state">
          <div class="empty-icon">
            <i class="fas fa-gas-pump"></i>
          </div>
          <h3 class="empty-title">No fill-ups yet</h3>
          <p class="empty-text">Record your first fill-up to start tracking your fuel efficiency.</p>
        </div>
      `;
      return;
    }

    fillupList.innerHTML = listed.map((fillup) => createFillupItem(fillup)).join("");
  } catch {
    fillupList.innerHTML =
      '<p class="text-center text-danger p-4">Error loading fill-ups</p>';
  }
}

/**
 * Create HTML for a fill-up item
 */
function getFillupId(fillup) {
  return String(fillup?._id || fillup?.id || "");
}

function createFillupItem(fillup) {
  const fillupId = getFillupId(fillup);
  const date = new Date(fillup.fillup_time);
  const dateStr = date.toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    year: date.getFullYear() !== new Date().getFullYear() ? "numeric" : undefined,
  });
  const timeStr = date.toLocaleTimeString("en-US", {
    hour: "numeric",
    minute: "2-digit",
    hour12: true,
  });

  const totalCost = fillup.total_cost != null ? Number(fillup.total_cost) : null;
  const mpgValue = fillup.calculated_mpg != null ? Number(fillup.calculated_mpg) : null;
  const ppg = fillup.price_per_gallon != null ? Number(fillup.price_per_gallon) : null;

  const cost =
    totalCost != null && Number.isFinite(totalCost) ? `$${totalCost.toFixed(2)}` : "--";
  const mpg =
    mpgValue != null && Number.isFinite(mpgValue) && mpgValue > 0
      ? mpgValue.toFixed(1)
      : "--";
  const pricePerGallon =
    ppg != null && Number.isFinite(ppg) && ppg > 0 ? `$${ppg.toFixed(2)}` : "--";
  const fillType = fillup.is_full_tank ? "Full" : "Partial";
  const odometerValue =
    fillup.odometer != null
      ? `${Math.round(fillup.odometer).toLocaleString()} mi${
          fillup.odometer_is_estimated ? " est." : ""
        }`
      : "--";

  // Lookup vehicle name
  const vehicle = vehicles.find((v) => v.imei === fillup.imei);
  const vehicleName = vehicle
    ? vehicle.custom_name || `Vehicle ${vehicle.vin || vehicle.imei.slice(-4)}`
    : fillup.vin || fillup.imei?.slice(-4) || "Unknown";

  return `
    <div class="fillup-item" id="fillup-item-${fillupId}">
      <div class="fillup-header">
        <div class="fillup-main">
          <span class="fillup-date">${dateStr} at ${timeStr}</span>
          <span class="fillup-vehicle">${vehicleName}</span>
        </div>
        <span class="fillup-amount">${Number(fillup.gallons).toFixed(2)} gal</span>
      </div>

      <div class="fillup-details">
        <div class="fillup-detail">
          <span class="fillup-detail-label">Total Cost</span>
          <span class="fillup-detail-value">${cost}</span>
        </div>
        <div class="fillup-detail">
          <span class="fillup-detail-label">Price/Gallon</span>
          <span class="fillup-detail-value">${pricePerGallon}</span>
        </div>
        <div class="fillup-detail">
          <span class="fillup-detail-label">MPG</span>
          <span class="fillup-detail-value">${mpg}</span>
        </div>
        <div class="fillup-detail">
          <span class="fillup-detail-label">Odometer</span>
          <span class="fillup-detail-value">${odometerValue}</span>
        </div>
        <div class="fillup-detail">
          <span class="fillup-detail-label">Fill Type</span>
          <span class="fillup-detail-value">${fillType}</span>
        </div>
      </div>

      <div class="fillup-actions">
        <button data-action="edit"
                data-fillup-id="${fillupId}"
                title="Edit"
                aria-label="Edit fill-up">
          <i class="fas fa-edit"></i>
        </button>
        <button data-action="delete"
                data-fillup-id="${fillupId}"
                title="Delete"
                aria-label="Delete fill-up">
          <i class="fas fa-trash"></i>
        </button>
      </div>
    </div>
  `;
}

/**
 * Edit a fill-up
 */
function editFillup(id) {
  const fillup = recentFillups.find((f) => getFillupId(f) === String(id));
  if (!fillup) {
    return;
  }

  // Expand advanced section
  const advancedToggle = document.getElementById("advanced-toggle");
  const advancedContent = document.getElementById("advanced-content");
  if (advancedToggle && advancedContent) {
    advancedToggle.setAttribute("aria-expanded", "true");
    advancedContent.style.display = "flex";
    advancedContent.classList.add("is-expanded");
    // Resize map
    if (map) {
      setTimeout(() => map.resize(), 100);
    }
  }

  // Switch to edit mode UI
  document.getElementById("fillup-id").value = getFillupId(fillup);
  document.getElementById("submit-btn-text").textContent = "Update Fill-up";
  document.getElementById("cancel-edit-btn").style.display = "block";
  document.getElementById("form-badge").style.display = "inline-flex";

  // Populate form
  document.getElementById("vehicle-select").value = fillup.imei;

  // Format date for datetime-local input
  const dateObj = new Date(fillup.fillup_time);
  const offset = dateObj.getTimezoneOffset();
  const localTime = new Date(dateObj.getTime() - offset * 60 * 1000);
  document.getElementById("fillup-time").value = localTime.toISOString().slice(0, 16);

  document.getElementById("gallons").value = fillup.gallons;
  document.getElementById("price-per-gallon").value = fillup.price_per_gallon || "";
  document.getElementById("total-cost").value = fillup.total_cost || "";

  // Odometer handling
  const odoInput = document.getElementById("odometer");
  const odoCheck = document.getElementById("odometer-not-recorded");

  if (fillup.odometer === null || fillup.odometer === undefined) {
    odoCheck.checked = true;
    odoInput.value = "";
    odoInput.disabled = true;
    odoInput.placeholder = "Not recorded";
    clearOdometerSourceState(odoInput);
  } else {
    odoCheck.checked = false;
    odoInput.value = fillup.odometer;
    odoInput.disabled = false;
    odoInput.placeholder = "Miles";
    odoInput.dataset.odometerSource = fillup.odometer_source || DEFAULT_ODOMETER_SOURCE;
    odoInput.dataset.odometerEstimated = fillup.odometer_is_estimated
      ? "true"
      : "false";
    if (fillup.odometer_source && fillup.odometer_source !== DEFAULT_ODOMETER_SOURCE) {
      odoInput.dataset.autoOdometerValue = String(fillup.odometer);
    } else {
      delete odoInput.dataset.autoOdometerValue;
    }
  }

  document.getElementById("full-tank").checked = Boolean(fillup.is_full_tank);
  document.getElementById("missed-previous").checked = Boolean(fillup.missed_previous);
  syncMpgRuleControls();
  updateMpgReadiness();

  // Set location state
  currentLocation = {
    latitude: fillup.latitude,
    longitude: fillup.longitude,
    odometer: fillup.odometer,
  };

  // Update map marker
  if (fillup.latitude != null && fillup.longitude != null) {
    updateMap(fillup.latitude, fillup.longitude);
    document.getElementById("location-text").textContent = "Location from record";
    document.getElementById("odometer-display").textContent =
      fillup.odometer != null
        ? `${Math.round(fillup.odometer).toLocaleString()} mi${
            fillup.odometer_is_estimated ? " est." : ""
          }`
        : "Not recorded";
  } else {
    if (marker) {
      marker.remove();
      marker = null;
    }
    document.getElementById("location-text").textContent = "Location not recorded";
    document.getElementById("odometer-display").textContent =
      fillup.odometer != null
        ? `${Math.round(fillup.odometer).toLocaleString()} mi${
            fillup.odometer_is_estimated ? " est." : ""
          }`
        : "Not recorded";
  }

  // Scroll to form
  document
    .querySelector(".form-section")
    .scrollIntoView({ behavior: "smooth", block: "start" });
}

/**
 * Delete a fill-up
 */
async function deleteFillup(id) {
  const confirmed = await confirmationDialog.show({
    title: "Delete Fill-up",
    message: "Are you sure you want to delete this fill-up record?",
    confirmText: "Delete",
    confirmButtonClass: "btn-danger",
  });

  if (!confirmed) {
    return;
  }

  try {
    const response = await apiRaw(`/api/gas-fillups/${id}`, {
      method: "DELETE",
    });

    if (!response.ok) {
      throw new Error("Failed to delete fill-up");
    }

    showSuccess("Fill-up deleted successfully");

    // If we were editing this one, reset the form
    if (document.getElementById("fillup-id").value === id) {
      resetFormState();
    }

    await Promise.all([loadRecentFillups(), loadStatistics()]);
  } catch {
    showError("Failed to delete fill-up");
  }
}

/**
 * Load statistics
 */
async function loadStatistics() {
  const vehicleSelect = document.getElementById("vehicle-select");

  try {
    let url = "/api/gas-statistics";
    if (vehicleSelect.value) {
      url += `?imei=${encodeURIComponent(vehicleSelect.value)}`;
    }

    const response = await apiRaw(url);
    if (!response.ok) {
      throw new Error("Failed to load statistics");
    }

    const stats = await response.json();

    // Update stats display
    document.getElementById("total-fillups").textContent = stats.total_fillups || 0;
    document.getElementById("total-spent").textContent =
      `$${formatInteger(stats.total_cost || 0)}`;
    document.getElementById("avg-mpg").textContent = stats.average_mpg
      ? stats.average_mpg.toFixed(1)
      : "--";
  } catch {
    // Error loading statistics - silently ignore
  }
}
