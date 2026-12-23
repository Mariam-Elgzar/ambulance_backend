// ==========================================================================
// Shared event store - single source of truth for recorded events.
//
// - Persists to localStorage so Map, Report and Home all see the same events.
// - Notifies subscribers in this tab, and in other open tabs.
//
// Right now only the emergency-priority scenario writes events:
//   AMBULANCE_DETECTED, SIGNAL_CHANGED, EMERGENCY_VEHICLE_PASSED.
//
// Event shape:
// {
//   id,           // "EVT-00001"
//   type,         // one of EVENT_TYPES
//   location,     // human-readable place
//   city,         // city id (see CITIES in config.js) or null
//   lat, lng,     // geographic position, or null
//   signalId,     // related signal id or null
//   vehicleId,    // related vehicle id or null
//   timestamp,    // ISO string - when it happened
//   severity,     // "LOW" | "MEDIUM" | "HIGH" | "CRITICAL"
//   status,       // "ACTIVE" | "RESOLVED"
//   description,
//   source,       // "SIMULATION" (later: "BACKEND")
//   expiresAt,    // ISO string or null
//   resolvedAt,   // ISO string or null
//   resolvedBy    // "OPERATOR" | "SYSTEM" | null
// }
//
// In the backend stage this store is replaced by REST + Socket.IO calls inside
// dataService.js; the event shape above stays the same.
// ==========================================================================

import { storageGet, storageSet, storageRemove } from "./utils.js";

const STORAGE_KEY = "egytraffic.events.v2";
const COUNTER_KEY = "egytraffic.events.counter.v2";
const MAX_EVENTS = 1000;

// Older stages stored other (random) events under these keys. Remove them once.
["egytraffic.events.v1", "egytraffic.events.counter.v1", "egytraffic.events.seeded.v1"].forEach(
  (key) => storageRemove(key),
);

export const EVENT_TYPES = {
  AMBULANCE_DETECTED: "AMBULANCE_DETECTED",
  SIGNAL_CHANGED: "SIGNAL_CHANGED",
  EMERGENCY_VEHICLE_PASSED: "EMERGENCY_VEHICLE_PASSED",
};

export const EVENT_TYPE_META = {
  AMBULANCE_DETECTED: { label: "Ambulance detected", icon: "fa-truck-medical", color: "#ef4444" },
  SIGNAL_CHANGED: { label: "Signal changed", icon: "fa-traffic-light", color: "#3b82f6" },
  EMERGENCY_VEHICLE_PASSED: {
    label: "Emergency vehicle passed",
    icon: "fa-circle-check",
    color: "#22c55e",
  },
};

const FALLBACK_TYPE_META = { label: "Event", icon: "fa-circle-question", color: "#64748b" };

export const SEVERITY_META = {
  LOW: { label: "Low", tone: "blue" },
  MEDIUM: { label: "Medium", tone: "yellow" },
  HIGH: { label: "High", tone: "orange" },
  CRITICAL: { label: "Critical", tone: "red" },
};

export const STATUS_META = {
  ACTIVE: { label: "Active", tone: "blue" },
  RESOLVED: { label: "Resolved", tone: "muted" },
};

/** Safe lookup: never returns undefined, even for unknown types from an API. */
export function getTypeMeta(type) {
  return EVENT_TYPE_META[type] ?? FALLBACK_TYPE_META;
}

/* ---------- Storage + cache ---------- */

let cache = null; // events in insertion order (oldest first)
let memoryCounter = 0; // fallback when localStorage is unavailable
const listeners = new Set();

function readEvents() {
  if (cache) return cache;
  try {
    const raw = storageGet(STORAGE_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    cache = Array.isArray(parsed) ? parsed : [];
  } catch (error) {
    console.warn("Stored events are corrupted, starting empty:", error);
    cache = [];
  }
  return cache;
}

function writeEvents() {
  storageSet(STORAGE_KEY, JSON.stringify(cache ?? []));
}

function nextId() {
  const stored = Number.parseInt(storageGet(COUNTER_KEY) ?? "", 10);
  const base = Number.isFinite(stored) ? Math.max(stored, memoryCounter) : memoryCounter;
  memoryCounter = base + 1;
  storageSet(COUNTER_KEY, String(memoryCounter));
  return `EVT-${String(memoryCounter).padStart(5, "0")}`;
}

function buildEvent(input) {
  return {
    id: nextId(),
    type: input.type,
    location: input.location ?? "Unknown location",
    city: input.city ?? null,
    lat: input.lat ?? null,
    lng: input.lng ?? null,
    signalId: input.signalId ?? null,
    vehicleId: input.vehicleId ?? null,
    timestamp: input.timestamp ?? new Date().toISOString(),
    severity: input.severity ?? "LOW",
    status: input.status ?? "ACTIVE",
    description: input.description ?? getTypeMeta(input.type).label,
    source: input.source ?? "SIMULATION",
    expiresAt: input.expiresAt ?? null,
    resolvedAt: input.resolvedAt ?? null,
    resolvedBy: input.resolvedBy ?? null,
  };
}

/* ---------- Subscriptions ---------- */

function notify(type, event = null) {
  const change = { type, event, events: loadEvents() };
  listeners.forEach((callback) => {
    try {
      callback(change);
    } catch (error) {
      console.error("Event listener failed:", error);
    }
  });
}

/**
 * callback receives: { type: "added" | "updated" | "reset" | "external",
 *                      event, events }   (events = full list, newest first)
 * Returns an unsubscribe function.
 */
export function subscribeToEvents(callback) {
  listeners.add(callback);
  return () => listeners.delete(callback);
}

// Another tab changed the stored events -> reload from storage and notify.
if (typeof window !== "undefined") {
  window.addEventListener("storage", (event) => {
    if (event.key === STORAGE_KEY || event.key === null) {
      cache = null;
      notify("external");
    }
  });
}

/* ---------- Public API ---------- */

/** All events, newest first. */
export function loadEvents() {
  return [...readEvents()].sort((a, b) => {
    const diff = Date.parse(b.timestamp) - Date.parse(a.timestamp);
    return diff !== 0 ? diff : b.id.localeCompare(a.id);
  });
}

export function getEventById(id) {
  return readEvents().find((event) => event.id === id) ?? null;
}

/** Adds one event and notifies subscribers. */
export function addEvent(input) {
  const event = buildEvent(input);
  const events = readEvents();
  events.push(event);
  if (events.length > MAX_EVENTS) events.splice(0, events.length - MAX_EVENTS);
  writeEvents();
  notify("added", event);
  return event;
}

/** Applies a partial update to an event. Returns the updated event or null. */
export function updateEvent(id, patch) {
  const event = readEvents().find((item) => item.id === id);
  if (!event) return null;
  Object.assign(event, patch);
  writeEvents();
  notify("updated", event);
  return event;
}

/** Marks an ACTIVE event as resolved. Returns the event, or null if not active. */
export function resolveEvent(id, resolvedBy = "OPERATOR") {
  const event = getEventById(id);
  if (!event || event.status !== "ACTIVE") return null;
  return updateEvent(id, {
    status: "RESOLVED",
    resolvedAt: new Date().toISOString(),
    resolvedBy,
  });
}

/** Removes every stored event and resets the ID counter. */
export function clearEvents() {
  cache = [];
  memoryCounter = 0;
  storageRemove(STORAGE_KEY);
  storageRemove(COUNTER_KEY);
  notify("reset");
}