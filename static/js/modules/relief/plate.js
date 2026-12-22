/**
 * The relief plate: a block of real ground turned by hand, over a scale that
 * inks it in order. The scale is a small chart of its own (segments driven by
 * date, or elevation by mile) with a range input laid across it.
 */

import { createReliefScene } from "./scene.js";

const PLAY_SECONDS = 9;
const WIDTHS = [2.4, 1.3, 1, 1.4];

const MARKUP = `
  <div class="relief-sheet">
    <canvas class="relief-canvas" tabindex="0" role="application"></canvas>
    <div class="relief-pins" aria-hidden="true"></div>
    <p class="relief-callout" data-relief="callout" hidden></p>
    <div class="relief-controls" role="group" aria-label="View">
      <button type="button" class="relief-control" data-relief="in" aria-label="Zoom in">
        <i class="fas fa-plus" aria-hidden="true"></i>
      </button>
      <button type="button" class="relief-control" data-relief="out" aria-label="Zoom out">
        <i class="fas fa-minus" aria-hidden="true"></i>
      </button>
      <button type="button" class="relief-control" data-relief="north" aria-label="Reset the view">
        <svg class="relief-north" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
          <path class="relief-north-lit" d="M12 2 L12 17 L6 21 Z" />
          <path class="relief-north-shade" d="M12 2 L12 17 L18 21 Z" />
        </svg>
      </button>
    </div>
    <div class="relief-status">
      <p data-relief="status" role="status"></p>
      <button type="button" class="btn btn-secondary btn-sm" data-relief="retry" hidden>
        Try again
      </button>
    </div>
  </div>
  <div class="relief-time" data-relief="time">
    <button type="button" class="relief-play" data-relief="play" aria-label="Play">
      <i class="fas fa-play" aria-hidden="true"></i>
    </button>
    <div class="relief-scale">
      <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true" focusable="false">
        <path class="relief-scale-area" />
        <path class="relief-scale-area is-inked" />
        <path class="relief-scale-line" />
      </svg>
      <input type="range" class="relief-range" data-relief="range" min="0" max="1" step="any" value="1" />
    </div>
    <p class="relief-readout">
      <strong data-relief="reading"></strong>
      <span data-relief="detail"></span>
    </p>
  </div>
  <div class="relief-foot">
    <ul class="relief-key" data-relief="key"></ul>
    <p class="relief-note" data-relief="note"></p>
  </div>
`;

function untilNear(host, signal) {
  return new Promise((resolve) => {
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          observer.disconnect();
          resolve();
        }
      },
      { rootMargin: "400px" }
    );
    observer.observe(host);
    signal?.addEventListener("abort", () => observer.disconnect(), { once: true });
  });
}

/**
 * @param {HTMLElement} host
 * @param {object} options
 * @param {AbortSignal} [options.signal] ends the plate with its page
 * @param {Record<string, string>} options.inks token names for the scene
 * @param {[string, string][]} options.key ink name and what it marks
 */
export function createReliefPlate(host, { signal, inks, key }) {
  host.classList.add("relief-plate");
  host.innerHTML = MARKUP;
  const part = (name) => host.querySelector(`[data-relief="${name}"]`);
  const canvas = host.querySelector(".relief-canvas");
  const pinLayer = host.querySelector(".relief-pins");
  const range = part("range");
  part("key").replaceChildren(
    ...key.map(([ink, label]) => {
      const item = document.createElement("li");
      item.style.setProperty("--key-ink", `var(${inks[ink]})`);
      item.textContent = label;
      return item;
    })
  );

  let opening = null;
  let scene = null;
  let subject = null;
  let request = null;
  let playing = 0;
  let value = 0;
  let lastSurvey = null;

  const toFraction = (at) => {
    const [from, to] = subject.span;
    return to > from ? (at - from) / (to - from) : 1;
  };

  /** Print a scale position on everything but the scene itself. */
  function printValue(at) {
    value = at;
    const fraction = Math.max(0, Math.min(1, toFraction(at)));
    const [reading, detail] = subject.read(at);
    host.style.setProperty("--at", fraction);
    range.value = String(fraction);
    range.setAttribute("aria-valuetext", `${reading}, ${detail}`);
    part("reading").textContent = reading;
    part("detail").textContent = detail;
  }

  function setValue(at, fresh = 0) {
    printValue(at);
    scene.setInked(at, fresh);
  }

  function setPlaying(on) {
    cancelAnimationFrame(playing);
    playing = 0;
    const button = part("play");
    button.setAttribute("aria-label", on ? "Pause" : "Play");
    button.firstElementChild.className = `fas ${on ? "fa-pause" : "fa-play"}`;
    if (!on) {
      return;
    }
    const [from, to] = subject.span;
    const start = value >= to ? from : value;
    const begun = performance.now();
    const tick = (now) => {
      const at = start + ((to - from) * (now - begun)) / (PLAY_SECONDS * 1000);
      if (at >= to) {
        setValue(to);
        setPlaying(false);
        return;
      }
      setValue(at, subject.fresh);
      playing = requestAnimationFrame(tick);
    };
    playing = requestAnimationFrame(tick);
  }

  function placePins() {
    subject.pins.forEach((pin, index) => {
      const at = scene.locate(...pin.place(value));
      const element = pinLayer.children[index];
      if (at && element) {
        element.style.transform = `translate(${at[0]}px, ${at[1]}px)`;
      }
    });
  }

  function onFrame({ yaw, inked }) {
    if (!subject) {
      return;
    }
    host.style.setProperty("--north", `${-yaw}rad`);
    if (inked !== value) {
      printValue(inked);
    }
    placePins();
  }

  function onPoint(hit) {
    const callout = part("callout");
    callout.hidden = !hit || !subject?.describe;
    if (callout.hidden) {
      return;
    }
    const [title, detail] = subject.describe(hit.stroke);
    const strong = document.createElement("strong");
    strong.textContent = title;
    callout.replaceChildren(strong, detail);
    const edge = canvas.clientWidth - callout.offsetWidth - 8;
    callout.style.transform = `translate(${Math.max(8, Math.min(hit.x + 14, edge))}px, ${Math.max(
      8,
      hit.y - callout.offsetHeight - 14
    )}px)`;
  }

  function drawScale({ profile }) {
    const points = profile.map(
      (level, i) =>
        `${((i / (profile.length - 1)) * 100).toFixed(2)} ${(100 - level * 96).toFixed(2)}`
    );
    const line = `M${points.join("L")}`;
    host.querySelector(".relief-scale-line").setAttribute("d", line);
    for (const area of host.querySelectorAll(".relief-scale-area")) {
      area.setAttribute("d", `${line}L100 100L0 100Z`);
    }
  }

  function drawPins({ pins }) {
    pinLayer.replaceChildren(
      ...pins.map(({ text }) => {
        const pin = document.createElement("span");
        pin.className = text ? "relief-pin" : "relief-pin is-moving";
        if (text) {
          const label = document.createElement("span");
          label.textContent = text;
          pin.append(label);
        }
        return pin;
      })
    );
  }

  /** One renderer per plate, however many subjects it shows. */
  function openScene() {
    opening ??= createReliefScene(canvas, {
      inks,
      widths: WIDTHS,
      signal,
      onFrame,
      onPoint,
    }).catch((error) => {
      opening = null;
      throw error;
    });
    return opening;
  }

  function report(state, message = "") {
    host.dataset.state = state;
    host.setAttribute("aria-busy", String(state === "loading"));
    part("status").textContent = message;
    part("retry").hidden = state !== "error";
  }

  /**
   * Draw a subject, replacing the current one once it is ready.
   * @param {string} name printed while the survey is fetched
   * @param {(options: {signal: AbortSignal}) => Promise<object>} survey
   */
  async function show(name, survey) {
    lastSurvey = [name, survey];
    request?.abort();
    request = new AbortController();
    const current = request.signal;
    if (subject) {
      setPlaying(false);
    }
    report("loading", `Drawing ${name}…`);
    try {
      await untilNear(host, current);
      const next = await survey({ signal: current });
      scene = await openScene();
      if (current.aborted) {
        return;
      }
      subject = next;
      canvas.setAttribute(
        "aria-label",
        `Relief of ${next.name}. Arrow keys turn it; plus and minus zoom.`
      );
      drawScale(next);
      drawPins(next);
      part("note").textContent =
        `${next.note} Elevation © Mapbox. Streets © OpenStreetMap contributors.`;
      part("time").hidden = next.span[0] === next.span[1];
      printValue(next.span[0]);
      scene.show(next);
      report("ready");
    } catch (error) {
      if (current.aborted || signal?.aborted) {
        return;
      }
      console.warn("Relief plate failed", error);
      report("error", `The relief of ${name} could not be drawn.`);
    }
  }

  const listen = (name, type, handler) =>
    part(name).addEventListener(type, handler, { signal });
  listen("in", "click", () => scene?.zoomBy(1.6));
  listen("out", "click", () => scene?.zoomBy(1 / 1.6));
  listen("north", "click", () => scene?.resetView());
  listen("play", "click", () => subject && setPlaying(!playing));
  listen("retry", "click", () => show(...lastSurvey));
  listen("range", "input", () => {
    if (!subject) {
      return;
    }
    setPlaying(false);
    const [from, to] = subject.span;
    setValue(from + (to - from) * Number(range.value));
  });

  signal?.addEventListener(
    "abort",
    () => {
      request?.abort();
      cancelAnimationFrame(playing);
      opening?.then(
        (opened) => opened.destroy(),
        () => {}
      );
    },
    { once: true }
  );

  return { show };
}
