// ==========================================================================
// Traffic model (no map code): turns road geometry + signal density into
// "levels" along a road. Level 0 = free, 1 = moderate, 2 = congested.
//
// Congestion is strongest right at a busy intersection and fades with
// distance (TRAFFIC.queueM), like a queue building up before a signal.
// In the backend stage these levels can come from real detections.
// ==========================================================================

import { TRAFFIC as T } from "./config.js";
import { buildPath, nearestVertexIndex } from "./geo.js";

export const DENSITY_LEVEL = { LOW: 0, MEDIUM: 1, HIGH: 2 };

/**
 * Builds a corridor: the dense path, the signals along it (with their
 * distance from the start), and room for the computed levels.
 */
export function buildCorridor(definition, points, signalsById) {
  const path = buildPath(points);
  const stops = [];

  let from = 0;
  definition.waypoints.forEach((waypoint) => {
    if (typeof waypoint !== "string") return;
    const signal = signalsById.get(waypoint);
    if (!signal) return;

    const index = nearestVertexIndex(points, [signal.lat, signal.lng], from);
    from = index;
    stops.push({ signalId: waypoint, distance: path.cumulative[index] });
  });

  const chunkCount = Math.max(1, Math.ceil(path.total / T.chunkM));

  return {
    id: definition.id,
    name: definition.name,
    city: definition.city,
    path,
    stops,
    chunkCount,
    levels: new Array(chunkCount).fill(0),
    levelsByDir: { 1: new Array(chunkCount).fill(0), "-1": new Array(chunkCount).fill(0) },
  };
}

/**
 * One level (0, 1 or 2) per chunk, for ONE direction of travel (dir = 1 or -1).
 * A queue builds up BEFORE a signal (in the direction of travel) and clears
 * quickly after it, so the two carriageways of a road can show different colors.
 */
export function computeLevels(corridor, levelOfSignal, dir = 1) {
  const { stops, chunkCount, path } = corridor;
  const levels = new Array(chunkCount);

  for (let i = 0; i < chunkCount; i += 1) {
    const middle = Math.min(path.total, (i + 0.5) * T.chunkM);

    let score = 0;
    stops.forEach((stop) => {
      const along = (middle - stop.distance) * dir; // < 0 = still approaching the signal
      const away = along <= 0 ? -along : along * 2.5;
      const value = levelOfSignal(stop.signalId) - away / T.queueM;
      if (value > score) score = value;
    });

    levels[i] = score >= 1.5 ? 2 : score >= 0.5 ? 1 : 0;
  }

  return levels;
}

/** Merges neighbouring chunks with the same level into runs: [{ level, from, to }]. */
export function levelRuns(corridor, levels) {
  const runs = [];
  const total = corridor.path.total;

  let start = 0;
  for (let i = 1; i <= levels.length; i += 1) {
    if (i === levels.length || levels[i] !== levels[start]) {
      runs.push({
        level: levels[start],
        from: start * T.chunkM,
        to: Math.min(i * T.chunkM, total),
      });
      start = i;
    }
  }
  return runs;
}

export function sameLevels(a, b) {
  if (!a || !b || a.length !== b.length) return false;
  return a.every((value, index) => value === b[index]);
}