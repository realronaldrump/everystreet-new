import { createMap } from "../../map-core.js";
import { readToken } from "../../core/theme-tokens.js";
import store from "../../core/store.js";
import {
  formatDuration,
  formatMiles,
  formatSpeed,
  formatTripTime,
  sanitizeLocation,
} from "../../utils.js";
import { placeName, tripTitle } from "../../utils/trip-title.js";

export function tripGeometry(trip) {
  for (let value of [trip.matchedGps, trip.gps]) {
    try {
      if (typeof value === "string") value = JSON.parse(value);
      if (value?.type === "Feature") value = value.geometry;
      if (["LineString", "Point", "MultiLineString"].includes(value?.type))
        return value;
    } catch {
      /* A malformed optional trace must not hide the trip record. */
    }
  }
  return null;
}

/** The clock times and where the trip ended, in one line. */
function describeHours(trip) {
  const clock = (value) =>
    formatTripTime(value, trip.startTimeZone, { hour: "numeric", minute: "2-digit" });
  const [start, end] = [clock(trip.startTime), clock(trip.endTime)];
  const hours = start && end ? `${start} to ${end}` : (start ?? end ?? "");
  const town = sanitizeLocation(trip.destination)
    .split(",")
    .slice(1, 3)
    .map((part) => part.trim())
    .filter(Boolean)
    .join(", ");
  return [hours, town].filter(Boolean).join(" · ");
}

export default async function initTripDetail({ api, signal, cleanup } = {}) {
  const root = document.getElementById("trip-detail");
  if (!root) return;
  const find = (id) => root.querySelector(`#trip-detail-${id}`);
  const toolsUrl = new URL("/trips", location.origin);
  const filters = store.get("filters") || {};
  for (const [param, value] of [
    ["start", filters.startDate],
    ["end", filters.endDate],
    ["vehicle", filters.vehicle],
    ["highlight", root.dataset.tripId],
  ]) {
    if (value) toolsUrl.searchParams.set(param, value);
  }
  find("tools").href = toolsUrl.href;
  let map = null;
  const observer = new ResizeObserver(() => map?.resize());
  cleanup?.(() => {
    observer.disconnect();
    map?.remove();
    map = null;
  });
  function showMap(geometry) {
    try {
      map = createMap("trip-detail-map", { center: [-98, 39], zoom: 3 });
      observer.observe(find("map"));
      const render = () => {
        if (signal?.aborted || !map || map.getSource("detail-trip")) return;
        map.addSource("detail-trip", {
          type: "geojson",
          data: { type: "Feature", properties: {}, geometry },
        });
        const isPoint = geometry.type === "Point";
        const ink = readToken("--map-trip-path");
        const halo = readToken("--basemap-halo");
        if (isPoint) {
          map.addLayer({
            id: "detail-trip",
            type: "circle",
            source: "detail-trip",
            paint: {
              "circle-radius": 7,
              "circle-color": ink,
              "circle-stroke-width": 2,
              "circle-stroke-color": halo,
            },
          });
        } else {
          map.addLayer({
            id: "detail-trip-halo",
            type: "line",
            source: "detail-trip",
            layout: { "line-cap": "round", "line-join": "round" },
            paint: { "line-width": 8, "line-color": halo },
          });
          map.addLayer({
            id: "detail-trip",
            type: "line",
            source: "detail-trip",
            layout: { "line-cap": "round", "line-join": "round" },
            paint: { "line-width": 4, "line-color": ink },
          });
        }
        const coordinates = isPoint
          ? [geometry.coordinates]
          : geometry.type === "MultiLineString"
            ? geometry.coordinates.flat()
            : geometry.coordinates;
        const bounds = coordinates.reduce(
          (box, [lng, lat]) => [
            Math.min(box[0], lng),
            Math.min(box[1], lat),
            Math.max(box[2], lng),
            Math.max(box[3], lat),
          ],
          [180, 90, -180, -90]
        );
        if (coordinates.length)
          map.fitBounds(
            [
              [bounds[0], bounds[1]],
              [bounds[2], bounds[3]],
            ],
            { padding: 40, maxZoom: 16, duration: 0 }
          );
        map.resize();
      };
      if (map.isStyleLoaded()) render();
      else map.once("load", render);
    } catch {
      find("map").hidden = true;
      find("map-note").textContent =
        "The map could not load. Your trip information is still available.";
    }
  }

  try {
    const { trip } = await api.get(
      `/api/trips/${encodeURIComponent(root.dataset.tripId)}`,
      { cache: false }
    );
    if (signal?.aborted) return;
    if (!trip) throw new Error("This trip is unavailable.");
    find("date").textContent =
      formatTripTime(trip.startTime, trip.startTimeZone, {
        weekday: "long",
        month: "long",
        day: "numeric",
        year: "numeric",
      }) ?? "Trip";
    find("title").textContent = tripTitle(trip);
    find("hours").textContent = describeHours(trip);
    const seconds = Math.max(
      0,
      (new Date(trip.endTime) - new Date(trip.startTime)) / 1000
    );
    for (const [label, value] of [
      ["Distance", formatMiles(trip.distance)],
      ["Duration", formatDuration(seconds)],
      ["Average speed", formatSpeed(trip.avgSpeed)],
      ["Top speed", formatSpeed(trip.maxSpeed)],
    ]) {
      const item = document.createElement("div");
      const term = document.createElement("dt");
      const description = document.createElement("dd");
      term.textContent = label;
      description.textContent = value;
      item.append(term, description);
      find("metrics").append(item);
    }
    find("body").hidden = false;
    find("status").hidden = true;
    find("share").addEventListener(
      "click",
      async () => {
        try {
          await navigator.clipboard.writeText(
            new URL(
              `/trips/${encodeURIComponent(root.dataset.tripId)}`,
              location.origin
            ).href
          );
          if (!signal?.aborted) find("share").textContent = "Link copied";
        } catch {
          if (!signal?.aborted) {
            find("status").hidden = false;
            find("status").textContent = "Copy the trip URL from your address bar.";
          }
        }
      },
      { signal }
    );
    const geometry = tripGeometry(trip);
    if (!geometry) {
      find("route").hidden = true;
      find("map-note").textContent = "No route trace was recorded for this trip.";
      return;
    }
    const views = [...root.querySelectorAll("[data-trip-view]")];
    const showView = (view) => {
      for (const button of views) {
        button.setAttribute("aria-pressed", String(button.dataset.tripView === view));
      }
      find("relief").hidden = view !== "relief";
      find("map").hidden = view !== "map";
      if (view === "map" && !map) showMap(geometry);
    };
    for (const button of views) {
      button.addEventListener("click", () => showView(button.dataset.tripView), {
        signal,
      });
    }
    if (geometry.type === "Point") {
      root.querySelector(".segmented-control").hidden = true;
      showView("map");
      return;
    }
    const [{ createReliefPlate }, { surveyTrip }] = await Promise.all([
      import("../../relief/plate.js"),
      import("../../relief/subjects.js"),
    ]);
    if (signal?.aborted) return;
    createReliefPlate(find("relief"), {
      signal,
      inks: {
        driven: "--map-trip-path",
        undriven: "--map-undriveable",
        fresh: "--map-route",
      },
      key: [],
    }).show("the route", (options) =>
      surveyTrip(
        {
          geometry,
          miles: Number(trip.distance),
          from: placeName(trip.startLocation) ?? "Start",
          to: placeName(trip.destination) ?? "Finish",
        },
        options
      )
    );
  } catch (error) {
    if (!signal?.aborted)
      find("status").textContent =
        error.status === 404
          ? "This trip no longer exists."
          : "This trip could not load. Close and reopen it to retry.";
  }
}
