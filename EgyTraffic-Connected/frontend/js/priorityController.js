// ==========================================================================
// MOCK emergency-priority controller - stands in for the backend decision
// service (and for the AI detection that feeds it).
//
// In the real system the vision service detects an ambulance at an
// intersection and tells the decision service WHICH signal and WHICH approach.
// Here that "detection" is simulated from the ambulance position:
//   1. The ambulance gets within detectionRadiusM of a signal on its route.
//   2. The approach it arrives from is derived from its heading.
//   3. The signal runs yellow -> all-red -> green for that approach only.
//   4. After the ambulance passes, the signal returns to its normal cycle.
//
// When the backend is ready this file is removed: the backend sends the same
// information (signal id + approach) and dataService.js forwards it.
// Only dataService.js imports this file.
// ==========================================================================

import { PRIORITY } from "./config.js";
import { EVENT_TYPES, addEvent, resolveEvent } from "./events.js";

const SIDE_NAMES = { N: "north", E: "east", S: "south", W: "west" };

/** Travelling north means arriving from the south, and so on. */
export function approachFromHeading(heading) {
  const h = ((heading % 360) + 360) % 360;
  if (h >= 315 || h < 45) return "S";
  if (h < 135) return "W";
  if (h < 225) return "N";
  return "E";
}

export class PriorityController {
  /** Both sources must provide snapshot() and subscribe(callback). */
  constructor(signalSource, vehicleSource) {
    this.signals = signalSource;
    this.vehicles = vehicleSource;
    this.signalMeta = new Map(); // signal id -> definition (location, city, lat, lng)
    this.grants = new Map(); // vehicle id -> Map(signal id -> { approach, eventId, releaseScheduled })
    this.lastStage = new Map(); // signal id -> last emergency stage (for logging)
    this.timers = new Set();
    this.unsubVehicles = null;
    this.unsubSignals = null;
  }

  start() {
    if (this.unsubVehicles) return;
    this.signals.snapshot().forEach((signal) => this.signalMeta.set(signal.id, signal));
    this.unsubSignals = this.signals.subscribe((signal) => this.onSignal(signal));
    this.unsubVehicles = this.vehicles.subscribe((vehicle) => this.onVehicle(vehicle));
  }

  stop() {
    if (this.unsubVehicles) this.unsubVehicles();
    if (this.unsubSignals) this.unsubSignals();
    this.unsubVehicles = null;
    this.unsubSignals = null;
    this.timers.forEach((id) => clearTimeout(id));
    this.timers.clear();
  }

  /* ---------- Vehicles drive the decisions ---------- */

  onVehicle(vehicle) {
    if (vehicle.status !== "EN_ROUTE") {
      this.releaseAll(vehicle.id);
      return;
    }

    const granted = this.grants.get(vehicle.id) ?? new Map();
    this.grants.set(vehicle.id, granted);

    // 1) Newly approached signals -> request priority (retried until granted).
    vehicle.upcomingSignals
      .filter((stop) => stop.distanceM <= PRIORITY.detectionRadiusM)
      .forEach((stop) => {
        if (granted.has(stop.signalId)) return;

        const approach = approachFromHeading(stop.approachHeading);
        if (!this.signals.requestPriority(stop.signalId, approach, vehicle.id)) return;

        const detected = this.log(stop.signalId, {
          type: EVENT_TYPES.AMBULANCE_DETECTED,
          severity: "CRITICAL",
          vehicleId: vehicle.id,
          description: `${vehicle.callSign} detected approaching from the ${SIDE_NAMES[approach]}. Priority requested.`,
        });
        granted.set(stop.signalId, { approach, eventId: detected?.id ?? null, releaseScheduled: false });
      });

    // 2) Signals that are no longer ahead -> the ambulance has passed them.
    const stillAhead = new Set(vehicle.upcomingSignals.map((stop) => stop.signalId));
    granted.forEach((info, signalId) => {
      if (info.releaseScheduled || stillAhead.has(signalId)) return;
      info.releaseScheduled = true;

      if (info.eventId) resolveEvent(info.eventId, "SYSTEM");
      this.log(signalId, {
        type: EVENT_TYPES.EMERGENCY_VEHICLE_PASSED,
        severity: "LOW",
        vehicleId: vehicle.id,
        resolved: true,
        description: `${vehicle.callSign} passed through the intersection.`,
      });

      const timer = setTimeout(() => {
        this.timers.delete(timer);
        this.signals.releasePriority(signalId, vehicle.id);
        granted.delete(signalId);
      }, PRIORITY.passClearMs);
      this.timers.add(timer);
    });
  }

  releaseAll(vehicleId) {
    const granted = this.grants.get(vehicleId);
    if (!granted) return;
    granted.forEach((info, signalId) => {
      if (!info.releaseScheduled) this.signals.releasePriority(signalId, vehicleId);
    });
    this.grants.delete(vehicleId);
  }

  /* ---------- Signals: log the important transitions ---------- */

  onSignal(signal) {
    const stage = signal.priority?.stage ?? null;
    const previous = this.lastStage.get(signal.id) ?? null;
    if (stage === previous) return; // density changes etc. are not logged
    this.lastStage.set(signal.id, stage);

    if (stage === "GREEN") {
      const side = SIDE_NAMES[signal.priority.approach];
      this.log(signal.id, {
        type: EVENT_TYPES.SIGNAL_CHANGED,
        severity: "MEDIUM",
        vehicleId: signal.priority.vehicleIds[0] ?? null,
        resolved: true,
        description: `Green given to the ${side} approach after yellow and all-red clearance. Other approaches are red.`,
      });
    } else if (previous && !stage) {
      this.log(signal.id, {
        type: EVENT_TYPES.SIGNAL_CHANGED,
        severity: "LOW",
        resolved: true,
        description: "Signal returned to its normal cycle.",
      });
    }
  }

  /* ---------- Event logging ---------- */

  log(signalId, { type, severity, description, vehicleId = null, resolved = false }) {
    const signal = this.signalMeta.get(signalId);
    if (!signal) return null;

    const now = new Date().toISOString();
    return addEvent({
      type,
      severity,
      description,
      vehicleId,
      location: signal.location,
      city: signal.city,
      lat: signal.lat,
      lng: signal.lng,
      signalId,
      status: resolved ? "RESOLVED" : "ACTIVE",
      resolvedAt: resolved ? now : null,
      resolvedBy: resolved ? "SYSTEM" : null,
      source: "SIMULATION",
    });
  }
}