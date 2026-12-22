/**
 * The index: one search over every page, coverage area and trip, opened from
 * the header or with Cmd/Ctrl+K. It reads like the back of a manual: ruled
 * groups, each entry led by dots to its figure.
 */

import { createFeatureApi } from "../core/feature-api.js";
import { tripTitle } from "../utils/trip-title.js";
import { debounce, formatTripTime, isAbortError } from "../utils.js";

const AREAS_SHOWN = 6;
const TRIPS_SHOWN = 6;

/** Other words people use for a page. */
const ALSO_KNOWN_AS = {
  "/gas-tracking": "gas mpg fill-up price",
  "/control-center": "sync storage map data",
  "/map-matching": "snap gps",
  "/coverage-route-planner": "plan drive undriven",
  "/vehicles": "car odometer",
};

/** Every word typed must appear somewhere in the entry. */
export function matches(query, ...texts) {
  const text = texts.join(" ").toLowerCase();
  return query
    .toLowerCase()
    .split(/\s+/)
    .every((word) => text.includes(word));
}

function pageEntries() {
  const viewer = window.AUTH_CONTEXT?.viewerMode;
  const links = [...document.querySelectorAll("#mobile-nav-drawer .drawer-nav a")]
    .filter((link) => !(viewer && link.closest(".owner-only")))
    .map((link) => ({
      href: link.getAttribute("href"),
      name: link.textContent.trim(),
    }));
  return [{ href: "/", name: "Home" }, ...links];
}

function areaEntry(area) {
  return {
    href: `/coverage-management/${area.id}/journal`,
    name: area.display_name.split(",").slice(0, 2).join(","),
    detail: `${Number(area.coverage_percentage || 0).toFixed(1)}% driven`,
  };
}

function tripEntry(trip) {
  const date = formatTripTime(trip.startTime, trip.startTimeZone, {
    month: "short",
    day: "numeric",
    year: "numeric",
  });
  return {
    href: `/trips/${encodeURIComponent(trip.transactionId)}`,
    name: tripTitle(trip),
    detail: [date, trip.distance > 0 && `${Number(trip.distance).toFixed(1)} mi`]
      .filter(Boolean)
      .join(" · "),
  };
}

function initSiteIndex() {
  const dialog = document.getElementById("site-index");
  const input = document.getElementById("site-index-input");
  const results = document.getElementById("site-index-results");
  const status = document.getElementById("site-index-status");
  const viewer = window.AUTH_CONTEXT?.viewerMode;
  let areas = [];
  let trips = { rows: [], total: 0 };
  let request = null;

  const options = () => [...results.querySelectorAll('[role="option"]')];

  function select(option) {
    for (const other of options()) {
      other.setAttribute("aria-selected", String(other === option));
    }
    if (option) {
      input.setAttribute("aria-activedescendant", option.id);
      option.scrollIntoView({ block: "nearest" });
    } else {
      input.removeAttribute("aria-activedescendant");
    }
  }

  function group(title, entries) {
    const section = document.createElement("div");
    const heading = document.createElement("p");
    heading.className = "site-index-heading";
    heading.id = `site-index-${title.split(" ").at(-1).toLowerCase()}`;
    heading.textContent = title;
    section.setAttribute("role", "group");
    section.setAttribute("aria-labelledby", heading.id);
    section.append(
      heading,
      ...entries.map(({ href, name, detail = "" }, index) => {
        const link = document.createElement("a");
        link.id = `${heading.id}-${index}`;
        link.className = "site-index-entry";
        link.href = href;
        link.tabIndex = -1;
        link.setAttribute("role", "option");
        for (const [className, text] of [
          ["site-index-name", name],
          ["site-index-leader", ""],
          ["site-index-detail", detail],
        ]) {
          const part = document.createElement("span");
          part.className = className;
          part.textContent = text;
          link.append(part);
        }
        return link;
      })
    );
    return section;
  }

  /** Redraw; late results keep the highlighted entry, a new query starts at the top. */
  function render({ keep = true } = {}) {
    const held =
      keep && results.querySelector('[aria-selected="true"]')?.getAttribute("href");
    const query = input.value.trim();
    const pages = pageEntries().filter(
      ({ href, name }) => !query || matches(query, name, ALSO_KNOWN_AS[href] || "")
    );
    const areaRows = areas
      .filter((area) => !query || matches(query, area.display_name))
      .slice(0, AREAS_SHOWN)
      .map(areaEntry);
    const tripRows = trips.rows.map(tripEntry);
    results.replaceChildren(
      ...[
        [query ? "Pages" : "All pages", pages],
        ["Coverage areas", areaRows],
        [query ? "Trips" : "Recent trips", tripRows],
      ]
        .filter(([, entries]) => entries.length)
        .map(([title, entries]) => group(title, entries))
    );
    const count = pages.length + areaRows.length + tripRows.length;
    if (request) {
      status.textContent = "Searching trips…";
    } else if (!count) {
      status.textContent = `Nothing in the index matches “${query}”.`;
    } else if (query && trips.total > tripRows.length) {
      status.textContent = `Showing the latest ${tripRows.length} of ${trips.total.toLocaleString()} matching trips.`;
    } else {
      status.textContent = "";
    }
    const list = options();
    select(list.find((option) => option.getAttribute("href") === held) ?? list[0]);
  }

  async function searchTrips() {
    request?.abort();
    const active = new AbortController();
    request = active;
    render();
    try {
      const response = await createFeatureApi({ signal: active.signal }).post(
        "/api/trips/datatable",
        {
          draw: 1,
          start: 0,
          length: TRIPS_SHOWN,
          search: { value: input.value.trim() },
          order: [{ column: 0, dir: "desc" }],
          columns: [{ data: "startTime" }],
          filters: {},
        }
      );
      trips = { rows: response.data, total: response.recordsFiltered };
    } catch (error) {
      if (active.signal.aborted || isAbortError(error)) return;
      trips = { rows: [], total: 0 };
      request = null;
      render();
      status.textContent = "Trips could not be searched. Try again in a moment.";
      return;
    }
    if (request !== active) return;
    request = null;
    render();
  }

  const searchSoon = debounce(() => {
    if (dialog.open) void searchTrips();
  }, 200);

  async function open() {
    input.value = "";
    dialog.showModal();
    render({ keep: false });
    if (viewer) return;
    void searchTrips();
    try {
      const response = await createFeatureApi().get("/api/coverage/areas");
      const drivenAt = (area) => Date.parse(area.last_coverage_trip_at ?? "") || 0;
      areas = response.areas.sort((a, b) => drivenAt(b) - drivenAt(a));
      render();
    } catch (error) {
      console.warn("Coverage areas are missing from the index", error);
    }
  }

  document.getElementById("site-index-open").addEventListener("click", open);
  document.addEventListener("keydown", (event) => {
    if (event.key?.toLowerCase() !== "k" || !(event.metaKey || event.ctrlKey)) return;
    event.preventDefault();
    if (dialog.open) dialog.close();
    else void open();
  });
  dialog.addEventListener("close", () => {
    request?.abort();
    request = null;
  });
  dialog.addEventListener("click", (event) => {
    // The dialog itself is only hit outside its panel; a link closes it as it goes.
    if (event.target === dialog || event.target.closest("a, .site-index-close")) {
      dialog.close();
    }
  });
  results.addEventListener("pointermove", (event) => {
    const option = event.target.closest('[role="option"]');
    if (option && option.getAttribute("aria-selected") !== "true") select(option);
  });
  input.addEventListener("input", () => {
    render({ keep: false });
    if (!viewer) searchSoon();
  });
  input.addEventListener("keydown", (event) => {
    const list = options();
    const current = list.findIndex(
      (option) => option.getAttribute("aria-selected") === "true"
    );
    const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
    if (step && list.length) {
      event.preventDefault();
      select(list[(current + step + list.length) % list.length]);
    } else if (event.key === "Enter" && list[current]) {
      event.preventDefault();
      list[current].click();
    }
  });
}

if (typeof document !== "undefined" && document.getElementById("site-index")) {
  initSiteIndex();
}
