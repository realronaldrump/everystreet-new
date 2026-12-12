import apiClient from "../core/api-client.js";

export function rangeParams({ start, end, imei }) {
  const params = new URLSearchParams({ start_date: start, end_date: end });
  if (imei) params.set("imei", imei);
  return params;
}

export function fetchTimePeriodTrips(params, signal) {
  return apiClient.get(`/api/time-period-trips?${params}`, { signal });
}

export function fetchDrilldownTrips(params, signal) {
  return apiClient.get(`/api/drilldown-trips?${params}`, { signal });
}

export async function loadAllData(dateRange, signal) {
  const params = rangeParams(dateRange);
  params.set("include_movement", "false");
  params.set("include_patterns", "true");
  const insights = await apiClient.get(`/api/driving-insights?${params}`, { signal });
  if (!insights?.patterns || !Number.isInteger(insights.total_trips)) {
    throw new Error("Incomplete driving recap");
  }
  return { insights, analytics: insights.patterns };
}

export function fetchMovement(dateRange, signal, refresh = false) {
  const params = rangeParams(dateRange);
  if (refresh) params.set("refresh", "true");
  return apiClient.get(`/api/movement-insights?${params}`, { signal });
}
