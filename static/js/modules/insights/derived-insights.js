/**
 * Derived Insights Module
 * Pure data derivations for the insights page.
 */

import {
  parseCalendarDate as parseYmdUtc,
  formatCalendarDate as formatYmdUtc,
} from "./formatters.js";

const MS_PER_DAY = 24 * 60 * 60 * 1000;

function toNumber(value, defaultValue = 0) {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : defaultValue;
}

function getWeekStartUtc(date) {
  const start = new Date(date);
  const day = start.getUTCDay();
  const diffToMonday = (day + 6) % 7;
  start.setUTCDate(start.getUTCDate() - diffToMonday);
  start.setUTCHours(0, 0, 0, 0);
  return start;
}

export function normalizeDailyDistances(dailyDistances = [], range = {}) {
  const byDate = new Map();
  for (const entry of dailyDistances) {
    if (!parseYmdUtc(entry?.date)) continue;
    const day = byDate.get(entry.date) || { date: entry.date, distance: 0, count: 0 };
    day.missing =
      (day.missing || 0) +
      Math.max(0, toNumber(entry.count) - toNumber(entry.distance_count, entry.count));
    day.distance += Math.max(0, toNumber(entry.distance));
    day.count += Math.max(0, toNumber(entry.count));
    byDate.set(entry.date, day);
  }
  const start = parseYmdUtc(range.start);
  const end = parseYmdUtc(range.end);
  if (start && end && start <= end) {
    const days = [];
    for (let time = start.getTime(); time <= end.getTime(); time += MS_PER_DAY) {
      const date = formatYmdUtc(new Date(time));
      days.push(byDate.get(date) || { date, distance: 0, count: 0 });
    }
    return days;
  }
  return [...byDate.values()].sort((a, b) => a.date.localeCompare(b.date));
}

export function aggregatePeriods(dailyDistances = [], mode = "weekly", range = {}) {
  const normalizedMode = mode === "monthly" ? "monthly" : "weekly";
  const buckets = new Map();

  normalizeDailyDistances(dailyDistances, range).forEach((entry) => {
    const date = parseYmdUtc(entry?.date);
    if (!date) {
      return;
    }

    const distance = toNumber(entry?.distance);
    const count = toNumber(entry?.count);

    let key = "";

    let startDate = null;
    let endDate = null;

    if (normalizedMode === "weekly") {
      startDate = getWeekStartUtc(date);
      endDate = new Date(startDate);
      endDate.setUTCDate(startDate.getUTCDate() + 6);
      key = formatYmdUtc(startDate);
    } else {
      startDate = new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), 1));
      endDate = new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth() + 1, 0));
      key = `${date.getUTCFullYear()}-${String(date.getUTCMonth() + 1).padStart(2, "0")}`;
    }

    if (!buckets.has(key)) {
      buckets.set(key, {
        key,
        start: formatYmdUtc(startDate),
        end: formatYmdUtc(endDate),
        distance: 0,
        trips: 0,
        missing: 0,
      });
    }

    const bucket = buckets.get(key);
    bucket.distance += distance;
    bucket.trips += count;
    bucket.missing += entry.missing || 0;
  });

  return [...buckets.values()]
    .sort((a, b) => a.start.localeCompare(b.start))
    .map((period) => {
      const trips = toNumber(period.trips);
      const distance = toNumber(period.distance);
      const start =
        range.start && range.start > period.start ? range.start : period.start;
      const end = range.end && range.end < period.end ? range.end : period.end;
      const isPartial =
        start !== period.start ||
        end !== period.end ||
        Boolean(range.asOf && period.end >= range.asOf);
      return {
        ...period,
        start,
        end,
        isPartial,
        distance,
        trips,
      };
    });
}

// Only compare adjacent, complete calendar periods. A zero baseline has
// a meaningful difference in miles but no meaningful percentage change.
export function computePeriodDeltas(periods) {
  return periods.map((period, index) => {
    const prior = periods[index - 1];
    const previous = prior && !prior.isPartial && !period.isPartial ? prior : null;
    const distanceDelta =
      previous && !period.missing && !previous.missing
        ? period.distance - previous.distance
        : null;
    return {
      ...period,
      previous,
      distanceDelta,
      tripsDelta: previous ? period.trips - previous.trips : null,
      distanceDeltaPct:
        distanceDelta != null && previous?.distance > 0
          ? (100 * distanceDelta) / previous.distance
          : null,
    };
  });
}

export function computeConsistencyStats(dailyDistances = [], range = {}) {
  const days = normalizeDailyDistances(dailyDistances, range);
  if (!days.length)
    return { activeDays: 0, quietDays: 0, spanDays: 0, activeDaysRatio: 0 };
  const spanDays =
    1 + (parseYmdUtc(days.at(-1).date) - parseYmdUtc(days[0].date)) / MS_PER_DAY;
  const activeDays = days.filter((day) => day.count > 0).length;
  return {
    activeDays,
    spanDays,
    quietDays: spanDays - activeDays,
    activeDaysRatio: Number(((100 * activeDays) / spanDays).toFixed(1)),
  };
}

function peakIndices(counts) {
  const max = Math.max(...counts);
  return max > 0 ? counts.flatMap((count, i) => (count === max ? [i] : [])) : [];
}

export function computeTimeSignature(timeDistribution = [], weekdayDistribution = []) {
  function distribution(rows, field, size) {
    const counts = Array(size).fill(0);
    for (const row of rows) {
      const key = row?.[field];
      if (Number.isInteger(key) && key >= 0 && key < size)
        counts[key] += Math.max(0, toNumber(row.count));
    }
    return counts;
  }
  const hourly = distribution(timeDistribution, "hour", 24);
  const weekday = distribution(weekdayDistribution, "day", 7);
  return {
    hourly,
    weekday,
    peakHours: peakIndices(hourly),
    peakDays: peakIndices(weekday),
    totalTrips: hourly.reduce((sum, count) => sum + count, 0),
  };
}

export function computeExplorationStats(topDestinations = [], totalTrips = 0) {
  const destinations = topDestinations.filter((d) => d.location && d.visits > 0);
  return {
    destinations,
    totalTrips,
    totalDestinationVisits: destinations.reduce((sum, d) => sum + d.visits, 0),
    repeated: destinations.filter((d) => d.visit_days > 1).length,
    uniquePlaces: destinations.length,
  };
}

export function computeFuelLens(totalFuel = 0, totalDistance = 0, totalTrips = 0) {
  const mpg =
    totalTrips > 0 && totalFuel > 0 && totalDistance >= 0
      ? totalDistance / totalFuel
      : null;
  return { totalFuel, totalDistance, totalTrips, mpg };
}

export function deriveInsightsSnapshot({
  insights = {},
  analytics = {},
  currentRange = {},
} = {}) {
  const days = analytics.daily_distances || [];
  const consistency = computeConsistencyStats(days, currentRange);
  const timeSignature = computeTimeSignature(
    analytics.time_distribution,
    analytics.weekday_distribution
  );
  const exploration = computeExplorationStats(
    insights.top_destinations,
    insights.total_trips
  );
  const fuelLens = computeFuelLens(
    insights.fuel_consumed_for_mpg,
    insights.fuel_distance,
    insights.fuel_trip_count
  );
  const periods = {};
  for (const mode of ["weekly", "monthly"]) {
    periods[mode] = computePeriodDeltas(aggregatePeriods(days, mode, currentRange));
  }
  return { consistency, timeSignature, exploration, fuelLens, periods };
}
