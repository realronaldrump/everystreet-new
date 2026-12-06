import assert from "node:assert/strict";
import test from "node:test";

import { formatTripDateTime } from "../static/js/modules/insights/modal.js";
import {
  formatTripTime,
  tripLocalParts,
} from "../static/js/modules/utils/formatting.js";

// ICU may separate "8:53" and "AM" with a narrow no-break space.
const plain = (text) => String(text).replace(/\s/gu, " ");
const CLOCK = { hour: "numeric", minute: "2-digit" };

// A Waco trip Bouncie shows as 8:53 AM to 9:00 AM Central on Jan 29, 2026.
const WACO_TRIP = {
  transactionId: "waco-trip",
  startTime: "2026-01-29T14:53:03Z",
  endTime: "2026-01-29T15:00:48Z",
  startTimeZone: "-0600",
};

test("trip times read on the trip's own clock for every stored zone form", () => {
  for (const zone of ["-0600", "-06:00", "America/Chicago"]) {
    assert.equal(plain(formatTripTime(WACO_TRIP.startTime, zone, CLOCK)), "8:53 AM");
  }
  assert.equal(
    plain(formatTripTime("2026-07-01T14:53:00Z", "America/Chicago", CLOCK)),
    "9:53 AM",
    "named zones follow daylight saving time"
  );
  assert.equal(plain(formatTripTime(WACO_TRIP.startTime, "UTC", CLOCK)), "2:53 PM");
});

test("trips without a usable zone fall back to the viewer's zone", () => {
  const viewer = WACO_TRIP.startTime;
  const expected = new Date(viewer).toLocaleString("en-US", CLOCK);
  for (const zone of [null, undefined, "", "  ", "Mars/Olympus", "-2500"]) {
    assert.equal(formatTripTime(viewer, zone, CLOCK), expected);
  }
  assert.equal(
    formatTripDateTime(viewer, null),
    new Date(viewer).toLocaleString("en-US", {
      year: "numeric",
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
      hour12: true,
    }),
    "the Insights drill-down no longer falls back to UTC"
  );
});

test("missing or invalid trip timestamps produce no text", () => {
  for (const value of [null, undefined, "", "not-a-time"]) {
    assert.equal(formatTripTime(value, "-0600", CLOCK), null);
    assert.equal(tripLocalParts(value, "-0600"), null);
  }
});

test("trip-local parts give the calendar day, hour and weekday where it ran", () => {
  assert.deepEqual(tripLocalParts("2026-01-30T05:20:00Z", "-0600"), {
    dateKey: "2026-01-29",
    hour: 23,
    weekday: 4,
  });
  assert.deepEqual(tripLocalParts("2026-01-30T06:20:00Z", "America/Chicago"), {
    dateKey: "2026-01-30",
    hour: 0,
    weekday: 5,
  });
});

test("map popup shows the trip on Bouncie's clock", async () => {
  const { default: tripInteractions } = await import(
    "../static/js/modules/trip-interactions.js"
  );

  const html = plain(tripInteractions.createPopupContent({ properties: WACO_TRIP }));

  assert.match(html, /Thu, Jan 29, 2026/);
  assert.match(html, /8:53 AM – 9:00 AM/);
});

test("map popup names the end day when the trip crosses its own midnight", async () => {
  const { default: tripInteractions } = await import(
    "../static/js/modules/trip-interactions.js"
  );

  const overnight = plain(
    tripInteractions.createPopupContent({
      properties: {
        transactionId: "overnight",
        startTime: "2026-01-30T05:40:00Z",
        endTime: "2026-01-30T06:20:00Z",
        startTimeZone: "-0600",
      },
    })
  );
  const sameDay = plain(
    tripInteractions.createPopupContent({
      properties: {
        transactionId: "same-day",
        startTime: "2026-01-30T06:40:00Z",
        endTime: "2026-01-30T07:20:00Z",
        startTimeZone: "-0600",
      },
    })
  );

  assert.match(overnight, /Thu, Jan 29, 2026/);
  assert.match(overnight, /11:40 PM – Jan 30, 12:20 AM/);
  assert.match(sameDay, /Fri, Jan 30, 2026/);
  assert.match(sameDay, /12:40 AM – 1:20 AM/);
});

test("smart trip titles judge evenings and weekends on the trip's clock", async () => {
  const { generateSmartTitle } = await import(
    "../static/js/modules/features/trips/presentation.js"
  );

  // Friday 8:00 PM in Waco is Saturday 02:00 UTC.
  const fridayNight = {
    distance: 12,
    startTime: "2026-01-31T02:00:00Z",
    startTimeZone: "-0600",
  };

  assert.equal(generateSmartTitle(fridayNight), "Evening Drive");
  assert.equal(
    generateSmartTitle({ ...fridayNight, startTimeZone: "UTC" }),
    "Weekend Drive"
  );
});
