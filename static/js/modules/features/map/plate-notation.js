/**
 * Plate notation — the cartographic caption on the map's lower edge.
 * Center coordinates, zoom, and a scale bar, set in microtype like a chart
 * plate. Purely informational.
 */

import store from "../../core/store.js";

function formatCoords(center) {
  const lat = Math.abs(center.lat).toFixed(4);
  const lon = Math.abs(center.lng).toFixed(4);
  const ns = center.lat >= 0 ? "N" : "S";
  const ew = center.lng >= 0 ? "E" : "W";
  return `${lat}°${ns} ${lon}°${ew}`;
}

export default function initPlateNotation({ registerCleanup }) {
  const coordsEl = document.getElementById("plate-coords");
  const zoomEl = document.getElementById("plate-zoom");
  const scaleEl = document.getElementById("plate-scale");
  const map = store.map || window.map;
  if (!coordsEl || !zoomEl || !scaleEl || !map?.on) {
    return;
  }

  let rafId = null;

  const syncView = () => {
    rafId = null;
    try {
      coordsEl.textContent = formatCoords(map.getCenter());
      zoomEl.textContent = `Z${map.getZoom().toFixed(1)}`;
    } catch {
      /* map may be mid-teardown */
    }
  };

  const requestSync = () => {
    if (rafId === null) {
      rafId = requestAnimationFrame(syncView);
    }
  };

  map.on("move", requestSync);

  registerCleanup(() => {
    map.off?.("move", requestSync);
    if (rafId !== null) {
      cancelAnimationFrame(rafId);
      rafId = null;
    }
  });

  const ScaleControl = globalThis.mapboxgl?.ScaleControl;
  if (ScaleControl) {
    const scale = new ScaleControl({ maxWidth: 120, unit: "imperial" });
    scaleEl.replaceChildren(scale.onAdd(map));
    registerCleanup(() => scale.onRemove());
  }

  syncView();
}
