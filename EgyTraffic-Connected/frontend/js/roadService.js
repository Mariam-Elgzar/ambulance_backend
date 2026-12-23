// ==========================================================================
// Road service - real street geometry between waypoints.
//
// Today: OSRM public demo server (OpenStreetMap data), cached in localStorage.
// Later: the backend provides road geometry; only this file changes.
//
// If the service is unreachable the app keeps working: it falls back to
// straight lines between the waypoints (marked source = "fallback").
// ==========================================================================

import { ROAD_CONFIG as C } from "./config.js";
import { thinPoints } from "./geo.js";
import { storageGet, storageSet } from "./utils.js";

const memory = new Map(); // corridor id -> { sig, points }
let nextSlotAt = 0;
let consecutiveFailures = 0;

/** Call before a fresh load so a past outage does not block new attempts. */
export function resetRoadService() {
  consecutiveFailures = 0;
}

function signature(coords) {
  return coords.map((c) => `${c[0].toFixed(4)},${c[1].toFixed(4)}`).join("|");
}

function readCache(id, sig) {
  try {
    const raw = storageGet(`${C.cachePrefix}${id}`);
    const data = raw ? JSON.parse(raw) : null;
    if (data?.sig === sig && Array.isArray(data.points) && data.points.length >= 2) {
      return data.points;
    }
  } catch {
    /* corrupted cache entry - ignore and fetch again */
  }
  return null;
}

function writeCache(id, sig, points) {
  storageSet(`${C.cachePrefix}${id}`, JSON.stringify({ sig, points }));
}

/** Keeps requests at least minGapMs apart. */
async function waitForSlot() {
  const now = Date.now();
  const wait = Math.max(0, nextSlotAt - now);
  nextSlotAt = Math.max(now, nextSlotAt) + C.minGapMs;
  if (wait > 0) await new Promise((resolve) => setTimeout(resolve, wait));
}

async function requestOsrm(coords) {
  const path = coords.map(([lat, lng]) => `${lng.toFixed(5)},${lat.toFixed(5)}`).join(";");
  let lastError = new Error("No routing server");

  // Try each routing server in turn.
  for (const baseUrl of C.osrmUrls) {
    const url = `${baseUrl}/route/v1/driving/${path}?overview=full&geometries=geojson&continue_straight=true`;

    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), C.timeoutMs);

    try {
      const response = await fetch(url, { signal: controller.signal });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);

      const data = await response.json();
      if (data.code !== "Ok" || !data.routes?.[0]) throw new Error(data.code ?? "No route");

      return data.routes[0].geometry.coordinates.map(([lng, lat]) => [
        Number(lat.toFixed(5)),
        Number(lng.toFixed(5)),
      ]);
    } catch (error) {
      lastError = error;
    } finally {
      clearTimeout(timer);
    }
  }

  throw lastError;
}

/**
 * Returns { points, source } where points is a list of [lat, lng] following the
 * real streets, and source is "cache", "osrm" or "fallback".
 */
export async function getRoadGeometry(id, coords) {
  const sig = signature(coords);

  const inMemory = memory.get(id);
  if (inMemory?.sig === sig) return { points: inMemory.points, source: "cache" };

  const stored = readCache(id, sig);
  if (stored) {
    memory.set(id, { sig, points: stored });
    return { points: stored, source: "cache" };
  }

  if (consecutiveFailures >= C.maxFailures) return { points: coords, source: "fallback" };

  try {
    await waitForSlot();
    const raw = await requestOsrm(coords);
    const points = thinPoints(raw, C.thinningM);
    memory.set(id, { sig, points });
    writeCache(id, sig, points);
    consecutiveFailures = 0;
    return { points, source: "osrm" };
  } catch (error) {
    consecutiveFailures += 1;
    console.warn(`Road geometry for ${id} failed (${error.message}). Using straight lines.`);
    return { points: coords, source: "fallback" };
  }
}