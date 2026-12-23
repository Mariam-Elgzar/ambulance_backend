// ==========================================================================
// MOCK history generator - simulated past events for the demo.
// Gives the Report page and charts realistic data on first run.
// Only dataService.js should import this file.
// ==========================================================================

import { EVENT_TYPES, pickSeverity } from "./events.js";
import { EVENT_CONFIG } from "./config.js";
import { pickRandom, pickWeighted, randomInt } from "./utils.js";

const MIN_MS = 60 * 1000;
const DAY_MS = 24 * 60 * MIN_MS;

// Relative chance of an event at each hour of the day (peaks: morning, afternoon, evening).
const HOUR_WEIGHTS = [1, 1, 1, 1, 1, 2, 4, 8, 9, 6, 4, 4, 5, 6, 6, 5, 6, 8, 9, 8, 5, 3, 2, 1];
const HOURS = HOUR_WEIGHTS.map((_, hour) => hour);

const TYPE_CHOICES = [
  EVENT_TYPES.CONGESTION_DETECTED,
  EVENT_TYPES.PEDESTRIAN_DETECTED,
  EVENT_TYPES.ACCIDENT_DETECTED,
  EVENT_TYPES.AMBULANCE_DETECTED,
  EVENT_TYPES.SIGNAL_CHANGED,
];
const TYPE_WEIGHTS = [38, 22, 14, 12, 14];

// How long each type usually lasts before it was resolved (min, max in minutes).
const DURATION_MIN = {
  CONGESTION_DETECTED: [8, 35],
  ACCIDENT_DETECTED: [15, 60],
  PEDESTRIAN_DETECTED: [1, 2],
  AMBULANCE_DETECTED: [3, 4],
  SIGNAL_CHANGED: [1, 2],
};

function randomPastTime(now) {
  const dayOffset = randomInt(0, EVENT_CONFIG.historyDays - 1);
  const hour = pickWeighted(HOURS, HOUR_WEIGHTS);
  const date = new Date(now - dayOffset * DAY_MS);
  date.setHours(hour, randomInt(0, 59), randomInt(0, 59), 0);

  // Never generate "history" in the last 10 minutes (or the future).
  if (date.getTime() > now - 10 * MIN_MS) date.setTime(date.getTime() - DAY_MS);
  return date.getTime();
}

function makePastEvent(type, signal, timestampMs, durationMs, now) {
  return {
    type,
    location: signal.location,
    city: signal.city,
    lat: signal.lat,
    lng: signal.lng,
    signalId: signal.id,
    timestamp: new Date(timestampMs).toISOString(),
    severity: pickSeverity(type),
    status: "RESOLVED",
    source: "MOCK_HISTORY",
    resolvedAt: new Date(Math.min(timestampMs + durationMs, now)).toISOString(),
    resolvedBy: "SYSTEM",
  };
}

/** Returns event inputs (without IDs) - pass them to addEvents(). */
export function generateHistoryEvents(signals, count = EVENT_CONFIG.historyCount) {
  const now = Date.now();
  const events = [];

  for (let i = 0; i < count; i += 1) {
    const signal = pickRandom(signals);
    const type = pickWeighted(TYPE_CHOICES, TYPE_WEIGHTS);
    const timestampMs = randomPastTime(now);
    const [minMinutes, maxMinutes] = DURATION_MIN[type];
    const durationMs = randomInt(minMinutes, maxMinutes) * MIN_MS;

    events.push(makePastEvent(type, signal, timestampMs, durationMs, now));

    // Every ambulance detection is followed by an "emergency vehicle passed" event.
    if (type === EVENT_TYPES.AMBULANCE_DETECTED) {
      const passedAt = timestampMs + randomInt(2, 4) * MIN_MS;
      events.push(
        makePastEvent(EVENT_TYPES.EMERGENCY_VEHICLE_PASSED, signal, passedAt, MIN_MS, now),
      );
    }
  }

  return events;
}