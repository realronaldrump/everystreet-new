/**
 * Live Navigation GPS Module
 * Handles geolocation, speed calculation, and progress smoothing
 */

import geolocationService from "../geolocation-service.js";
import { bearing, distanceMeters } from "./live-navigation-geo.js";

export function fixTime(timestamp) {
  return typeof timestamp === "string" ? Date.parse(timestamp) : timestamp;
}

/**
 * GPS handler class for live navigation navigation
 */
class LiveNavigationGPS {
  constructor(config = {}) {
    this.config = {
      maxProgressHistoryLength: 5,
      maxReverseJumpMeters: 50,
      maxSpeedMps: 50, // ~112 mph
      maxSpeedSamples: 6,
      ...config,
    };

    this.watchId = null;
    this.lastPosition = null;
    this.lastPositionTime = null;
    this.lastHeading = null;
    this.speedSamples = [];

    // Progress smoothing
    this.resetSmoothing();
  }

  /**
   * Check if geolocation is available
   * @returns {boolean}
   */
  static isAvailable() {
    return geolocationService.isSupported();
  }

  /**
   * Start watching user position
   * @param {Function} onPosition - Called with position data
   * @param {Function} onError - Called with GeolocationPositionError
   */
  startGeolocation(onPosition, onError) {
    this.stopGeolocation();

    if (!LiveNavigationGPS.isAvailable()) {
      onError(new Error("Geolocation not available"));
      return;
    }

    this.watchId = geolocationService.watchPosition(
      (position) => {
        const { latitude, longitude, accuracy, heading, speed } = position.coords;
        if (!Number.isFinite(latitude) || !Number.isFinite(longitude)) {
          return;
        }

        const fix = {
          lat: latitude,
          lon: longitude,
          accuracy,
          heading,
          speed,
          timestamp: position.timestamp ?? Date.now(),
        };

        onPosition(fix);
      },
      onError,
      {
        enableHighAccuracy: true,
        timeout: 10000,
        maximumAge: 1000,
      }
    );
  }

  /**
   * Stop watching user position
   */
  stopGeolocation() {
    if (this.watchId !== null) {
      geolocationService.clearWatch(this.watchId);
      this.watchId = null;
    }
  }

  /**
   * Get current position once
   * @returns {Promise<{lat: number, lon: number}>}
   */
  async getCurrentPosition() {
    if (!LiveNavigationGPS.isAvailable()) {
      throw new Error("Geolocation not available");
    }

    const position = await geolocationService.getCurrentPosition({
      enableHighAccuracy: true,
      timeout: 5000,
    });

    return {
      lat: position.coords.latitude,
      lon: position.coords.longitude,
    };
  }

  /**
   * Resolve heading from fix or calculate from last position
   * @param {Object} fix - Current position fix
   * @param {Object} closest - Closest point on route info
   * @param {Array<[number, number]>} routeCoords - Route coordinates for default
   * @returns {number|null}
   */
  resolveHeading(fix, closest, routeCoords) {
    let heading = Number.isFinite(fix.heading) ? fix.heading : null;

    if (
      heading === null &&
      this.lastPosition &&
      (this.lastPosition.lon !== fix.lon || this.lastPosition.lat !== fix.lat)
    ) {
      heading = bearing(
        [this.lastPosition.lon, this.lastPosition.lat],
        [fix.lon, fix.lat]
      );
    }

    if (heading === null && closest && closest.index < routeCoords.length - 1) {
      heading = bearing(routeCoords[closest.index], routeCoords[closest.index + 1]);
    }

    this.lastHeading = heading;
    return heading;
  }

  /**
   * Resolve speed from fix or calculate from movement
   * @param {Object} fix - Current position fix
   * @returns {number|null} Speed in m/s
   */
  resolveSpeed(fix) {
    const now = fixTime(fix.timestamp);
    if (
      !Number.isFinite(now) ||
      (this.lastPositionTime !== null && now <= this.lastPositionTime)
    ) {
      return this.getAverageSpeed();
    }
    let speedMps = Number.isFinite(fix.speed) && fix.speed >= 0 ? fix.speed : null;

    if (this.lastPositionTime !== null && now - this.lastPositionTime > 120000) {
      this.speedSamples = [];
    } else if (
      speedMps === null &&
      this.lastPosition &&
      this.lastPositionTime !== null
    ) {
      const distance = distanceMeters(
        [this.lastPosition.lon, this.lastPosition.lat],
        [fix.lon, fix.lat]
      );
      speedMps = distance / ((now - this.lastPositionTime) / 1000);
    }

    if (Number.isFinite(speedMps) && speedMps <= this.config.maxSpeedMps) {
      this.speedSamples.push(speedMps);
      if (this.speedSamples.length > this.config.maxSpeedSamples) {
        this.speedSamples.shift();
      }
    }

    // Update last position
    this.lastPosition = { lat: fix.lat, lon: fix.lon };
    this.lastPositionTime = now;

    return this.getAverageSpeed();
  }

  /**
   * Get average speed from samples
   * @returns {number|null}
   */
  getAverageSpeed() {
    if (this.speedSamples.length === 0) {
      return null;
    }
    const sum = this.speedSamples.reduce((acc, v) => acc + v, 0);
    return sum / this.speedSamples.length;
  }

  /**
   * Progress smoothing algorithm - reduces GPS jitter
   * @param {number} rawProgress - Raw progress distance
   * @returns {number} Smoothed progress
   */
  smoothProgress(rawProgress, now = Date.now()) {
    if (!Number.isFinite(now) || now <= this.lastProgressTime)
      return this.lastValidProgress;
    const timeDelta = (now - this.lastProgressTime) / 1000;
    this.lastProgressTime = now;
    // Rejected GPS jumps must not influence the moving average on later fixes.
    if (this.lastValidProgress - rawProgress > this.config.maxReverseJumpMeters) {
      if (++this.reverseSamples < 3) return this.lastValidProgress;
      this.progressHistory = [];
    }
    this.reverseSamples = 0;

    const limit = this.lastValidProgress + this.config.maxSpeedMps * timeDelta;
    const clampedProgress = Math.min(rawProgress, limit);
    this.progressHistory.push(clampedProgress);
    if (this.progressHistory.length > this.config.maxProgressHistoryLength) {
      this.progressHistory.shift();
    }

    const avg =
      this.progressHistory.reduce((a, b) => a + b, 0) / this.progressHistory.length;

    this.lastValidProgress = Math.min(limit, clampedProgress * 0.7 + avg * 0.3);
    return this.lastValidProgress;
  }

  /**
   * Reset smoothing state
   */
  resetSmoothing(progress = 0, now = Date.now()) {
    this.progressHistory = [progress];
    this.lastValidProgress = progress;
    this.lastProgressTime = now;
    this.reverseSamples = 0;
  }

  /**
   * Reset all state
   */
  reset() {
    this.stopGeolocation();
    this.lastPosition = null;
    this.lastPositionTime = null;
    this.lastHeading = null;
    this.speedSamples = [];
    this.resetSmoothing();
  }
}

export default LiveNavigationGPS;
