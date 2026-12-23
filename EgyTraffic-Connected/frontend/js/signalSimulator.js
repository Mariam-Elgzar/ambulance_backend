// ==========================================================================
// MOCK signal simulator - stands in for the backend decision service.
//
// It is the ONLY thing (together with priorityController.js) that will be
// removed when the real backend sends live signal state. Only dataService.js
// imports this file.
//
// Each intersection has FOUR approaches, named after the side traffic comes from:
//   N = traffic coming from the north (driving south), E, S, W likewise.
//
// Normal cycle (N and S share a phase, E and W share a phase):
//   NS green -> NS yellow -> all-red -> EW green -> EW yellow -> all-red
//
// Emergency priority (requested by priorityController):
//   CLEARING     other approaches finish their green with a yellow
//   ALL_RED      every approach is red (skipped if the ambulance approach is
//                already green)
//   GREEN        ONLY the ambulance approach is green, all others red
//   EXIT_YELLOW  after the ambulance passed: ambulance approach goes yellow
//   EXIT_ALL_RED all red, then the normal cycle resumes
// ==========================================================================

import { SIGNAL_TIMING as T } from "./config.js";

export const APPROACHES = ["N", "E", "S", "W"];

const GREEN = "GREEN";
const YELLOW = "YELLOW";
const RED = "RED";

const statesOf = (n, e, s, w) => ({ N: n, E: e, S: s, W: w });

const PHASES = [
  { key: "NS_GREEN", kind: "green", label: "North-South green", states: statesOf(GREEN, RED, GREEN, RED) },
  { key: "NS_YELLOW", kind: "yellow", label: "North-South yellow", states: statesOf(YELLOW, RED, YELLOW, RED) },
  { key: "ALL_RED_1", kind: "allRed", label: "All-red clearance", states: statesOf(RED, RED, RED, RED) },
  { key: "EW_GREEN", kind: "green", label: "East-West green", states: statesOf(RED, GREEN, RED, GREEN) },
  { key: "EW_YELLOW", kind: "yellow", label: "East-West yellow", states: statesOf(RED, YELLOW, RED, YELLOW) },
  { key: "ALL_RED_2", kind: "allRed", label: "All-red clearance", states: statesOf(RED, RED, RED, RED) },
];

// After an emergency, the normal cycle resumes with the OTHER axis' green.
const RESUME_PHASE = { NS: 3, EW: 0 };
const axisOf = (approach) => (approach === "N" || approach === "S" ? "NS" : "EW");

const STAGE_LABELS = {
  CLEARING: "Emergency: clearing conflicting approaches",
  ALL_RED: "Emergency: all-red clearance",
  GREEN: "Emergency: green for the ambulance approach",
  EXIT_YELLOW: "Emergency over: yellow before normal cycle",
  EXIT_ALL_RED: "Emergency over: all-red before normal cycle",
};

const DENSITY_LEVELS = ["LOW", "MEDIUM", "HIGH"];

const randomBetween = (min, max) => min + Math.random() * (max - min);

function phaseDuration(entry, phaseIndex) {
  const { kind } = PHASES[phaseIndex];
  if (kind === "green") return entry.greenMs;
  if (kind === "yellow") return T.yellowMs;
  return T.allRedMs;
}

/** Moves density one level up or down (never stays still). */
function nextDensity(current) {
  const index = DENSITY_LEVELS.indexOf(current);
  const step = Math.random() < 0.5 ? -1 : 1;
  let target = index + step;
  if (target < 0 || target >= DENSITY_LEVELS.length) target = index - step;
  return DENSITY_LEVELS[target];
}

/** Approach states for the current emergency stage. */
function overrideStates(override) {
  const { approach, stage, startStates } = override;

  if (stage === "CLEARING") {
    const states = {};
    APPROACHES.forEach((a) => {
      if (a === approach) states[a] = startStates[a];
      else states[a] = startStates[a] === RED ? RED : YELLOW;
    });
    return states;
  }

  const states = statesOf(RED, RED, RED, RED);
  if (stage === "GREEN") states[approach] = GREEN;
  if (stage === "EXIT_YELLOW") states[approach] = YELLOW;
  return states; // ALL_RED and EXIT_ALL_RED stay all red
}

function currentStates(entry) {
  return entry.override ? overrideStates(entry.override) : { ...PHASES[entry.phaseIndex].states };
}

/**
 * The shape every consumer (map, later report/home) receives:
 * {
 *   id, city, location, lat, lng,
 *   approaches: { N, E, S, W },   // each: "RED" | "YELLOW" | "GREEN"
 *   mode,                         // "NORMAL" | "PRIORITY"
 *   phase, phaseLabel,
 *   priority,                     // null, or { approach, stage, vehicleIds }
 *   density,                      // "LOW" | "MEDIUM" | "HIGH"
 *   lastUpdate                    // ISO timestamp
 * }
 */
function toPayload(entry) {
  const { id, city, location, lat, lng } = entry.definition;
  const o = entry.override;
  const phase = PHASES[entry.phaseIndex];

  return {
    id,
    city,
    location,
    lat,
    lng,
    approaches: currentStates(entry),
    mode: o ? "PRIORITY" : "NORMAL",
    phase: o ? `PRIORITY_${o.stage}` : phase.key,
    phaseLabel: o ? STAGE_LABELS[o.stage] : phase.label,
    priority: o ? { approach: o.approach, stage: o.stage, vehicleIds: [...o.holders] } : null,
    density: entry.density,
    lastUpdate: entry.lastUpdate,
  };
}

export class SignalSimulator {
  constructor(definitions) {
    this.entries = new Map();
    this.listeners = new Set();
    this.timer = null;

    const now = Date.now();
    definitions.forEach((definition, index) => {
      const entry = {
        definition,
        greenMs: T.baseGreenMs + (index % T.greenSteps) * T.greenStepMs,
        phaseIndex: Math.floor(Math.random() * PHASES.length),
        nextPhaseAt: 0,
        density: definition.density,
        nextDensityAt: now + randomBetween(T.densityMinMs, T.densityMaxMs),
        lastUpdate: new Date(now).toISOString(),
        override: null, // emergency priority state, or null in normal operation
      };
      // Random position inside the starting phase so signals are not synchronized.
      entry.nextPhaseAt = now + Math.random() * phaseDuration(entry, entry.phaseIndex);
      this.entries.set(definition.id, entry);
    });
  }

  /** Current state of all signals. */
  snapshot() {
    return Array.from(this.entries.values(), toPayload);
  }

  /** Subscribe to changes. Returns an unsubscribe function. */
  subscribe(callback) {
    this.listeners.add(callback);
    if (!this.timer) this.timer = setInterval(() => this.tick(), T.tickMs);

    return () => {
      this.listeners.delete(callback);
      if (this.listeners.size === 0 && this.timer) {
        clearInterval(this.timer);
        this.timer = null;
      }
    };
  }

  /* ---------- Emergency priority API (used by priorityController) ---------- */

  /**
   * Asks the signal to give green to one approach for an ambulance.
   * Returns true if granted (or already granted to the same approach),
   * false if the signal is busy with another approach - the caller may retry.
   */
  requestPriority(signalId, approach, vehicleId) {
    const entry = this.entries.get(signalId);
    if (!entry || !APPROACHES.includes(approach)) return false;

    const now = Date.now();
    const existing = entry.override;

    if (existing) {
      const exiting = existing.stage === "EXIT_YELLOW" || existing.stage === "EXIT_ALL_RED";
      if (exiting || existing.approach !== approach) return false;
      existing.holders.add(vehicleId);
      existing.releaseRequested = false;
      return true;
    }

    const startStates = { ...PHASES[entry.phaseIndex].states };
    const others = APPROACHES.filter((a) => a !== approach);
    const anyGreen = others.some((a) => startStates[a] === GREEN);
    const anyYellow = others.some((a) => startStates[a] === YELLOW);

    // Time needed before the other approaches are all red.
    let clearMs = 0;
    if (anyGreen) clearMs = T.yellowMs;
    else if (anyYellow) clearMs = Math.max(0, entry.nextPhaseAt - now);

    entry.override = {
      approach,
      holders: new Set([vehicleId]),
      startStates,
      stage: "CLEARING",
      stageEndsAt: now + clearMs,
      releaseRequested: false,
    };

    this.progress(entry, now);
    this.touch(entry, now);
    return true;
  }

  /** The ambulance has passed (or was cancelled). Starts the return to normal. */
  releasePriority(signalId, vehicleId) {
    const entry = this.entries.get(signalId);
    const o = entry?.override;
    if (!o) return;

    o.holders.delete(vehicleId);
    if (o.holders.size > 0) return;

    const now = Date.now();
    if (o.stage === "GREEN") {
      this.setStage(o, "EXIT_YELLOW", now + T.yellowMs);
      this.touch(entry, now);
    } else if (o.stage === "CLEARING" || o.stage === "ALL_RED") {
      o.releaseRequested = true; // handled when the current stage ends
    }
  }

  /* ---------- Internals ---------- */

  setStage(override, stage, endsAt) {
    override.stage = stage;
    override.stageEndsAt = endsAt;
  }

  finishOverride(entry) {
    const axis = axisOf(entry.override.approach);
    entry.override = null;
    entry.phaseIndex = RESUME_PHASE[axis];
    entry.nextPhaseAt = Date.now() + entry.greenMs;
  }

  /** Moves the emergency sequence one stage forward if its time is up. */
  advanceOverride(entry, now) {
    const o = entry.override;
    if (o.stageEndsAt === null || now < o.stageEndsAt) return false;
    const endedAt = o.stageEndsAt;

    switch (o.stage) {
      case "CLEARING":
        if (o.releaseRequested) {
          this.setStage(o, "EXIT_ALL_RED", endedAt + T.allRedMs);
        } else if (o.startStates[o.approach] === GREEN) {
          this.setStage(o, "GREEN", null); // already green: no all-red needed
        } else {
          this.setStage(o, "ALL_RED", endedAt + T.allRedMs);
        }
        return true;

      case "ALL_RED":
        if (o.releaseRequested) this.finishOverride(entry);
        else this.setStage(o, "GREEN", null);
        return true;

      case "EXIT_YELLOW":
        this.setStage(o, "EXIT_ALL_RED", endedAt + T.allRedMs);
        return true;

      case "EXIT_ALL_RED":
        this.finishOverride(entry);
        return true;

      default:
        return false;
    }
  }

  progress(entry, now) {
    let changed = false;
    while (entry.override && this.advanceOverride(entry, now)) changed = true;
    return changed;
  }

  tick() {
    const now = Date.now();

    this.entries.forEach((entry) => {
      let changed = false;

      if (entry.override) {
        changed = this.progress(entry, now);
      } else {
        // "while" catches up correctly if the browser tab was throttled in the background.
        while (now >= entry.nextPhaseAt) {
          entry.phaseIndex = (entry.phaseIndex + 1) % PHASES.length;
          entry.nextPhaseAt += phaseDuration(entry, entry.phaseIndex);
          changed = true;
        }
      }

      if (now >= entry.nextDensityAt) {
        entry.density = nextDensity(entry.density);
        entry.nextDensityAt = now + randomBetween(T.densityMinMs, T.densityMaxMs);
        changed = true;
      }

      if (changed) this.touch(entry, now);
    });
  }

  touch(entry, now) {
    entry.lastUpdate = new Date(now).toISOString();
    this.emit(toPayload(entry));
  }

  emit(payload) {
    this.listeners.forEach((callback) => {
      try {
        callback(payload);
      } catch (error) {
        console.error("Signal listener failed:", error);
      }
    });
  }
}