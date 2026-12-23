// ==========================================================================
// MOCK vehicle simulator - stands in for the backend fleet/tracking service.
//
// It is the ONLY thing that will be removed when the backend sends real
// ambulance positions. Only dataService.js imports this file.
//
// Each ambulance follows this cycle on its route:
//   IDLE (at base) -> EN_ROUTE (responding) -> ON_SCENE -> RETURNING -> IDLE
//
// Routes follow real streets when road geometry is available (roadPoints),
// otherwise straight lines between the waypoints.
// ==========================================================================

import { VEHICLE_SIM as C } from "./config.js";
import { approachHeadingAt, buildPath, nearestVertexIndex, pointAtDistance } from "./geo.js";
import { randomBetween } from "./utils.js";

export const VEHICLE_STATUS = {
  IDLE: "IDLE",
  EN_ROUTE: "EN_ROUTE",
  ON_SCENE: "ON_SCENE",
  RETURNING: "RETURNING",
};

/**
 * Turns a route definition into ready-to-use paths.
 * `outStops` lists the signals on the way OUT, with the distance along the
 * route and the heading the ambulance has when it arrives at each of them.
 */
function resolveRoute(route, signalsById, denseOverride) {
  const waypointPoints = [];
  const signalIds = [];

  route.waypoints.forEach((waypoint) => {
    if (typeof waypoint === "string") {
      const signal = signalsById.get(waypoint);
      if (!signal) throw new Error(`Route ${route.id} uses unknown signal ${waypoint}`);
      waypointPoints.push([signal.lat, signal.lng]);
      signalIds.push(waypoint);
    } else {
      waypointPoints.push(waypoint);
    }
  });

  const points = denseOverride && denseOverride.length >= 2 ? denseOverride : waypointPoints;
  const outPath = buildPath(points);

  let searchFrom = 0;
  const outStops = signalIds.map((signalId) => {
    const signal = signalsById.get(signalId);
    const index = nearestVertexIndex(points, [signal.lat, signal.lng], searchFrom);
    searchFrom = index;
    return {
      signalId,
      distance: outPath.cumulative[index],
      approachHeading: approachHeadingAt(outPath, index),
    };
  });

  return {
    ...route,
    outPath,
    backPath: buildPath([...points].reverse()),
    outStops,
  };
}

export class VehicleSimulator {
  constructor(vehicleDefinitions, routeDefinitions, signalDefinitions, roadPoints = new Map()) {
    this.entries = new Map();
    this.listeners = new Set();
    this.timer = null;
    this.lastTick = Date.now();

    const signalsById = new Map(signalDefinitions.map((signal) => [signal.id, signal]));
    const routes = new Map();
    routeDefinitions.forEach((route) => {
      try {
        routes.set(route.id, resolveRoute(route, signalsById, roadPoints.get(route.id)));
      } catch (error) {
        console.error(error.message);
      }
    });

    const now = Date.now();
    vehicleDefinitions.forEach((definition) => {
      const route = routes.get(definition.routeId);
      if (!route) {
        console.error(`Vehicle ${definition.id} skipped: route ${definition.routeId} not found`);
        return;
      }
      this.entries.set(definition.id, {
        definition,
        route,
        status: VEHICLE_STATUS.IDLE,
        distance: 0, // meters travelled on the current leg
        startAt: now + (definition.startDelayMs ?? 0),
        sceneUntil: 0,
      });
    });
  }

  /** Current state of all vehicles. */
  snapshot() {
    const now = Date.now();
    return Array.from(this.entries.values(), (entry) => this.toPayload(entry, now));
  }

  /** Subscribe to vehicle updates. Returns an unsubscribe function. */
  subscribe(callback) {
    this.listeners.add(callback);
    if (!this.timer) {
      this.lastTick = Date.now();
      this.timer = setInterval(() => this.tick(), C.tickMs);
    }

    return () => {
      this.listeners.delete(callback);
      if (this.listeners.size === 0 && this.timer) {
        clearInterval(this.timer);
        this.timer = null;
      }
    };
  }

  /** Sends an idle ambulance on its mission right now. Returns the vehicle or null. */
  dispatch(id) {
    const entry = this.entries.get(id);
    if (!entry || entry.status !== VEHICLE_STATUS.IDLE) return null;

    entry.status = VEHICLE_STATUS.EN_ROUTE;
    entry.distance = 0;
    const payload = this.toPayload(entry, Date.now());
    this.emit(payload);
    return payload;
  }

  tick() {
    const now = Date.now();
    // Cap dt so a throttled background tab does not teleport vehicles.
    const dt = Math.min((now - this.lastTick) / 1000, 2);
    this.lastTick = now;

    this.entries.forEach((entry) => {
      const previousStatus = entry.status;
      let moving = false;

      switch (entry.status) {
        case VEHICLE_STATUS.IDLE:
          if (now >= entry.startAt) {
            entry.status = VEHICLE_STATUS.EN_ROUTE;
            entry.distance = 0;
          }
          break;

        case VEHICLE_STATUS.EN_ROUTE:
          moving = true;
          this.advance(entry, dt, entry.route.outPath);
          if (entry.distance >= entry.route.outPath.total) {
            entry.distance = entry.route.outPath.total;
            entry.status = VEHICLE_STATUS.ON_SCENE;
            entry.sceneUntil = now + randomBetween(C.sceneMinMs, C.sceneMaxMs);
          }
          break;

        case VEHICLE_STATUS.ON_SCENE:
          if (now >= entry.sceneUntil) {
            entry.status = VEHICLE_STATUS.RETURNING;
            entry.distance = 0;
          }
          break;

        case VEHICLE_STATUS.RETURNING:
          moving = true;
          this.advance(entry, dt, entry.route.backPath);
          if (entry.distance >= entry.route.backPath.total) {
            entry.distance = 0;
            entry.status = VEHICLE_STATUS.IDLE;
            entry.startAt = now + randomBetween(C.idleMinMs, C.idleMaxMs);
          }
          break;

        default:
          break;
      }

      if (moving || entry.status !== previousStatus) {
        this.emit(this.toPayload(entry, now));
      }
    });
  }

  advance(entry, dt, path) {
    const speedMps = (entry.definition.speedKmh * 1000) / 3600;
    entry.distance = Math.min(entry.distance + speedMps * C.timeScale * dt, path.total);
  }

  /**
   * The shape every consumer (map, later report/home) receives:
   * {
   *   id, type, callSign, city,
   *   status,                 // "IDLE" | "EN_ROUTE" | "ON_SCENE" | "RETURNING"
   *   lat, lng, heading,      // heading in degrees (0 = north)
   *   speedKmh,               // 0 when not moving
   *   base, destination, routeName,
   *   etaSeconds,             // seconds until arrival (as seen in the demo), or null
   *   upcomingSignals,        // while EN_ROUTE: [{ signalId, distanceM, approachHeading }] (nearest 3)
   *   lastUpdate              // ISO timestamp
   * }
   */
  toPayload(entry, now) {
    const { definition, route } = entry;
    const status = entry.status;
    const responding = status === VEHICLE_STATUS.EN_ROUTE;
    const returning = status === VEHICLE_STATUS.RETURNING;
    const moving = responding || returning;

    const path = returning ? route.backPath : route.outPath;
    const position = pointAtDistance(path, entry.distance);

    const speedMps = (definition.speedKmh * 1000) / 3600;
    const remaining = path.total - entry.distance;

    let destination = "None assigned";
    if (responding || status === VEHICLE_STATUS.ON_SCENE) destination = route.to;
    else if (returning) destination = route.from;

    const upcomingSignals = responding
      ? route.outStops
          .filter((stop) => stop.distance > entry.distance)
          .slice(0, 3)
          .map((stop) => ({
            signalId: stop.signalId,
            distanceM: stop.distance - entry.distance,
            approachHeading: stop.approachHeading,
          }))
      : [];

    return {
      id: definition.id,
      type: definition.type,
      callSign: definition.callSign,
      city: route.city,
      routeId: route.id,
      status,
      lat: position.lat,
      lng: position.lng,
      heading: position.heading,
      speedKmh: moving ? definition.speedKmh : 0,
      base: route.from,
      destination,
      routeName: route.name,
      etaSeconds: moving ? Math.ceil(remaining / (speedMps * C.timeScale)) : null,
      upcomingSignals,
      lastUpdate: new Date(now).toISOString(),
    };
  }

  emit(payload) {
    this.listeners.forEach((callback) => {
      try {
        callback(payload);
      } catch (error) {
        console.error("Vehicle listener failed:", error);
      }
    });
  }
}