import assert from "node:assert/strict";
import test from "node:test";

import {
  buildGeometryPreviewMarkup,
  renderGeometryPreview,
} from "../static/js/modules/visits/preview-map-renderer.js";
import { assertHasId, readStaticJs, readTemplate } from "./helpers/fs-smoke.js";

test("geometry preview renderer outputs inline svg for polygon boundaries", () => {
  const markup = buildGeometryPreviewMarkup(
    {
      type: "Polygon",
      coordinates: [
        [
          [-97.744, 30.267],
          [-97.742, 30.267],
          [-97.742, 30.269],
          [-97.744, 30.269],
          [-97.744, 30.267],
        ],
      ],
    },
    {
      fill: "#6f8fce",
      line: "#8aa7df",
    }
  );

  assert.match(markup, /<svg/);
  assert.match(markup, /data-preview-geometry="Polygon"/);
  assert.match(markup, /data-preview-background="grid"/);
  assert.match(markup, /<path/);
  assert.doesNotMatch(markup, /mapboxgl/i);
});

test("geometry preview renderer uses cached image background when available", () => {
  const markup = buildGeometryPreviewMarkup(
    {
      type: "Polygon",
      coordinates: [
        [
          [-97.744, 30.267],
          [-97.742, 30.267],
          [-97.742, 30.269],
          [-97.744, 30.269],
          [-97.744, 30.267],
        ],
      ],
    },
    {
      fill: "#6f8fce",
      line: "#8aa7df",
    },
    {
      backgroundImageUrl: "/api/places/place-1/preview.png?v=abc&mode=card",
      previewBounds: [-97.746, 30.266, -97.74, 30.27],
    }
  );

  assert.match(markup, /data-preview-background="map"/);
  assert.match(markup, /data-layer="map-background"/);
  assert.match(
    markup,
    /src="\/api\/places\/place-1\/preview\.png\?v=abc&amp;mode=card"/
  );
  assert.match(markup, /<img\b[^>]*loading="lazy"[^>]*decoding="async"/);
  assert.match(markup, /fetchpriority="low"/);
  assert.match(markup, /preserveAspectRatio="xMidYMid slice"/);
  assert.doesNotMatch(markup, /<image\b/);
  assert.doesNotMatch(markup, /data-layer="grid"/);
});

test("preview replacement removes the prior image and boundary together", () => {
  const actions = [];
  const container = {
    querySelector(selector) {
      actions.push(["find", selector]);
      return { remove: () => actions.push(["remove"]) };
    },
    insertAdjacentHTML(position, markup) {
      actions.push(["insert", position, markup]);
    },
    classList: {
      add: (name) => actions.push(["add", name]),
      remove: (name) => actions.push(["removeClass", name]),
    },
  };
  assert.equal(
    renderGeometryPreview(
      container,
      { type: "Point", coordinates: [-97.744, 30.267] },
      { fill: "#6f8fce", line: "#8aa7df" },
      {
        backgroundImageUrl: '/preview.png?theme="light"',
        previewBounds: [-98, 30, -97, 31],
      }
    ),
    true
  );
  assert.deepEqual(actions.slice(0, 2), [["find", ".map-preview-graphic"], ["remove"]]);
  assert.match(actions[2][2], /^<div class="map-preview-graphic"/);
  assert.match(actions[2][2], /theme=&quot;light&quot;/);
  assert.deepEqual(actions.at(-1), ["add", "has-map"]);

  assert.equal(renderGeometryPreview(container, null, {}), false);
  assert.deepEqual(actions.at(-1), ["removeClass", "has-map"]);
});

test("visits controller renders preview cards without a hard preview-map cap", () => {
  const controllerSource = readStaticJs(
    "modules",
    "features",
    "visits",
    "visits-controller.js"
  );

  assert.match(controllerSource, /renderGeometryPreview\(/);
  assert.doesNotMatch(controllerSource, /MAX_ACTIVE_PREVIEW_MAPS/);
  assert.doesNotMatch(controllerSource, /Preview paused to keep map stable/);
});

test("visits page keeps cached preview refresh controls wired", () => {
  const template = readTemplate("visits.html");
  const controllerSource = readStaticJs(
    "modules",
    "features",
    "visits",
    "visits-controller.js"
  );
  const dataServiceSource = readStaticJs("modules", "visits", "data-service.js");

  assertHasId(template, "refresh-place-previews", "visits template");
  assert.match(controllerSource, /refreshPlacePreviews/);
  assert.match(controllerSource, /previewImageUrls/);
  assert.match(controllerSource, /getCurrentPreviewTheme/);
  assert.match(controllerSource, /previewBounds/);
  assert.match(dataServiceSource, /\/api\/places\/previews\/backfill/);
});

test("visits page re-renders place previews when theme changes", () => {
  const visitsIndexSource = readStaticJs("modules", "features", "visits", "index.js");

  assert.match(visitsIndexSource, /data-bs-theme/);
  assert.match(visitsIndexSource, /page\.renderPlaces\?\.\(\)/);
});
