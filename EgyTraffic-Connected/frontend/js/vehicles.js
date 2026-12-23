// Real ambulance presentation helpers.
// Displays actual backend telemetry only; missing speed/heading/location are shown as "Unavailable".

import { compassDirection } from "./geo.js";
import { escapeHtml, formatTime } from "./utils.js";

export const VEHICLE_TYPE_META = {
  AMBULANCE: { label: "Ambulance", icon: "fa-truck-medical", bg: "#ffffff", fg: "#ef4444", line: "#ef4444" },
};

export const VEHICLE_STATUS_META = {
  available: { label: "Available", tone: "muted", order: 3 },
  en_route: { label: "Responding", tone: "red", order: 0 },
  on_scene: { label: "On scene", tone: "yellow", order: 1 },
  IDLE: { label: "Available", tone: "muted", order: 3 },
  EN_ROUTE: { label: "Responding", tone: "red", order: 0 },
  ON_SCENE: { label: "On scene", tone: "yellow", order: 1 },
};

export function getVehicleTypeMeta(type) {
  return VEHICLE_TYPE_META[type] ?? VEHICLE_TYPE_META.AMBULANCE;
}

export function getVehicleStatusMeta(status) {
  return VEHICLE_STATUS_META[status] ?? { label: status || "Unknown", tone: "muted", order: 4 };
}

export function createVehicleIcon(vehicle) {
  const meta = getVehicleTypeMeta("AMBULANCE");
  const tag = vehicle.label || vehicle.tracker_id || `AMB-${vehicle.id}`;
  const hasHeading = vehicle.heading !== null && vehicle.heading !== undefined && Number.isFinite(Number(vehicle.heading));
  const heading = hasHeading ? Number(vehicle.heading) : 0;
  const statusUpper = String(vehicle.status || "").toUpperCase();
  const isPassing = Boolean(vehicle.active_operation_id || statusUpper === "EN_ROUTE");
  const badgeText = vehicle.justPassed ? "PASSED ✓" : isPassing ? "PASSING" : "";

  const isSim = Boolean(vehicle.is_simulated);
  const tagText = isSim ? `${tag} [SIM]` : tag;

  return L.divIcon({
    className: "veh-icon",
    html: `
      <div class="veh" data-status="${escapeHtml(statusUpper)}" data-passing="${isPassing ? "1" : "0"}" data-just-passed="${vehicle.justPassed ? "1" : "0"}" data-stale="${vehicle.is_stale ? "1" : "0"}" data-simulated="${isSim ? "1" : "0"}"
           style="--veh-bg:${meta.bg};--veh-fg:${meta.fg};--veh-line:${meta.line};--veh-heading:${heading}deg">
        <div class="veh__art" aria-hidden="true">
          <svg class="veh__svg" viewBox="0 0 48 104" xmlns="http://www.w3.org/2000/svg">
            <ellipse cx="24" cy="54" rx="23" ry="49" fill="rgba(0,0,0,.25)" />
            <rect x="2" y="16" width="6" height="16" rx="2.5" fill="#111827" />
            <rect x="40" y="16" width="6" height="16" rx="2.5" fill="#111827" />
            <rect x="2" y="70" width="6" height="16" rx="2.5" fill="#111827" />
            <rect x="40" y="70" width="6" height="16" rx="2.5" fill="#111827" />
            <path d="M15 3h18c4 0 6.5 2.5 7.5 7l1.5 12c.5 3 1 6 1 9v54c0 7-3 12-9 13H14c-6-1-9-6-9-13V31c0-3 .5-6 1-9l1.5-12C8.5 5.5 11 3 15 3Z"
                  fill="#ffffff" stroke="#475569" stroke-width="1.6" />
            <rect x="9" y="36" width="30" height="6" rx="2" fill="#1e293b" />
            <rect x="10.5" y="37" width="13" height="4" rx="1.2" fill="#ef4444" />
            <rect x="24.5" y="37" width="13" height="4" rx="1.2" fill="#38bdf8" />
            <rect x="20.5" y="52" width="7" height="22" rx="1.2" fill="#dc2626" />
            <rect x="13" y="59.5" width="22" height="7" rx="1.2" fill="#dc2626" />
          </svg>
        </div>
        <span class="veh__tag">${escapeHtml(tagText)}</span>
        <span class="veh__label" ${badgeText ? "" : "hidden"}>${escapeHtml(badgeText)}</span>
      </div>`,
    iconSize: [30, 56],
    iconAnchor: [15, 28],
    popupAnchor: [0, -26],
  });
}

export function updateVehicleMarker(marker, vehicle) {
  const element = marker.getElement()?.querySelector(".veh");
  if (!element) {
    marker.setIcon(createVehicleIcon(vehicle));
    return;
  }
  const statusUpper = String(vehicle.status || "").toUpperCase();
  const isPassing = Boolean(vehicle.active_operation_id || statusUpper === "EN_ROUTE");
  element.dataset.status = statusUpper;
  element.dataset.passing = isPassing ? "1" : "0";
  element.dataset.justPassed = vehicle.justPassed ? "1" : "0";
  element.dataset.stale = vehicle.is_stale ? "1" : "0";
  const hasHeading = vehicle.heading !== null && vehicle.heading !== undefined && Number.isFinite(Number(vehicle.heading));
  element.style.setProperty("--veh-heading", `${hasHeading ? Number(vehicle.heading) : 0}deg`);
  const lbl = element.querySelector(".veh__label");
  if (lbl) {
    const badgeText = vehicle.justPassed ? "PASSED ✓" : isPassing ? "PASSING" : "";
    lbl.hidden = !badgeText;
    lbl.textContent = badgeText;
  }
}

export function buildVehiclePopup(vehicle) {
  const status = getVehicleStatusMeta(vehicle.status);
  const speedText =
    vehicle.speed_kmh !== null && vehicle.speed_kmh !== undefined
      ? `${Math.round(Number(vehicle.speed_kmh))} km/h`
      : "Unavailable";
  const headingText =
    vehicle.heading !== null && vehicle.heading !== undefined
      ? `${Math.round(Number(vehicle.heading))}° (${compassDirection(vehicle.heading)})`
      : "Unavailable";

  const staleNote = vehicle.is_stale
    ? `<p class="popup__alert">Stale detection (no recent AI update)</p>`
    : "";

  const isSim = Boolean(vehicle.is_simulated);
  const upcomingText =
    Array.isArray(vehicle.upcoming_intersections) && vehicle.upcoming_intersections.length
      ? vehicle.upcoming_intersections.join(", ")
      : "None nearby";

  return `
    <h3 class="popup__title">
      <span class="popup__icon popup__icon--square" style="--evt-color:#ffffff;color:#ef4444">
        <i class="fa-solid fa-truck-medical" aria-hidden="true"></i>
      </span>
      ${escapeHtml(vehicle.label || vehicle.tracker_id || `AMB-${vehicle.id}`)}
    </h3>
    <p class="popup__location">Ambulance ID #${escapeHtml(vehicle.id)} • ${
      isSim ? "Simulated (Dev)" : "Real AI Detection"
    }${vehicle.camera_id ? ` • Camera: ${escapeHtml(vehicle.camera_id)}` : ""}</p>
    ${staleNote}
    <dl class="popup__rows">
      <dt>Status</dt>
      <dd><span class="pill pill--${status.tone}">${escapeHtml(status.label)}</span></dd>
      <dt>Source</dt>
      <dd>${isSim ? "Simulator" : "AI Model"}</dd>
      <dt>Priority</dt>
      <dd>Level ${escapeHtml(vehicle.priority ?? 1)}</dd>
      <dt>Speed</dt>
      <dd>${escapeHtml(speedText)}</dd>
      <dt>Heading</dt>
      <dd>${escapeHtml(headingText)}</dd>
      <dt>Operation</dt>
      <dd>${vehicle.active_operation_id ? `#${escapeHtml(vehicle.active_operation_id)}` : "None"}</dd>
      <dt>Upcoming</dt>
      <dd>${escapeHtml(upcomingText)}</dd>
      <dt>Last update</dt>
      <dd>${escapeHtml(formatTime(vehicle.last_seen || vehicle.detected_at))}</dd>
    </dl>`;
}
