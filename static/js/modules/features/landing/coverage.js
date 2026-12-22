/**
 * Coverage on the home page: the recent-area line under the title, the road
 * sign and cartouche on the hero plate, the area count in the index, and
 * section 01, where picking an area draws its relief.
 */

import { formatNumber } from "../../utils.js";
import { getRemainingDriveableMiles } from "../navigation-core/coverage-areas.js";
import { describeRecentArea, formatAreaFigures } from "./hero.js";

const SVG_NS = "http://www.w3.org/2000/svg";
const REGISTER_ROWS = 6;
const SIGN_TEXT_WIDTH = 134;
const MAP_TITLE_WIDTH = 100;

/** Squeeze an SVG label to fit its frame instead of overflowing it. */
function fitSvgText(el, maxWidth) {
  if (!el?.getComputedTextLength) {
    return;
  }
  el.removeAttribute("textLength");
  el.removeAttribute("lengthAdjust");
  try {
    if (el.getComputedTextLength() > maxWidth) {
      el.setAttribute("textLength", String(maxWidth));
      el.setAttribute("lengthAdjust", "spacingAndGlyphs");
    }
  } catch {
    // Not rendered yet (hidden or detached); the fonts.ready pass retries.
  }
}

function renderAreaLine(line, area) {
  if (!line) {
    return;
  }
  if (!area) {
    line.hidden = true;
    return;
  }
  const name = document.createElement("strong");
  name.textContent = area.name;
  line.replaceChildren(name, formatAreaFigures(area));
  line.hidden = false;
}

function renderHeroPlate({ heroSignName, heroSignMiles, heroMapTitle }, area) {
  if (heroSignName) {
    heroSignName.textContent = area ? area.name.toUpperCase() : "EVERY STREET";
  }
  if (heroSignMiles) {
    let miles = "";
    if (area && !area.done && area.remaining !== null) {
      miles = `${area.remaining.toFixed(1)} MI`;
    } else if (area) {
      miles = `${Math.floor(area.pct)}%`;
    }
    heroSignMiles.textContent = miles;
  }
  if (heroMapTitle) {
    heroMapTitle.textContent = area?.region || area?.name || "Road Map";
  }
  const fit = () => {
    fitSvgText(heroSignName, SIGN_TEXT_WIDTH);
    fitSvgText(heroMapTitle, MAP_TITLE_WIDTH);
  };
  fit();
  document.fonts?.ready?.then(fit).catch(() => {});
}

/**
 * The title line and the hero plate follow the coverage area driven most
 * recently.
 */
export function renderRecentArea(els, areas) {
  const area = describeRecentArea(areas);
  renderAreaLine(els.areaLine, area);
  renderHeroPlate(els, area);
}

export function renderAreaCount(meta, areas) {
  if (!meta) {
    return;
  }
  const count = Array.isArray(areas) ? areas.length : 0;
  const value = meta.querySelector(".meta-value");
  const label = meta.querySelector(".meta-label");
  if (value) {
    value.textContent = formatNumber(count);
  }
  if (label) {
    label.textContent = count === 1 ? "area" : "areas";
  }
  meta.hidden = count === 0;
}

/** A hand-drawn loop in pencil, stretched around a figure. */
function createPencilRing() {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("class", "pencil-ring");
  svg.setAttribute("viewBox", "0 0 100 40");
  svg.setAttribute("preserveAspectRatio", "none");
  svg.setAttribute("aria-hidden", "true");
  svg.setAttribute("focusable", "false");
  const path = document.createElementNS(SVG_NS, "path");
  path.setAttribute(
    "d",
    "M62 4C38 1 8 6 4 19c-3 11 18 18 44 18s49-6 48-18C95 8 70 3 46 5c-10 1-19 3-26 6"
  );
  path.setAttribute("vector-effect", "non-scaling-stroke");
  svg.appendChild(path);
  return svg;
}

const areaName = (area) => area.display_name?.split(",")[0]?.trim() || "Unnamed area";

function createRegisterRow(area, fills, onPick) {
  const pct = Math.max(0, Math.min(100, Number(area.coverage_percentage)));
  const remaining = getRemainingDriveableMiles(area);
  const name = areaName(area);
  const done = pct >= 100;

  const item = document.createElement("li");
  item.className = `coverage-register-row${done ? " is-complete" : ""}`;

  const button = document.createElement("button");
  button.type = "button";
  button.className = "coverage-register-pick";
  button.dataset.areaId = area.id;
  button.setAttribute(
    "aria-label",
    `${name}: ${pct.toFixed(1)} percent driven${
      remaining !== null ? `, ${remaining.toFixed(1)} miles left` : ""
    }`
  );
  button.addEventListener("click", () => onPick(area));

  const nameEl = document.createElement("span");
  nameEl.className = "coverage-register-name";
  nameEl.textContent = name;

  const bar = document.createElement("span");
  bar.className = "survey-bar";
  bar.setAttribute("aria-hidden", "true");
  const fill = document.createElement("span");
  fill.className = "survey-fill";
  bar.appendChild(fill);
  fills.push([fill, pct]);

  const pctEl = document.createElement("span");
  pctEl.className = "coverage-register-pct";
  pctEl.textContent = `${pct.toFixed(1)}%`;
  if (pct >= 80 && !done) {
    pctEl.appendChild(createPencilRing());
  }

  const leftEl = document.createElement("span");
  leftEl.className = "coverage-register-left";
  if (done) {
    leftEl.textContent = "Complete";
  } else if (remaining !== null) {
    leftEl.textContent = `${remaining.toFixed(1)} mi left`;
  }

  button.append(nameEl, pctEl, bar, leftEl);
  item.appendChild(button);
  return item;
}

/** Section 01: the areas driven most recently, and a relief of the one picked. */
export function createCoverageSurvey(els, { signal, api }) {
  const { coverageSection, coverageRegister, coverageRelief } = els;
  const surveys = new Map();
  let shownId = null;
  let plate = null;

  function markShown() {
    for (const button of coverageRegister.querySelectorAll("button")) {
      button.setAttribute("aria-pressed", String(button.dataset.areaId === shownId));
    }
  }

  async function pick(area) {
    if (area.id === shownId) {
      return;
    }
    shownId = area.id;
    markShown();
    els.coverageShownName.textContent = areaName(area);
    const id = encodeURIComponent(area.id);
    els.coverageShownLinks.replaceChildren(
      ...[
        ["Journal", `/coverage-management/${id}/journal`],
        ["Street map", `/coverage-management?area=${id}`],
        ["Plan a route", `/coverage-route-planner?area=${id}`],
      ].map(([label, href]) => {
        const link = document.createElement("a");
        link.className = "section-link";
        link.href = href;
        link.textContent = label;
        return link;
      })
    );

    const [{ createReliefPlate }, { surveyArea }] = await Promise.all([
      import("../../relief/plate.js"),
      import("../../relief/subjects.js"),
    ]);
    if (signal?.aborted || area.id !== shownId) {
      return;
    }
    plate ??= createReliefPlate(coverageRelief, {
      signal,
      inks: {
        driven: "--map-driven",
        undriven: "--map-undriven",
        fresh: "--map-route",
      },
      key: [
        ["driven", "Driven"],
        ["undriven", "Not driven yet"],
      ],
    });
    plate.show(areaName(area), async (options) => {
      if (!surveys.has(area.id)) {
        const streets = await api.get(
          `/api/coverage/areas/${id}/journal/segments`,
          options
        );
        surveys.set(area.id, await surveyArea(areaName(area), streets, options));
      }
      return surveys.get(area.id);
    });
  }

  /** Print the register. The first call also draws the most recent area. */
  function render(areas) {
    if (!coverageSection || !coverageRegister) {
      return;
    }
    const drivenAt = (area) => Date.parse(area.last_coverage_trip_at ?? "") || 0;
    const rows = (Array.isArray(areas) ? areas : [])
      .filter((area) => Number.isFinite(Number(area?.coverage_percentage)))
      .sort((a, b) => drivenAt(b) - drivenAt(a))
      .slice(0, REGISTER_ROWS);
    coverageSection.hidden = rows.length === 0;
    if (rows.length === 0) {
      return;
    }

    // Periodic refreshes update the figures in place; only the first render
    // draws the scales and pencil rings in.
    const redraw = shownId !== null;
    const focused = document.activeElement?.dataset?.areaId;
    const fills = [];
    coverageRegister.classList.toggle("is-settled", redraw);
    coverageRegister.replaceChildren(
      ...rows.map((area) => createRegisterRow(area, fills, pick))
    );
    const setWidths = () => {
      for (const [fill, pct] of fills) {
        fill.style.width = `${pct}%`;
      }
    };
    if (redraw) {
      setWidths();
      markShown();
      coverageRegister.querySelector(`[data-area-id="${focused}"]`)?.focus();
      return;
    }
    // Let the hatching run out along each scale once the rows are painted.
    requestAnimationFrame(() => requestAnimationFrame(setWidths));
    pick(rows[0]);
  }

  return { render };
}
