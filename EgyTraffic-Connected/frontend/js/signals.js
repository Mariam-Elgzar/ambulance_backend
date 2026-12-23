// Signal presentation helpers: displays backend state, live countdown,
// control mode (normal / pedestrian / emergency), intersection, and passage count.

import { escapeHtml, formatTime } from "./utils.js";
import { getServerNowMs } from "./dataService.js?v=20261217";

export const SIGNAL_STATE_META = {
  RED: { label: "RED - Stop", tone: "red" },
  YELLOW: { label: "YELLOW - Clearance", tone: "yellow" },
  GREEN: { label: "GREEN - Go", tone: "green" },
};

export const DENSITY_META = {
  low: { label: "Low", tone: "green" },
  medium: { label: "Moderate", tone: "yellow" },
  high: { label: "Heavy", tone: "orange" },
  standstill: { label: "Standstill", tone: "red" },
  unknown: { label: "Unknown", tone: "muted" },
};

export function normalizeState(raw) {
  return String(raw || "red").toUpperCase();
}

export function computeRemainingSeconds(signal) {
  if (signal.phase_ends_at) {
    const iso = signal.phase_ends_at.endsWith("Z")
      ? signal.phase_ends_at
      : `${signal.phase_ends_at}Z`;
    const endMs = Date.parse(iso);
    if (Number.isFinite(endMs)) {
      return Math.max(0, Math.ceil((endMs - getServerNowMs()) / 1000));
    }
  }
  return typeof signal.remaining_seconds === "number" ? signal.remaining_seconds : null;
}

export function signalVisualMode(signal) {
  if (signal.is_emergency || signal.control_mode === "emergency") return "PRIORITY";
  if (signal.is_pedestrian_priority || signal.control_mode === "pedestrian") return "PEDESTRIAN";
  return "NORMAL";
}

export function createSignalIcon(signal) {
  const state = normalizeState(signal.state);
  const mode = signalVisualMode(signal);
  const rem = computeRemainingSeconds(signal);
  const countdownText = rem !== null ? `${rem}s` : "--";
  const passed = Number(signal.passage_count ?? 0);

  return L.divIcon({
    className: "sig-icon",
    html: `
      <div class="sig-wrap" data-mode="${escapeHtml(mode)}">
        <div class="sig" data-state="${escapeHtml(state)}">
          <span class="sig__lamp sig__lamp--r"></span>
          <span class="sig__lamp sig__lamp--y"></span>
          <span class="sig__lamp sig__lamp--g"></span>
        </div>
        <span class="sig__countdown" data-state="${escapeHtml(state)}">${escapeHtml(countdownText)}</span>
        <span class="sig__passages"${passed > 0 ? "" : " hidden"} title="Ambulances passed">${escapeHtml(passed)} passed</span>
        <div class="sig__density" data-density="${escapeHtml(signal.congestion || "low")}"></div>
      </div>`,
    iconSize: [44, 78],
    iconAnchor: [22, 28],
    popupAnchor: [0, -28],
  });
}

export function updateSignalMarker(marker, signal) {
  const el = marker.getElement();
  const wrap = el?.querySelector(".sig-wrap");
  if (!wrap) {
    marker.setIcon(createSignalIcon(signal));
    return;
  }

  const state = normalizeState(signal.state);
  const mode = signalVisualMode(signal);
  const rem = computeRemainingSeconds(signal);

  wrap.dataset.mode = mode;
  const sigEl = wrap.querySelector(".sig");
  if (sigEl) sigEl.dataset.state = state;

  const cdEl = wrap.querySelector(".sig__countdown");
  if (cdEl) {
    cdEl.dataset.state = state;
    cdEl.textContent = rem !== null ? `${rem}s` : "--";
  }

  const passEl = wrap.querySelector(".sig__passages");
  if (passEl) {
    const passed = Number(signal.passage_count ?? 0);
    passEl.hidden = passed <= 0;
    passEl.textContent = `${passed} passed`;
  }

  const densEl = wrap.querySelector(".sig__density");
  if (densEl) densEl.dataset.density = signal.congestion || "low";
}

function statePill(state) {
  const key = normalizeState(state);
  const meta = SIGNAL_STATE_META[key] ?? { label: key, tone: "yellow" };
  return `<span class="pill pill--${meta.tone}">${escapeHtml(meta.label)}</span>`;
}

export function buildSignalPopup(signal, intersection = null, crossing = null) {
  const state = normalizeState(signal.state);
  const rem = computeRemainingSeconds(signal);
  const densityKey = String(signal.congestion || "unknown").toLowerCase();
  const density = DENSITY_META[densityKey] ?? DENSITY_META.unknown;

  const modeLabel =
    signal.control_mode === "emergency" || signal.is_emergency
      ? "Emergency override"
      : signal.control_mode === "pedestrian" || signal.is_pedestrian_priority
      ? "Pedestrian priority"
      : "Normal cycle";

  const nextInfo = signal.next_state
    ? `${normalizeState(signal.next_state)}${
        signal.next_phase_duration_seconds ? ` (${signal.next_phase_duration_seconds}s)` : ""
      }`
    : "Managed by intersection";

  const pedState = crossing?.pedestrian_state || intersection?.pedestrian_state || "DONT_WALK";
  const pedWait =
    crossing?.waiting_count != null ? ` (${crossing.waiting_count} waiting)` : "";

  const alertHtml = signal.is_emergency
    ? `<p class="popup__alert">
         <i class="fa-solid fa-truck-medical" aria-hidden="true"></i>
         Emergency priority active${
           signal.controlled_by_ambulance_id
             ? ` (Ambulance #${escapeHtml(signal.controlled_by_ambulance_id)})`
             : ""
         }.
       </p>`
    : signal.control_mode === "pedestrian" || pedState === "WALK"
    ? `<p class="popup__alert popup__alert--ped">
         <i class="fa-solid fa-person-walking" aria-hidden="true"></i>
         Pedestrian crossing active (${escapeHtml(pedState)}).
       </p>`
    : "";

  return `
    <h3 class="popup__title">Signal #${escapeHtml(signal.id)} - ${escapeHtml(signal.name)}</h3>
    <p class="popup__location">${
      intersection
        ? `Intersection #${escapeHtml(intersection.id)}: ${escapeHtml(intersection.name)}`
        : "Unassigned intersection"
    }</p>
    ${alertHtml}
    <dl class="popup__rows">
      <dt>Current state</dt>
      <dd>${statePill(state)}</dd>
      <dt>Remaining</dt>
      <dd><strong>${rem !== null ? `${escapeHtml(rem)}s` : "Unavailable"}</strong></dd>
      <dt>Phase started</dt>
      <dd>${escapeHtml(formatTime(signal.phase_started_at || signal.updated_at))}</dd>
      <dt>Next state</dt>
      <dd>${escapeHtml(nextInfo)}</dd>
      <dt>Control mode</dt>
      <dd>${escapeHtml(modeLabel)}</dd>
      <dt>Pedestrians</dt>
      <dd>${escapeHtml(pedState)}${escapeHtml(pedWait)}</dd>
      <dt>Road traffic</dt>
      <dd><span class="pill pill--${density.tone}">${escapeHtml(density.label)}</span></dd>
      <dt>Passages</dt>
      <dd>${escapeHtml(signal.passage_count ?? 0)} confirmed ambulance(s)</dd>
      <dt>Last update</dt>
      <dd>${escapeHtml(formatTime(signal.updated_at))}</dd>
    </dl>
    ${(() => {
      const passages = Array.isArray(signal.recent_passages) ? signal.recent_passages : [];
      if (!passages.length) {
        return `<p class="popup__location" style="margin-top:6px">No confirmed ambulance passages recorded yet.</p>`;
      }
      const last = passages[0];
      return `
        <div style="margin-top:8px;padding-top:6px;border-top:1px solid rgba(148,163,184,0.25)">
          <strong style="font-size:12px">Last Ambulance Passage</strong>
          <dl class="popup__rows" style="margin-top:4px">
            <dt>Passed at</dt><dd>${escapeHtml(formatTime(last.passed_at))}</dd>
            <dt>Ambulance / Op</dt><dd>AMB-${escapeHtml(last.ambulance_id)} • Op #${escapeHtml(last.operation_id ?? "-")}</dd>
            <dt>Direction</dt><dd>${escapeHtml(last.passage_direction || "Unavailable")}</dd>
            <dt>State before</dt><dd>${escapeHtml(normalizeState(last.previous_signal_state || "unknown"))}</dd>
            <dt>Priority window</dt><dd>${escapeHtml(formatTime(last.emergency_started_at))} → ${escapeHtml(formatTime(last.emergency_ended_at))}</dd>
            <dt>Verification</dt><dd>${last.confirmed !== false ? "Confirmed" : "Timed out"}</dd>
          </dl>
        </div>`;
    })()}`;
}
