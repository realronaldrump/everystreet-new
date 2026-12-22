import assert from "node:assert/strict";
import test from "node:test";

import {
  describePrices,
  fuelSeries,
  monthTicks,
} from "../static/js/modules/features/gas-tracking/chart.js";
import { matches } from "../static/js/modules/ui/site-index.js";
import { tripTitle } from "../static/js/modules/utils/trip-title.js";

test("the index matches every word typed, in any order and any case", () => {
  assert.ok(matches("springs GLEN", "Glenwood Springs, Garfield County"));
  assert.ok(matches("gas", "Fuel", "gas mpg"));
  assert.ok(!matches("glenwood waco", "Glenwood Springs, Garfield County"));
});

test("a trip is titled by its two places", () => {
  assert.equal(
    tripTitle({ startLocation: "Home", destination: "Grand Avenue, Glenwood Springs" }),
    "Home to Grand Avenue"
  );
  assert.equal(
    tripTitle({ startLocation: "Home", destination: "Home" }),
    "Round trip from Home"
  );
  assert.equal(tripTitle({ startLocation: "Unknown", destination: null }), "Trip");
  assert.equal(
    tripTitle({ startLocation: null, destination: { name: "Airport" } }),
    "Trip to Airport"
  );
});

test("fuel history runs oldest first and skips fill-ups without the figure", () => {
  const fillups = [
    { fillup_time: "2026-12-12T18:45:00Z", price_per_gallon: 4.42, calculated_mpg: 20 },
    { fillup_time: "2026-10-06T18:10:00Z", price_per_gallon: 5.4, calculated_mpg: null },
    { fillup_time: "2026-02-07T18:55:00Z", price_per_gallon: 2.19, calculated_mpg: 0 },
  ];
  const prices = fuelSeries(fillups, "price_per_gallon");
  assert.deepEqual(
    prices.map((point) => point.y),
    [2.19, 5.4, 4.42]
  );
  assert.equal(fuelSeries(fillups, "calculated_mpg").length, 1);
  assert.equal(
    describePrices(prices),
    "The last fill-up cost $4.42 a gallon. Prices have run from $2.19 in Feb 2026 to $5.40 in Oct 2026."
  );
  assert.equal(
    describePrices([{ x: 0, y: 3 }, { x: 1, y: 3 }]),
    "Every fill-up cost $3.00 a gallon."
  );
});

test("the fuel axis is marked on the first of the month", () => {
  const at = (...date) => new Date(...date).getTime();
  const ticks = monthTicks(at(2026, 1, 4), at(2026, 11, 15), 6);
  assert.ok(ticks.length <= 6);
  assert.equal(ticks[0].value, at(2026, 2, 1));
  for (const { value } of ticks) {
    assert.equal(new Date(value).getDate(), 1);
  }
});
