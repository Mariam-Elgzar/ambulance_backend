// ==========================================================================
// MOCK event simulator - stands in for the backend decision/vision services.
//
// It watches the (simulated) signals and writes events into the shared store.
// It is the ONLY thing that will be removed when the backend sends real events.
// Only dataService.js imports this file.
//
// Rules (aligned with the project documentation):
//  - Congestion follows traffic density: HIGH -> event, lower -> resolved.
//  - Pedestrian events only happen at signals with LOW/MEDIUM density
//    (no pedestrian phase on congested roads).
//  - At most one ACTIVE event per signal, so map markers never stack.
// ==========================================================================

import { EVENT_SIM as C } from "./config.js";
import {
  EVENT_TYPES,
  addEvent,
  getActiveEvents,
  loadEvents,
  resolveEvent,
} from "./events.js";
import { pickWeighted, randomBetween } from "./utils.js";

export class EventSimulator {
  /** signalSource must provide snapshot() and subscribe(callback). */
  constructor(signalSource) {
    this.source = signalSource;
    this.signals = new Map();
    this.timer = null;
    this.unsubscribe = null;
    this.nextAccidentAt = 0;
    this.nextPedestrianAt = 0;
  }

  start() {
    if (this.timer) return;

    this.signals = new Map(this.source.snapshot().map((signal) => [signal.id, signal]));
    this.reconcile();
    this.unsubscribe = this.source.subscribe((signal) => this.onSignalUpdate(signal));

    const now = Date.now();
    this.nextAccidentAt = now + C.firstAccidentMs;
    this.nextPedestrianAt = now + randomBetween(C.pedestrianMinMs, C.pedestrianMaxMs);
    this.timer = setInterval(() => this.tick(), C.tickMs);
  }

  stop() {
    if (this.timer) clearInterval(this.timer);
    if (this.unsubscribe) this.unsubscribe();
    this.timer = null;
    this.unsubscribe = null;
  }

  /** Aligns stored events with the signals' current state after a page load. */
  reconcile() {
    const now = Date.now();

    getActiveEvents().forEach((event) => {
      if (event.type === EVENT_TYPES.CONGESTION_DETECTED) {
        const signal = this.signals.get(event.signalId);
        if (!signal || signal.density !== "HIGH") resolveEvent(event.id, "SYSTEM");
      } else if (event.expiresAt && Date.parse(event.expiresAt) <= now) {
        resolveEvent(event.id, "SYSTEM");
      }
    });

    this.signals.forEach((signal) => {
      if (signal.density !== "HIGH" || this.activeEventFor(signal.id)) return;

      const hasRecent = loadEvents().some(
        (event) =>
          event.type === EVENT_TYPES.CONGESTION_DETECTED &&
          event.signalId === signal.id &&
          now - Date.parse(event.timestamp) < C.congestionReuseWindowMs,
      );
      if (!hasRecent) this.createFor(EVENT_TYPES.CONGESTION_DETECTED, signal);
    });
  }

  onSignalUpdate(signal) {
    const previous = this.signals.get(signal.id);
    this.signals.set(signal.id, signal);

    // React only to density changes (signal phase changes happen every few seconds).
    if (previous && previous.density === signal.density) return;

    const active = this.activeEventFor(signal.id);
    if (signal.density === "HIGH") {
      if (!active) this.createFor(EVENT_TYPES.CONGESTION_DETECTED, signal);
    } else if (active?.type === EVENT_TYPES.CONGESTION_DETECTED) {
      resolveEvent(active.id, "SYSTEM");
    }
  }

  tick() {
    const now = Date.now();

    // Auto-resolve events whose time is up.
    getActiveEvents().forEach((event) => {
      if (event.expiresAt && Date.parse(event.expiresAt) <= now) {
        resolveEvent(event.id, "SYSTEM");
      }
    });

    if (now >= this.nextAccidentAt) {
      this.nextAccidentAt = now + randomBetween(C.accidentMinMs, C.accidentMaxMs);
      this.spawnAccident();
    }

    if (now >= this.nextPedestrianAt) {
      this.nextPedestrianAt = now + randomBetween(C.pedestrianMinMs, C.pedestrianMaxMs);
      this.spawnPedestrian();
    }
  }

  spawnAccident() {
    const activeAccidents = getActiveEvents().filter(
      (event) => event.type === EVENT_TYPES.ACCIDENT_DETECTED,
    ).length;
    if (activeAccidents >= C.maxActiveAccidents) return;

    const signal = this.pickSignal();
    if (!signal) return;
    this.createFor(
      EVENT_TYPES.ACCIDENT_DETECTED,
      signal,
      randomBetween(C.accidentLifeMinMs, C.accidentLifeMaxMs),
    );
  }

  spawnPedestrian() {
    const signal = this.pickSignal((item) => item.density !== "HIGH");
    if (!signal) return;
    this.createFor(
      EVENT_TYPES.PEDESTRIAN_DETECTED,
      signal,
      randomBetween(C.pedestrianLifeMinMs, C.pedestrianLifeMaxMs),
    );
  }

  /** Random signal without an active event; focus cities are more likely. */
  pickSignal(filter = () => true) {
    const candidates = [...this.signals.values()].filter(
      (signal) => !this.activeEventFor(signal.id) && filter(signal),
    );
    if (candidates.length === 0) return null;

    const weights = candidates.map((signal) =>
      C.focusCities.includes(signal.city) ? C.focusWeight : 1,
    );
    return pickWeighted(candidates, weights);
  }

  activeEventFor(signalId) {
    return getActiveEvents().find((event) => event.signalId === signalId) ?? null;
  }

  createFor(type, signal, lifeMs = null) {
    return addEvent({
      type,
      location: signal.location,
      city: signal.city,
      lat: signal.lat,
      lng: signal.lng,
      signalId: signal.id,
      expiresAt: lifeMs ? new Date(Date.now() + lifeMs).toISOString() : null,
      source: "SIMULATION",
    });
  }
}