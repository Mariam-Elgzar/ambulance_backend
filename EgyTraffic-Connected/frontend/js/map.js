// ==========================================================================
// Live Map page: displays real backend intersections, signals with synchronized
// countdowns, pedestrian priority, active ambulances (never static/mock),
// road congestion colors, and passage statistics over SSE.
// ==========================================================================

import { MAP_CONFIG, CITIES, LOG_CONFIG } from "./config.js";
import { API_CONFIG } from "./config.js";
import {
  connectTrafficStream,
  fetchAllSignals,
  fetchMapSnapshot,
  fetchSignalDashboard,
  getEvents,
  loadRoadNetwork,
  syncOverpassSignals,
  updateCameraAssignment,
} from "./dataService.js?v=20261222";
import {
  buildSignalPopup,
  computeRemainingSeconds,
  createSignalIcon,
  normalizeState,
  updateSignalMarker,
} from "./signals.js";
import {
  buildVehiclePopup,
  createVehicleIcon,
  getVehicleStatusMeta,
  updateVehicleMarker,
} from "./vehicles.js";
import { createTrafficLayer } from "./trafficLayer.js";
import { escapeHtml, formatRelative, storageGet, storageSet } from "./utils.js";

/* ---------- DOM references ---------- */
const mapEl = document.getElementById("map");
const statusEl = document.getElementById("map-status");
const statusTextEl = document.getElementById("map-status-text");
const retryBtn = document.getElementById("map-retry");
const citySelect = document.getElementById("city-select");
const signalSelect = document.getElementById("signal-select");
const followBtn = document.getElementById("follow-toggle");
const syncOverpassBtn = document.getElementById("sync-overpass");
const resetBtn = document.getElementById("reset-view");
const tilesBtn = document.getElementById("toggle-tiles");
const signalCountEl = document.getElementById("signal-count");
const liveDotEl = document.getElementById("live-dot");
const liveStatusTextEl = document.getElementById("live-status-text");
const toastEl = document.getElementById("toast");

const panelToggleBtn = document.getElementById("toggle-panel");
const panelBadgeEl = document.getElementById("panel-badge");
const panelEl = document.getElementById("ops-panel");
const panelCloseBtn = document.getElementById("close-panel");
const panelSummaryEl = document.getElementById("panel-summary");
const tabButtons = document.querySelectorAll("[data-tab]");
const tabFleetCountEl = document.getElementById("tab-fleet-count");
const tabLogCountEl = document.getElementById("tab-log-count");
const fleetEmptyEl = document.getElementById("fleet-empty");
const fleetListEl = document.getElementById("fleet-list");
const logListEl = document.getElementById("log-list");
const logEmptyEl = document.getElementById("log-empty");
const passageTotalEl = document.getElementById("passage-total-label");
const refreshMapBtn = document.getElementById("refresh-map");

const monAllSignalsEl = document.getElementById("mon-all-signals");
const monCamStreamPillEl = document.getElementById("mon-cam-stream-pill");
const monCamPreviewEl = document.getElementById("mon-cam-preview");
const monCamImgEl = document.getElementById("mon-cam-img");
const fullVideoBtn = document.getElementById("full-video-btn");
const toolbarFullVideoBtn = document.getElementById("toolbar-full-video");
const videoPanelEl = document.getElementById("video-panel");
const closeVideoPanelBtn = document.getElementById("close-video-panel");
const videoPanelTitleEl = document.getElementById("video-panel-title");
const videoPanelSubEl = document.getElementById("video-panel-sub");
const videoPanelStatusEl = document.getElementById("video-panel-status");
const videoPanelStateEl = document.getElementById("video-panel-state");
const videoPanelStateTextEl = document.getElementById("video-panel-state-text");
const videoPanelImgEl = document.getElementById("video-panel-img");
const videoPanelMetaEl = document.getElementById("video-panel-meta");
const videoPanelReconnectBtn = document.getElementById("video-panel-reconnect");
const monIntersectionEl = document.getElementById("mon-intersection");
const monSignalEl = document.getElementById("mon-signal");
const monAssignBtn = document.getElementById("mon-assign-btn");
const monPeriodEl = document.getElementById("mon-period");
const monCamVersionEl = document.getElementById("mon-cam-version");
const monCamStatusEl = document.getElementById("mon-cam-status");
const monSigPillEl = document.getElementById("mon-sig-pill");
const monSigNameEl = document.getElementById("mon-sig-name");
const monSigPhaseEl = document.getElementById("mon-sig-phase");
const monSigRemEl = document.getElementById("mon-sig-rem");
const monSigUpdatedEl = document.getElementById("mon-sig-updated");
const monSigLastPassEl = document.getElementById("mon-sig-last-pass");
const monSourceBadgeEl = document.getElementById("mon-source-badge");
const monCountingNoteEl = document.getElementById("mon-counting-note");
const monRecentEventsEl = document.getElementById("mon-recent-events");

/* ---------- State ---------- */
const signalMarkers = new Map();
const signalsById = new Map();
const intersectionsById = new Map();
const crossingsByIntersection = new Map();
const roadsById = new Map();
const vehicleMarkers = new Map();
const vehicleRoutes = new Map();
const vehiclesById = new Map();
let lastEvents = [];
let totalPassages = 0;
let staleAmbulanceSec = 30;
let aiStatusState = "unknown";
let sseStatusState = "connecting";
let cameraAssignment = null;
let selectedMonitorIntersectionId = null;
let selectedMonitorSignalId = null;
let selectedFleetVehicleId = null;
let selectedLogEventId = null;
let currentTrafficStats = null;
let currentMonitorDash = null;
let monStreamCamId = null;
let videoPanelCamId = null;
let monitorRefreshTimer = null;
let monitorRefreshInFlight = false;
let monitorRefreshQueued = false;

let followId = null;
let flying = false;
let disconnectStream = null;

/* ---------- Map Setup ---------- */
const map = L.map(mapEl, {
  center: MAP_CONFIG.defaultCenter,
  zoom: MAP_CONFIG.defaultZoom,
  minZoom: MAP_CONFIG.minZoom,
  maxZoom: MAP_CONFIG.maxZoom,
  maxBounds: MAP_CONFIG.maxBounds,
  maxBoundsViscosity: 0.8,
  zoomControl: false,
});

L.tileLayer(MAP_CONFIG.tileUrl, {
  maxZoom: MAP_CONFIG.maxZoom,
  attribution: MAP_CONFIG.tileAttribution,
}).addTo(map);

L.control.zoom({ position: "bottomright" }).addTo(map);

const trafficLayer = createTrafficLayer(map);
const labelPane = map.createPane("roadLabels");
labelPane.style.zIndex = 480;
labelPane.style.pointerEvents = "none";
const labelLayer = L.layerGroup().addTo(map);
const routeLayer = L.layerGroup().addTo(map);
const signalLayer = L.layerGroup().addTo(map);
const vehicleLayer = L.layerGroup().addTo(map);

/* ---------- Status & Connection Indicators ---------- */
function showStatus(message, { isError = false, canRetry = false } = {}) {
  statusTextEl.textContent = message;
  statusEl.classList.toggle("is-error", isError);
  retryBtn.hidden = !canRetry;
  statusEl.hidden = false;
}

function hideStatus() {
  statusEl.hidden = true;
}

let toastTimer = null;
function showToast(message) {
  toastEl.textContent = message;
  toastEl.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    toastEl.hidden = true;
  }, 3500);
}

function updateConnectionUi() {
  const topbarText = document.getElementById("topbar-live-text");
  const aiLabel =
    aiStatusState === "online"
      ? "AI Online"
      : aiStatusState === "offline"
      ? "AI Offline"
      : "AI Idle";

  if (sseStatusState === "connected") {
    liveDotEl.style.background = aiStatusState === "offline" ? "var(--yellow)" : "var(--green)";
    liveStatusTextEl.textContent = `Live • ${aiLabel}`;
  } else if (sseStatusState === "reconnecting") {
    liveDotEl.style.background = "var(--red)";
    liveStatusTextEl.textContent = "Reconnecting...";
  } else {
    liveDotEl.style.background = "var(--yellow)";
    liveStatusTextEl.textContent = "Connecting...";
  }

  if (topbarText) {
    topbarText.textContent = `${sseStatusState === "connected" ? "Live" : "Reconnecting"} • ${aiLabel}`;
  }
}

/* ---------- Signals & Intersections ---------- */
function renderSignals(signals) {
  signalLayer.clearLayers();
  signalMarkers.clear();
  signalsById.clear();

  signals.forEach((signal) => {
    signalsById.set(signal.id, signal);
    const marker = L.marker([signal.lat, signal.lng], {
      icon: createSignalIcon(signal),
      title: `#${signal.id} - ${signal.name}`,
      keyboard: true,
      zIndexOffset: 200,
    });
    marker.bindPopup(
      () => {
        const s = signalsById.get(signal.id) || signal;
        const inter = s.intersection_id ? intersectionsById.get(s.intersection_id) : null;
        const crossing = s.intersection_id ? crossingsByIntersection.get(s.intersection_id) : null;
        return buildSignalPopup(s, inter, crossing);
      },
      { minWidth: 260 }
    );
    marker.addTo(signalLayer);
    signalMarkers.set(signal.id, marker);
  });

  signalCountEl.textContent = `${signals.length} signals`;
  fillSignalSelect(signals);
}

function refreshSignalMarkerAndPopup(signalId) {
  const signal = signalsById.get(signalId);
  const marker = signalMarkers.get(signalId);
  if (!signal || !marker) return;
  updateSignalMarker(marker, signal);
  if (marker.isPopupOpen()) {
    const inter = signal.intersection_id ? intersectionsById.get(signal.intersection_id) : null;
    const crossing = signal.intersection_id ? crossingsByIntersection.get(signal.intersection_id) : null;
    marker.getPopup().setContent(buildSignalPopup(signal, inter, crossing));
  }
}

function handleSignalDelta(delta) {
  const id = delta.light_id ?? delta.id;
  const existing = signalsById.get(id);
  if (!existing) return;

  const updated = {
    ...existing,
    state: delta.state ?? existing.state,
    green_seconds: delta.green_seconds ?? existing.green_seconds,
    is_emergency: delta.is_emergency ?? existing.is_emergency,
    is_pedestrian_priority: delta.is_pedestrian_priority ?? existing.is_pedestrian_priority,
    control_mode: delta.control_mode ?? existing.control_mode,
    phase_mode_label: delta.phase_mode_label ?? existing.phase_mode_label,
    phase_started_at: delta.phase_started_at ?? existing.phase_started_at,
    phase_ends_at: delta.phase_ends_at !== undefined ? delta.phase_ends_at : existing.phase_ends_at,
    remaining_seconds: delta.remaining_seconds !== undefined ? delta.remaining_seconds : existing.remaining_seconds,
    next_state: delta.next_state !== undefined ? delta.next_state : existing.next_state,
    next_phase_duration_seconds:
      delta.next_phase_duration_seconds !== undefined
        ? delta.next_phase_duration_seconds
        : existing.next_phase_duration_seconds,
    controlled_by_ambulance_id:
      delta.controlled_by_ambulance_id !== undefined
        ? delta.controlled_by_ambulance_id
        : existing.controlled_by_ambulance_id,
    updated_at: delta.updated_at || new Date().toISOString(),
  };

  signalsById.set(id, updated);
  refreshSignalMarkerAndPopup(id);
  if (selectedMonitorSignalId === id) {
    renderMonitorSignalState();
  }
  updateSummary();
}

function fillSignalSelect(signals) {
  const current = signalSelect.value;
  signalSelect.innerHTML = '<option value="">Select signal...</option>';
  signals.forEach((signal) => {
    const option = document.createElement("option");
    option.value = String(signal.id);
    option.textContent = `#${signal.id} - ${signal.name} (${normalizeState(signal.state)})`;
    signalSelect.appendChild(option);
  });
  if (current) signalSelect.value = current;
}

function flyToSignal(id) {
  const marker = signalMarkers.get(Number(id));
  if (!marker) return;
  map.once("moveend", () => marker.openPopup());
  map.flyTo(marker.getLatLng(), MAP_CONFIG.focusZoom, { duration: 1.0 });
}

/* ---------- Ambulances (Active & Non-Stale Only) ---------- */
function shouldDisplayAmbulance(amb) {
  if (!amb) return false;
  if (amb.status === "available") return false;
  if (amb.is_stale) return false;
  if (amb.lat == null || amb.lng == null) return false;
  return true;
}

function renderVehicles(ambulances) {
  vehicleLayer.clearLayers();
  routeLayer.clearLayers();
  vehicleMarkers.clear();
  vehicleRoutes.clear();
  vehiclesById.clear();

  ambulances.filter(shouldDisplayAmbulance).forEach((amb) => {
    upsertAmbulance(amb, false);
  });

  renderFleetPanel();
}

function upsertAmbulance(rawAmb, refreshPanel = true) {
  const amb = {
    ...rawAmb,
    label: rawAmb.label || rawAmb.tracker_id || `AMB-${rawAmb.id}`,
    is_stale: Boolean(rawAmb.is_stale),
  };

  if (!shouldDisplayAmbulance(amb)) {
    removeAmbulance(amb.id);
    if (refreshPanel) renderFleetPanel();
    return;
  }

  vehiclesById.set(amb.id, amb);
  const existingMarker = vehicleMarkers.get(amb.id);
  if (existingMarker) {
    existingMarker.setLatLng([amb.lat, amb.lng]);
    updateVehicleMarker(existingMarker, amb);
    if (existingMarker.isPopupOpen()) {
      existingMarker.getPopup().setContent(buildVehiclePopup(amb));
    }
  } else {
    const marker = L.marker([amb.lat, amb.lng], {
      icon: createVehicleIcon(amb),
      title: `${amb.label} - ${getVehicleStatusMeta(amb.status).label}`,
      keyboard: true,
      zIndexOffset: 1000,
    });
    marker.bindPopup(() => buildVehiclePopup(vehiclesById.get(amb.id) || amb), { minWidth: 260 });
    marker.addTo(vehicleLayer);
    vehicleMarkers.set(amb.id, marker);
  }

  if (Array.isArray(amb.route_waypoints) && amb.route_waypoints.length >= 2) {
    const existingRoute = vehicleRoutes.get(amb.id);
    if (existingRoute) {
      existingRoute.setLatLngs(amb.route_waypoints);
    } else {
      const poly = L.polyline(amb.route_waypoints, {
        color: amb.is_simulated ? "#38bdf8" : "#ef4444",
        weight: 4,
        opacity: 0.85,
        dashArray: "8 6",
      }).addTo(routeLayer);
      vehicleRoutes.set(amb.id, poly);
    }
  }

  if (followId === amb.id && !flying) {
    map.setView([amb.lat, amb.lng], map.getZoom(), { animate: false });
  }

  if (refreshPanel) renderFleetPanel();
}

function removeAmbulance(ambulanceId) {
  const marker = vehicleMarkers.get(ambulanceId);
  if (marker) {
    vehicleLayer.removeLayer(marker);
    vehicleMarkers.delete(ambulanceId);
  }
  const route = vehicleRoutes.get(ambulanceId);
  if (route) {
    routeLayer.removeLayer(route);
    vehicleRoutes.delete(ambulanceId);
  }
  vehiclesById.delete(ambulanceId);
  if (followId === ambulanceId) stopFollow();
}

function focusVehicle(id) {
  const marker = vehicleMarkers.get(Number(id));
  if (!marker) return;
  map.once("moveend", () => marker.openPopup());
  map.flyTo(marker.getLatLng(), MAP_CONFIG.followZoom, { duration: 1.0 });
}

/* ---------- Camera Follow ---------- */
function startFollow(id) {
  const vehicle = vehiclesById.get(id);
  if (!vehicle) return;
  followId = id;
  followBtn.setAttribute("aria-pressed", "true");
  flying = true;
  map.flyTo([vehicle.lat, vehicle.lng], MAP_CONFIG.followZoom, { duration: 1 });
  setTimeout(() => {
    flying = false;
  }, 1100);
}

function stopFollow() {
  followId = null;
  flying = false;
  followBtn.setAttribute("aria-pressed", "false");
}

map.on("dragstart", () => {
  if (followId) stopFollow();
});

followBtn.addEventListener("click", () => {
  if (followId) {
    stopFollow();
    return;
  }
  const target = [...vehiclesById.values()][0];
  if (!target) {
    showToast("No active ambulance is currently on the map.");
    return;
  }
  startFollow(target.id);
});

/* ---------- Side Panel ---------- */
function setPanelOpen(open) {
  panelEl.hidden = !open;
  panelToggleBtn.setAttribute("aria-pressed", String(open));
  setTimeout(() => map.invalidateSize({ animate: false }), 60);
}

function setTab(name) {
  tabButtons.forEach((button) => {
    const selected = button.dataset.tab === name;
    button.setAttribute("aria-selected", String(selected));
    document.getElementById(`panel-${button.dataset.tab}`).hidden = !selected;
  });
}

function setBadge(element, count) {
  element.textContent = String(count);
  element.classList.toggle("badge--zero", count === 0);
}

function updateSummary() {
  const activeCount = vehiclesById.size;
  const prioritized = [...signalsById.values()].filter((s) => s.is_emergency).length;
  setBadge(panelBadgeEl, activeCount);
  setBadge(tabFleetCountEl, activeCount);
  setBadge(tabLogCountEl, lastEvents.length);
  panelSummaryEl.textContent = `${activeCount} active ambulance(s), ${prioritized} priority signal(s)`;
  passageTotalEl.textContent = `Passages: ${totalPassages}`;
}

function renderFleetPanel() {
  const scrollEl = document.getElementById("panel-fleet");
  const prevScroll = scrollEl ? scrollEl.scrollTop : 0;
  const list = [...vehiclesById.values()];
  fleetEmptyEl.hidden = list.length > 0;

  const existingById = new Map();
  fleetListEl.querySelectorAll("li[data-vehicle-id]").forEach((li) => {
    existingById.set(li.dataset.vehicleId, li);
  });

  const activeIds = new Set(list.map((v) => String(v.id)));
  existingById.forEach((li, id) => {
    if (!activeIds.has(id)) li.remove();
  });

  list.forEach((v) => {
    const idStr = String(v.id);
    const status = getVehicleStatusMeta(v.status);
    const speedText = v.speed_kmh != null ? `${Math.round(v.speed_kmh)} km/h` : "Speed N/A";
    const simTag = v.is_simulated ? " [SIM]" : " [AI]";
    const isSel = selectedFleetVehicleId != null && String(selectedFleetVehicleId) === idStr;

    let li = existingById.get(idStr);
    if (!li) {
      li = document.createElement("li");
      li.dataset.vehicleId = idStr;
      li.innerHTML = `
        <button class="fleet-item${isSel ? " is-selected" : ""}" type="button" data-vehicle-id="${escapeHtml(idStr)}"
                style="--veh-bg:#ffffff;--veh-fg:#ef4444">
          <span class="fleet-item__icon"><i class="fa-solid fa-truck-medical" aria-hidden="true"></i></span>
          <span class="fleet-item__body">
            <span class="fleet-item__title"></span>
            <span class="fleet-item__dest"></span>
          </span>
          <span class="pill"></span>
        </button>`;
      fleetListEl.appendChild(li);
    }
    const btn = li.querySelector("button.fleet-item");
    if (btn) btn.classList.toggle("is-selected", isSel);
    const titleEl = li.querySelector(".fleet-item__title");
    if (titleEl) titleEl.textContent = `${v.label || v.tracker_id || `AMB-${v.id}`}${simTag}`;
    const destEl = li.querySelector(".fleet-item__dest");
    if (destEl) destEl.textContent = `${speedText} • Priority ${v.priority ?? 1}`;
    const pillEl = li.querySelector(".pill");
    if (pillEl) {
      pillEl.className = `pill pill--${status.tone}`;
      pillEl.textContent = status.label;
    }
  });

  if (scrollEl) scrollEl.scrollTop = prevScroll;
  updateSummary();
}

fleetListEl.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-vehicle-id]");
  if (!btn) return;
  selectedFleetVehicleId = btn.dataset.vehicleId;
  fleetListEl.querySelectorAll(".fleet-item").forEach((el) => {
    el.classList.toggle("is-selected", el.dataset.vehicleId === selectedFleetVehicleId);
  });
  if (window.innerWidth <= 960) setPanelOpen(false);
  focusVehicle(btn.dataset.vehicleId);
});

function pushLogEvent(evt) {
  if (evt?.id && lastEvents.some((x) => x.id === evt.id)) return;
  lastEvents = [evt, ...lastEvents].slice(0, LOG_CONFIG.listSize);
  renderLog();
}

function renderLog() {
  const scrollEl = document.getElementById("panel-log");
  const prevScroll = scrollEl ? scrollEl.scrollTop : 0;
  const recent = lastEvents.slice(0, LOG_CONFIG.listSize);
  logEmptyEl.hidden = recent.length > 0;

  const existingById = new Map();
  logListEl.querySelectorAll("li[data-event-id]").forEach((li) => {
    existingById.set(li.dataset.eventId, li);
  });

  const activeIds = new Set(recent.map((e) => String(e.id)));
  existingById.forEach((li, id) => {
    if (!activeIds.has(id)) li.remove();
  });

  // Render in chronological order without wiping existing nodes when unchanged
  recent.forEach((event, idx) => {
    const idStr = String(event.id ?? idx);
    const isPass = event.type === "EMERGENCY_VEHICLE_PASSED";
    const icon = isPass ? "fa-circle-check" : "fa-truck-medical";
    const color = isPass ? "#22c55e" : "#ef4444";
    const title = event.vehicle_id ? `${event.type} • ${event.vehicle_id}` : event.type;
    const isSel = selectedLogEventId != null && String(selectedLogEventId) === idStr;

    let li = existingById.get(idStr);
    if (!li) {
      li = document.createElement("li");
      li.dataset.eventId = idStr;
      li.innerHTML = `
        <button class="evt-item${event.status === "RESOLVED" ? " is-resolved" : ""}${isSel ? " is-selected" : ""}"
                type="button" data-event-id="${escapeHtml(idStr)}" data-signal-id="${escapeHtml(event.signal_id ?? "")}">
          <span class="evt-item__icon" style="--evt-color:${color}">
            <i class="fa-solid ${icon}" aria-hidden="true"></i>
          </span>
          <span class="evt-item__body">
            <span class="evt-item__title"></span>
            <span class="evt-item__desc"></span>
          </span>
          <span class="evt-item__meta">
            <span class="evt-item__time"></span>
          </span>
        </button>`;
    }
    const btn = li.querySelector("button.evt-item");
    if (btn) {
      btn.classList.toggle("is-resolved", event.status === "RESOLVED");
      btn.classList.toggle("is-selected", isSel);
      btn.dataset.signalId = String(event.signal_id ?? "");
    }
    const tEl = li.querySelector(".evt-item__title");
    if (tEl) tEl.textContent = title;
    const dEl = li.querySelector(".evt-item__desc");
    if (dEl) dEl.textContent = `${event.location || "-"}: ${event.description || ""}`;
    const tmEl = li.querySelector(".evt-item__time");
    if (tmEl) tmEl.textContent = formatRelative(event.timestamp);

    const currentAtIdx = logListEl.children[idx];
    if (currentAtIdx !== li) {
      logListEl.insertBefore(li, currentAtIdx || null);
    }
  });

  if (scrollEl) scrollEl.scrollTop = prevScroll;
  updateSummary();
}

logListEl.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-signal-id]");
  if (!btn) return;
  selectedLogEventId = btn.dataset.eventId || null;
  logListEl.querySelectorAll(".evt-item").forEach((el) => {
    el.classList.toggle("is-selected", el.dataset.eventId === selectedLogEventId);
  });
  if (!btn.dataset.signalId) return;
  if (window.innerWidth <= 960) setPanelOpen(false);
  flyToSignal(btn.dataset.signalId);
});

panelToggleBtn.addEventListener("click", () => setPanelOpen(panelEl.hidden));
panelCloseBtn.addEventListener("click", () => setPanelOpen(false));
tabButtons.forEach((btn) => btn.addEventListener("click", () => setTab(btn.dataset.tab)));

/* ---------- Apply Full Snapshot ---------- */
async function applySnapshot(snapshot, fitBoundsOnInitial = false) {
  staleAmbulanceSec = snapshot.stale_ambulance_seconds || 30;
  aiStatusState = snapshot.ai_status?.status || "unknown";
  updateConnectionUi();

  intersectionsById.clear();
  (snapshot.intersections || []).forEach((inter) => intersectionsById.set(inter.id, inter));

  crossingsByIntersection.clear();
  (snapshot.pedestrian_crossings || []).forEach((c) =>
    crossingsByIntersection.set(c.intersection_id, c)
  );

  totalPassages = snapshot.passage_stats?.total_passages ?? totalPassages;
  if (snapshot.camera_assignment) {
    cameraAssignment = snapshot.camera_assignment;
    if (selectedMonitorIntersectionId == null && cameraAssignment.intersection_id != null) {
      selectedMonitorIntersectionId = cameraAssignment.intersection_id;
    }
    if (selectedMonitorSignalId == null && cameraAssignment.traffic_light_id != null) {
      selectedMonitorSignalId = cameraAssignment.traffic_light_id;
    }
  }
  if (snapshot.traffic_stats && selectedMonitorSignalId === snapshot.traffic_stats.traffic_light_id) {
    currentTrafficStats = snapshot.traffic_stats;
  }

  roadsById.clear();
  (snapshot.roads || []).forEach((r) => roadsById.set(r.id, r));

  renderSignals(snapshot.traffic_lights || []);
  renderVehicles(snapshot.ambulances || []);
  populateMonitorDropdowns();
  renderMonitorPanel();

  if (fitBoundsOnInitial) {
    const coords = (snapshot.traffic_lights || []).map((l) => [l.lat, l.lng]);
    if (coords.length >= 1) {
      map.fitBounds(L.latLngBounds(coords), { padding: [80, 80], maxZoom: 16 });
    }
    trafficLayer.clear();
    labelLayer.clearLayers();
    await loadRoadNetwork({
      roads: snapshot.roads || [],
      onCorridor: (road, points) => trafficLayer.addRoad(road, points),
    });
  } else {
    (snapshot.roads || []).forEach((road) => trafficLayer.updateRoad(road));
  }

  updateSummary();
}

/* ---------- 1s Visual Countdown + Stale Ambulance Check ---------- */
setInterval(() => {
  signalsById.forEach((sig, id) => {
    const marker = signalMarkers.get(id);
    if (!marker) return;
    const rem = computeRemainingSeconds(sig);
    const cdEl = marker.getElement()?.querySelector(".sig__countdown");
    if (cdEl) cdEl.textContent = rem !== null ? `${rem}s` : "--";
    if (id === selectedMonitorSignalId && monSigRemEl) {
      monSigRemEl.textContent = rem !== null ? `${rem}s` : "--";
    }
    if (marker.isPopupOpen()) {
      const inter = sig.intersection_id ? intersectionsById.get(sig.intersection_id) : null;
      const crossing = sig.intersection_id ? crossingsByIntersection.get(sig.intersection_id) : null;
      marker.getPopup().setContent(buildSignalPopup(sig, inter, crossing));
    }
  });

  // Remove ambulances from live map if no update received within stale threshold
  const nowMs = Date.now();
  let removedAny = false;
  vehiclesById.forEach((amb, id) => {
    const seenIso = String(amb.last_seen || "");
    const parsed = Date.parse(seenIso.endsWith("Z") ? seenIso : `${seenIso}Z`);
    if (Number.isFinite(parsed) && (nowMs - parsed) / 1000 > staleAmbulanceSec + 5) {
      removeAmbulance(id);
      removedAny = true;
    }
  });
  if (removedAny) renderFleetPanel();
}, 1000);

/* ---------- Load & Stream ---------- */
async function loadAll() {
  showStatus("Connecting to traffic backend...");
  if (disconnectStream) {
    disconnectStream();
    disconnectStream = null;
  }

  try {
    const [snapshot, events, allSignals] = await Promise.all([
      fetchMapSnapshot(),
      getEvents(),
      fetchAllSignals().catch(() => null),
    ]);
    lastEvents = events || [];
    await applySnapshot(snapshot, true);
    if (Array.isArray(allSignals) && allSignals.length && monAllSignalsEl) {
      populateMonitorDropdowns(allSignals);
    }
    renderLog();
    hideStatus();

    disconnectStream = connectTrafficStream({
      onConnectionChange: (state) => {
        sseStatusState = state;
        updateConnectionUi();
      },
      onSnapshot: (snap) => applySnapshot(snap, false),
      onSignalChanged: handleSignalDelta,
      onAmbulanceEvent: (payload) => {
        if (payload.ambulance) {
          upsertAmbulance(payload.ambulance, true);
          if (
            payload.traffic_action?.opened_light_id &&
            Number(payload.traffic_action.opened_light_id) === Number(selectedMonitorSignalId)
          ) {
            scheduleMonitorRefresh();
          }
          if (payload.type === "ambulance_event" && !payload.deduplicated) {
            const ambLabel = payload.ambulance.label || payload.ambulance.tracker_id || `AMB-${payload.ambulance.id}`;
            const loc = payload.ambulance.location_name || payload.ambulance.camera_location || "monitored zone";
            showToast(`Ambulance ${ambLabel} detected near ${loc}`);
            pushLogEvent({
              id: `DET-${payload.event_id || Date.now()}`,
              type: "AMBULANCE_DETECTED",
              location: loc,
              signal_id: payload.traffic_action?.opened_light_id ?? null,
              vehicle_id: ambLabel,
              timestamp: payload.ambulance.detected_at || new Date().toISOString(),
              status: "ACTIVE",
              description: payload.traffic_action?.opened_light
                ? `Priority on ${payload.traffic_action.opened_light}`
                : "Telemetry updated",
            });
          }
        }
      },
      onOperationUpdated: (opEvt) => {
        if (
          !opEvt?.traffic_light_id ||
          Number(opEvt.traffic_light_id) === Number(selectedMonitorSignalId)
        ) {
          scheduleMonitorRefresh();
        }
        updateSummary();
      },
      onRoadUpdated: (road) => {
        const mapped = {
          id: road.road_id,
          name: road.name,
          congestion: road.congestion_level,
          color: road.color,
          vehicle_count: road.vehicle_count,
          traffic_density: road.traffic_density,
          average_speed_kmh: road.average_speed_kmh,
          is_standstill: road.is_standstill,
          is_stale: road.is_stale,
          last_observation_at: road.last_observation_at,
          updated_at: road.updated_at,
        };
        trafficLayer.updateRoad(mapped);
        if (road.traffic_light_id && signalsById.has(road.traffic_light_id)) {
          const sig = signalsById.get(road.traffic_light_id);
          sig.congestion = road.congestion_level;
          refreshSignalMarkerAndPopup(sig.id);
        }
      },
      onPedestrianUpdated: (ped) => {
        if (ped.intersection_id) {
          const prev = crossingsByIntersection.get(ped.intersection_id) || {};
          crossingsByIntersection.set(ped.intersection_id, { ...prev, ...ped });
          const inter = intersectionsById.get(ped.intersection_id);
          if (inter) {
            inter.pedestrian_state = ped.pedestrian_state;
            (inter.light_ids || []).forEach(refreshSignalMarkerAndPopup);
          }
        }
      },
      onPassageRecorded: (p) => {
        if (typeof p.light_passage_count === "number" && signalsById.has(p.traffic_light_id)) {
          const sig = signalsById.get(p.traffic_light_id);
          sig.passage_count = p.light_passage_count;
          const prevList = Array.isArray(sig.recent_passages) ? sig.recent_passages : [];
          sig.recent_passages = [p, ...prevList].slice(0, 5);
          refreshSignalMarkerAndPopup(sig.id);
        }
        if (selectedMonitorSignalId === p.traffic_light_id) {
          refreshMonitorStats();
        }
        if (p.ambulance_id && vehiclesById.has(p.ambulance_id)) {
          const v = { ...vehiclesById.get(p.ambulance_id), justPassed: true };
          upsertAmbulance(v, false);
          setTimeout(() => {
            if (vehiclesById.has(p.ambulance_id)) {
              upsertAmbulance({ ...vehiclesById.get(p.ambulance_id), justPassed: false }, false);
            }
          }, 4000);
        }
        totalPassages += 1;
        updateSummary();
        showToast(`Ambulance #${p.ambulance_id} passed Signal #${p.traffic_light_id} (Total: ${p.light_passage_count ?? totalPassages})`);
        pushLogEvent({
          id: `PASS-${p.passage_id || Date.now()}`,
          type: "EMERGENCY_VEHICLE_PASSED",
          location: `Signal #${p.traffic_light_id}`,
          signal_id: p.traffic_light_id,
          vehicle_id: `AMB-${p.ambulance_id}`,
          timestamp: p.passed_at || new Date().toISOString(),
          status: "RESOLVED",
          description: `Passed via ${p.passage_method}`,
        });
      },
      onSessionChanged: () => {
        scheduleMonitorRefresh();
      },
      onAiStatus: (ai) => {
        aiStatusState = ai.status || "unknown";
        updateConnectionUi();
        renderMonitorCameraMeta();
        if (aiStatusState === "offline") {
          showToast("Warning: AI model connection timed out.");
        }
      },
      onTrafficStats: (statsEvt) => {
        if (Number(selectedMonitorSignalId) === Number(statsEvt.traffic_light_id)) {
          currentTrafficStats = {
            ...(currentTrafficStats || {}),
            traffic_light_id: statsEvt.traffic_light_id,
            intersection_id: statsEvt.intersection_id,
            counting_mode: statsEvt.counting_mode,
            live_counts: statsEvt.live_counts,
            cumulative_counts: statsEvt.cumulative_counts,
            confirmed_ambulance_passages: statsEvt.confirmed_ambulance_passages,
            last_updated_at: statsEvt.event_timestamp,
            recent_events: [
              {
                id: statsEvt.stat_event_id,
                camera_id: statsEvt.camera_id,
                source: statsEvt.source,
                is_simulated: statsEvt.is_simulated,
                event_timestamp: statsEvt.event_timestamp,
                ...(statsEvt.live_counts || {}),
              },
              ...(currentTrafficStats?.recent_events || []),
            ].slice(0, 15),
          };
          renderMonitorPanel();
          if (monPeriodEl && monPeriodEl.value !== "today") {
            scheduleMonitorRefresh();
          }
        }
      },
      onCameraAssignmentChanged: (assignEvt) => {
        cameraAssignment = {
          ...(cameraAssignment || {}),
          ...assignEvt,
        };
        selectedMonitorIntersectionId = assignEvt.intersection_id;
        selectedMonitorSignalId = assignEvt.traffic_light_id;
        populateMonitorDropdowns();
        refreshMonitorStats();
        showToast(`CAM-001 assigned to ${assignEvt.signal_name || `Signal #${assignEvt.traffic_light_id}`}`);
      },
      onCameraStreamStatus: (camEvt) => {
        if (currentMonitorDash?.camera?.camera_id === camEvt.camera_id) {
          currentMonitorDash.camera = {
            ...currentMonitorDash.camera,
            stream_status: camEvt.stream_status,
            last_frame_at: camEvt.last_frame_at || currentMonitorDash.camera.last_frame_at,
            frame_seq: camEvt.frame_seq ?? currentMonitorDash.camera.frame_seq,
          };
          renderMonitorCameraMeta();
        }
      },
    });
  } catch (error) {
    console.error("Failed to load live backend data:", error);
    showStatus("Cannot connect to traffic backend. Check that FastAPI is running.", {
      isError: true,
      canRetry: true,
    });
  }
}

/* ---------- Map Controls ---------- */
function fillCitySelect() {
  citySelect.innerHTML = '<option value="">Jump to city...</option>';
  CITIES.forEach((city) => {
    const option = document.createElement("option");
    option.value = city.id;
    option.textContent = city.name;
    citySelect.appendChild(option);
  });
}

citySelect.addEventListener("change", () => {
  const city = CITIES.find((item) => item.id === citySelect.value);
  if (!city) return;
  stopFollow();
  map.flyTo(city.center, city.zoom, { duration: 1.0 });
});

signalSelect.addEventListener("change", () => {
  if (!signalSelect.value) return;
  stopFollow();
  flyToSignal(signalSelect.value);
});

resetBtn.addEventListener("click", () => {
  stopFollow();
  citySelect.value = "";
  signalSelect.value = "";
  map.closePopup();
  const coords = [...signalsById.values()].map((s) => [s.lat, s.lng]);
  if (coords.length >= 1) {
    map.flyToBounds(L.latLngBounds(coords), { padding: [80, 80], maxZoom: 16, duration: 0.8 });
  } else {
    map.flyTo(MAP_CONFIG.defaultCenter, MAP_CONFIG.defaultZoom, { duration: 0.8 });
  }
});

retryBtn.addEventListener("click", loadAll);

syncOverpassBtn?.addEventListener("click", async () => {
  const b = map.getBounds();
  syncOverpassBtn.disabled = true;
  try {
    const res = await syncOverpassSignals({
      south: b.getSouth(),
      west: b.getWest(),
      north: b.getNorth(),
      east: b.getEast(),
    });
    const snapshot = await fetchMapSnapshot();
    await applySnapshot(snapshot, false);
    showToast(`OSM Overpass: added ${res.added_count} signal(s) (${res.total_in_bounds} found in view).`);
  } catch (err) {
    showToast(`Overpass sync failed: ${err.message}`);
  } finally {
    syncOverpassBtn.disabled = false;
  }
});
refreshMapBtn?.addEventListener("click", () => {
  fetchMapSnapshot()
    .then((s) => {
      applySnapshot(s, false);
      showToast("Synchronized with backend.");
    })
    .catch(() => showToast("Failed to sync with backend."));
});

const TILE_PREF_KEY = "egytraffic.tileStyle.v2";
function applyTileStyle(style) {
  const isDark = style === "dark";
  mapEl.classList.toggle("map--dark", isDark);
  tilesBtn.setAttribute("aria-pressed", String(isDark));
  storageSet(TILE_PREF_KEY, style);
}

tilesBtn.addEventListener("click", () => {
  applyTileStyle(mapEl.classList.contains("map--dark") ? "standard" : "dark");
});

window.addEventListener("pagehide", () => {
  if (disconnectStream) disconnectStream();
});

setPanelOpen(window.innerWidth >= 1100);
setTab("monitor");
applyTileStyle(storageGet(TILE_PREF_KEY) || "standard");
fillCitySelect();
loadAll();

/* ---------- Traffic Monitor & Camera Assignment Helpers ---------- */
function populateMonitorDropdowns(explicitSignals = null) {
  if (monAllSignalsEl) {
    const allSigs = Array.isArray(explicitSignals) && explicitSignals.length
      ? explicitSignals
      : [...signalsById.values()];
    const existingKeys = [...monAllSignalsEl.options].map((o) => o.value).join(",");
    const nextKeys = allSigs.map((s) => String(s.id)).join(",");
    if (existingKeys !== nextKeys) {
      monAllSignalsEl.innerHTML = "";
      allSigs.forEach((sig) => {
        const inter = sig.intersection_id ? intersectionsById.get(sig.intersection_id) : null;
        const opt = document.createElement("option");
        opt.value = String(sig.id);
        const camTag =
          sig.assigned_camera_id
            ? ` [${sig.assigned_camera_id}]`
            : cameraAssignment && cameraAssignment.traffic_light_id === sig.id
            ? ` [${cameraAssignment.camera_id}]`
            : "";
        opt.textContent = sig.label
          ? `${sig.label} (SIG-${sig.id})${camTag}`
          : `${inter?.name || "Unassigned"} — ${sig.name} (SIG-${sig.id})${camTag}`;
        monAllSignalsEl.appendChild(opt);
      });
    }
    if (selectedMonitorSignalId != null && allSigs.some((s) => s.id === Number(selectedMonitorSignalId))) {
      monAllSignalsEl.value = String(selectedMonitorSignalId);
    } else if (allSigs.length) {
      selectedMonitorSignalId = allSigs[0].id;
      monAllSignalsEl.value = String(selectedMonitorSignalId);
    }
  }

  if (!monIntersectionEl || !monSignalEl) return;
  const intersections = [...intersectionsById.values()];
  const existingInterKeys = [...monIntersectionEl.options].map((o) => o.value).join(",");
  const nextInterKeys = intersections.map((i) => String(i.id)).join(",");
  if (existingInterKeys !== nextInterKeys) {
    monIntersectionEl.innerHTML = "";
    intersections.forEach((inter) => {
      const opt = document.createElement("option");
      opt.value = String(inter.id);
      opt.textContent = `${inter.name} (#${inter.id})`;
      monIntersectionEl.appendChild(opt);
    });
    if (selectedMonitorIntersectionId != null && intersectionsById.has(selectedMonitorIntersectionId)) {
      monIntersectionEl.value = String(selectedMonitorIntersectionId);
    } else if (intersections.length) {
      selectedMonitorIntersectionId = intersections[0].id;
      monIntersectionEl.value = String(selectedMonitorIntersectionId);
    }
    populateMonitorSignalDropdown();
  }
}

function populateMonitorSignalDropdown() {
  if (!monSignalEl) return;
  const inter = intersectionsById.get(Number(selectedMonitorIntersectionId));
  const lightIds = inter?.light_ids || [];
  monSignalEl.innerHTML = "";
  lightIds.forEach((lid) => {
    const sig = signalsById.get(lid);
    if (!sig) return;
    const opt = document.createElement("option");
    opt.value = String(sig.id);
    opt.textContent = `${sig.name} (SIG-${sig.id})`;
    monSignalEl.appendChild(opt);
  });

  if (selectedMonitorSignalId != null && lightIds.includes(Number(selectedMonitorSignalId))) {
    monSignalEl.value = String(selectedMonitorSignalId);
  } else if (lightIds.length) {
    selectedMonitorSignalId = lightIds[0];
    monSignalEl.value = String(selectedMonitorSignalId);
  }
}

function renderMonitorCameraMeta() {
  if (!monCamStatusEl || !monCamVersionEl) return;
  if (cameraAssignment) {
    monCamVersionEl.textContent = `v${cameraAssignment.assignment_version ?? 1}`;
  }
  const cam = currentMonitorDash?.camera;
  if (!cam || !cam.is_assigned) {
    monCamStatusEl.textContent = "No camera assigned to this signal.";
    if (monCamStreamPillEl) {
      monCamStreamPillEl.textContent = "No Camera";
      monCamStreamPillEl.className = "pill pill--muted";
    }
    if (monCamPreviewEl) {
      monCamPreviewEl.hidden = false;
      monCamPreviewEl.textContent = "No camera assigned to this signal.";
    }
    if (monCamImgEl) {
      monCamImgEl.hidden = true;
      monCamImgEl.removeAttribute("src");
    }
    monStreamCamId = null;
    return;
  }

  monCamStatusEl.textContent = `Camera ${cam.camera_id} (v${cam.assignment_version ?? 1}) • AI: ${aiStatusState.toUpperCase()}`;
  if (cam.stream_status === "streaming") {
    if (monCamStreamPillEl) {
      monCamStreamPillEl.textContent = "Streaming";
      monCamStreamPillEl.className = "pill pill--green";
    }
    if (monCamPreviewEl) monCamPreviewEl.hidden = true;
    if (monCamImgEl) {
      monCamImgEl.hidden = false;
      if (monStreamCamId !== cam.camera_id) {
        monStreamCamId = cam.camera_id;
        monCamImgEl.src = `${API_CONFIG.baseUrl}/traffic/cameras/${encodeURIComponent(
          cam.camera_id
        )}/stream?t=${Date.now()}`;
      }
    }
  } else {
    if (monCamStreamPillEl) {
      monCamStreamPillEl.textContent = cam.stream_status === "disconnected" ? "Disconnected" : "Waiting";
      monCamStreamPillEl.className = `pill ${cam.stream_status === "disconnected" ? "pill--red" : "pill--yellow"}`;
    }
    if (monCamPreviewEl) {
      monCamPreviewEl.hidden = false;
      monCamPreviewEl.textContent =
        cam.stream_status === "disconnected"
          ? `Camera ${cam.camera_id} disconnected.`
          : `Waiting for camera stream from ${cam.camera_id}...`;
    }
    if (monCamImgEl) {
      monCamImgEl.hidden = true;
      monCamImgEl.removeAttribute("src");
    }
    monStreamCamId = null;
  }
  renderVideoPanel();
}

function setVideoPanelOpen(open) {
  if (!videoPanelEl) return;
  videoPanelEl.hidden = !open;
  toolbarFullVideoBtn?.setAttribute("aria-pressed", String(open));
  if (open) {
    renderVideoPanel(true);
  } else if (videoPanelImgEl) {
    videoPanelImgEl.hidden = true;
    videoPanelImgEl.removeAttribute("src");
    videoPanelCamId = null;
  }
  // Let flex layout settle then tell Leaflet to recalculate its canvas size
  setTimeout(() => map.invalidateSize({ animate: false }), 60);
}

function renderVideoPanel(forceReconnect = false) {
  if (!videoPanelEl || videoPanelEl.hidden) return;
  const sig = signalsById.get(Number(selectedMonitorSignalId));
  const inter = sig?.intersection_id ? intersectionsById.get(sig.intersection_id) : null;
  const cam = currentMonitorDash?.camera;

  if (videoPanelSubEl) {
    videoPanelSubEl.textContent = sig
      ? `${inter?.name || "Intersection"} — ${sig.name} (SIG-${sig.id})`
      : "No signal selected";
  }

  if (!cam || !cam.is_assigned) {
    if (videoPanelTitleEl) videoPanelTitleEl.textContent = "Camera Live Video";
    if (videoPanelStatusEl) {
      videoPanelStatusEl.textContent = "No Camera";
      videoPanelStatusEl.className = "pill pill--muted";
    }
    if (videoPanelStateEl) videoPanelStateEl.hidden = false;
    if (videoPanelStateTextEl) {
      videoPanelStateTextEl.textContent = "No camera is assigned to this signal.";
    }
    if (videoPanelImgEl) {
      videoPanelImgEl.hidden = true;
      videoPanelImgEl.removeAttribute("src");
    }
    if (videoPanelMetaEl) videoPanelMetaEl.textContent = "Assign CAM-001 or select a signal with an active camera.";
    videoPanelCamId = null;
    return;
  }

  if (videoPanelTitleEl) {
    videoPanelTitleEl.textContent = `${cam.camera_name || cam.camera_id} (${cam.camera_id})`;
  }

  if (cam.stream_status === "streaming") {
    if (videoPanelStatusEl) {
      videoPanelStatusEl.textContent = "Streaming Live";
      videoPanelStatusEl.className = "pill pill--green";
    }
    if (videoPanelStateEl) videoPanelStateEl.hidden = true;
    if (videoPanelImgEl) {
      videoPanelImgEl.hidden = false;
      if (forceReconnect || videoPanelCamId !== cam.camera_id) {
        videoPanelCamId = cam.camera_id;
        videoPanelImgEl.src = `${API_CONFIG.baseUrl}/traffic/cameras/${encodeURIComponent(
          cam.camera_id
        )}/stream?t=${Date.now()}`;
      }
    }
    if (videoPanelMetaEl) {
      const ts = cam.last_frame_at
        ? new Date(
            cam.last_frame_at.endsWith("Z") ? cam.last_frame_at : `${cam.last_frame_at}Z`
          ).toLocaleTimeString()
        : "--";
      videoPanelMetaEl.textContent = `Frames: #${cam.frame_seq ?? 0} • Last frame: ${ts}`;
    }
  } else {
    const isDisc = cam.stream_status === "disconnected";
    if (videoPanelStatusEl) {
      videoPanelStatusEl.textContent = isDisc ? "Disconnected" : "Waiting";
      videoPanelStatusEl.className = `pill ${isDisc ? "pill--red" : "pill--yellow"}`;
    }
    if (videoPanelStateEl) videoPanelStateEl.hidden = false;
    if (videoPanelStateTextEl) {
      videoPanelStateTextEl.textContent = isDisc
        ? `Camera ${cam.camera_id} disconnected (no frames received recently).`
        : `Waiting for camera stream from ${cam.camera_id}...`;
    }
    if (videoPanelImgEl) {
      videoPanelImgEl.hidden = true;
      videoPanelImgEl.removeAttribute("src");
    }
    if (videoPanelMetaEl) {
      videoPanelMetaEl.textContent = isDisc
        ? "Check Python camera sender (send_camera_stream.py)."
        : "Stream ready; waiting for first frame.";
    }
    videoPanelCamId = null;
  }
}

videoPanelImgEl?.addEventListener("error", () => {
  if (!videoPanelEl || videoPanelEl.hidden) return;
  if (videoPanelStatusEl) {
    videoPanelStatusEl.textContent = "Stream Error";
    videoPanelStatusEl.className = "pill pill--red";
  }
  if (videoPanelStateEl) videoPanelStateEl.hidden = false;
  if (videoPanelStateTextEl) {
    videoPanelStateTextEl.textContent = "Camera stream interrupted. Click Reconnect to retry.";
  }
  videoPanelImgEl.hidden = true;
  videoPanelCamId = null;
});

fullVideoBtn?.addEventListener("click", () => {
  setVideoPanelOpen(true);
});

toolbarFullVideoBtn?.addEventListener("click", () => {
  setVideoPanelOpen(videoPanelEl ? videoPanelEl.hidden : true);
});

closeVideoPanelBtn?.addEventListener("click", () => {
  setVideoPanelOpen(false);
});

videoPanelReconnectBtn?.addEventListener("click", async () => {
  await refreshMonitorStats();
  renderVideoPanel(true);
});

function renderMonitorSignalState() {
  const sig = signalsById.get(Number(selectedMonitorSignalId));
  const inter = sig?.intersection_id ? intersectionsById.get(sig.intersection_id) : null;
  if (!sig) {
    if (monSigPillEl) {
      monSigPillEl.textContent = "UNKNOWN";
      monSigPillEl.className = "pill pill--muted";
    }
    return;
  }
  const state = normalizeState(sig.state);
  const rem = computeRemainingSeconds(sig);
  if (monSigPillEl) {
    const tone =
      sig.is_emergency
        ? "red"
        : state === "GREEN"
        ? "green"
        : state === "YELLOW"
        ? "yellow"
        : "red";
    monSigPillEl.className = `pill pill--${tone}`;
    monSigPillEl.textContent = sig.is_emergency ? "EMERGENCY PRIORITY" : state;
  }
  if (monSigNameEl) {
    monSigNameEl.textContent = `SIG-${sig.id} (${inter?.name || "-"})`;
  }
  if (monSigPhaseEl) {
    const dashSig =
      currentMonitorDash?.signal?.id === sig.id ? currentMonitorDash.signal : sig;
    monSigPhaseEl.textContent =
      dashSig.phase_mode_label ||
      (dashSig.control_mode === "emergency"
        ? "Emergency Active"
        : dashSig.control_mode === "pedestrian"
        ? "Pedestrian Priority"
        : "Normal Cycle");
  }
  if (monSigRemEl) {
    monSigRemEl.textContent = rem !== null ? `${rem}s` : "--";
  }
  if (monSigUpdatedEl) {
    monSigUpdatedEl.textContent = sig.updated_at
      ? new Date(sig.updated_at.endsWith("Z") ? sig.updated_at : `${sig.updated_at}Z`).toLocaleTimeString()
      : "--";
  }
  if (monSigLastPassEl) {
    const dashPass =
      currentMonitorDash?.signal?.id === sig.id && Array.isArray(currentMonitorDash.passages)
        ? currentMonitorDash.passages[0]
        : null;
    const lastPass = dashPass || (Array.isArray(sig.recent_passages) && sig.recent_passages[0]);
    monSigLastPassEl.textContent = lastPass
      ? `AMB-${lastPass.ambulance_id} (${new Date(
          lastPass.passed_at.endsWith("Z") ? lastPass.passed_at : `${lastPass.passed_at}Z`
        ).toLocaleTimeString()})`
      : "None";
  }
}

function renderMonitorPanel() {
  const monScrollEl = document.getElementById("panel-monitor");
  const prevMonScroll = monScrollEl ? monScrollEl.scrollTop : 0;
  renderMonitorCameraMeta();
  renderMonitorSignalState();

  const live = currentTrafficStats?.live_counts || {};
  const cum = currentTrafficStats?.cumulative_counts || {};
  const fmt = (v) => (v === null || v === undefined ? "—" : String(v));
  const fmtCum = (v) => (v === null || v === undefined ? "—" : String(v));

  ["persons", "cars", "motorcycles", "buses", "trucks", "ambulances"].forEach((k) => {
    const liveEl = document.getElementById(`live-${k}`);
    let liveVal = live[k];
    if (k === "ambulances" && (liveVal === null || liveVal === undefined)) {
      const detCount = currentTrafficStats?.detected_ambulances_count;
      if (typeof detCount === "number" && detCount > 0) {
        liveVal = detCount;
      }
    }
    if (liveEl) liveEl.textContent = fmt(liveVal);
    const cumEl = document.getElementById(`cum-${k}`);
    if (cumEl) cumEl.textContent = fmtCum(cum[k]);
  });

  const passEl = document.getElementById("cum-passages");
  if (passEl) {
    passEl.textContent = String(currentTrafficStats?.confirmed_ambulance_passages ?? 0);
  }

  const recent = currentTrafficStats?.recent_events || [];
  if (monSourceBadgeEl) {
    if (!recent.length) {
      monSourceBadgeEl.textContent = "Waiting AI";
      monSourceBadgeEl.className = "pill pill--muted";
    } else {
      const isSim = Boolean(recent[0].is_simulated || recent[0].source === "simulated");
      monSourceBadgeEl.textContent = isSim ? "Simulated" : "Real AI";
      monSourceBadgeEl.className = `pill ${isSim ? "pill--yellow" : "pill--green"}`;
    }
  }
  if (monCountingNoteEl) {
    const mode = currentTrafficStats?.counting_mode || "frame_detection";
    monCountingNoteEl.textContent =
      mode === "line_crossing" || mode === "track_id" ? "Unique crossings" : "Frame detections";
  }

  if (monRecentEventsEl) {
    const prevEvScroll = monRecentEventsEl.scrollTop;
    if (!recent.length) {
      monRecentEventsEl.innerHTML =
        '<li class="mon-meta">No traffic statistics received for this signal yet.</li>';
    } else {
      monRecentEventsEl.innerHTML = recent
        .slice(0, 8)
        .map((ev) => {
          const ts = new Date(
            ev.event_timestamp.endsWith("Z") ? ev.event_timestamp : `${ev.event_timestamp}Z`
          ).toLocaleTimeString();
          const summary = [
            ev.cars != null ? `${ev.cars} cars` : null,
            ev.persons != null ? `${ev.persons} ppl` : null,
            ev.motorcycles != null ? `${ev.motorcycles} moto` : null,
            ev.buses != null ? `${ev.buses} bus` : null,
            ev.trucks != null ? `${ev.trucks} trk` : null,
            ev.ambulances != null && ev.ambulances > 0 ? `${ev.ambulances} amb` : null,
          ]
            .filter(Boolean)
            .join(", ");
          const tag = ev.is_simulated ? "[SIM]" : "[AI]";
          return `<li><span>${escapeHtml(ts)} ${escapeHtml(tag)}</span><strong>${escapeHtml(
            summary || "0 objects"
          )}</strong></li>`;
        })
        .join("");
    }
    monRecentEventsEl.scrollTop = prevEvScroll;
  }
  if (monScrollEl) monScrollEl.scrollTop = prevMonScroll;
}

function scheduleMonitorRefresh() {
  if (monitorRefreshTimer) clearTimeout(monitorRefreshTimer);
  monitorRefreshTimer = setTimeout(() => {
    monitorRefreshTimer = null;
    refreshMonitorStats();
  }, 180);
}

async function refreshMonitorStats() {
  if (!selectedMonitorSignalId) return;
  if (monitorRefreshInFlight) {
    monitorRefreshQueued = true;
    return;
  }
  monitorRefreshInFlight = true;
  const reqId = Number(selectedMonitorSignalId);
  try {
    const dash = await fetchSignalDashboard(reqId, {
      period: monPeriodEl?.value || "today",
    });
    if (Number(selectedMonitorSignalId) !== reqId) return;
    currentMonitorDash = dash;
    currentTrafficStats = dash.traffic_stats;
    renderMonitorPanel();
  } catch (err) {
    console.warn("Failed fetching signal dashboard:", err);
  } finally {
    monitorRefreshInFlight = false;
    if (monitorRefreshQueued) {
      monitorRefreshQueued = false;
      refreshMonitorStats();
    }
  }
}

monAllSignalsEl?.addEventListener("change", () => {
  selectedMonitorSignalId = Number(monAllSignalsEl.value);
  if (selectedMonitorSignalId) {
    flyToSignal(selectedMonitorSignalId);
    refreshMonitorStats();
  }
});

monIntersectionEl?.addEventListener("change", () => {
  selectedMonitorIntersectionId = Number(monIntersectionEl.value);
  populateMonitorSignalDropdown();
});

monSignalEl?.addEventListener("change", () => {
  // Admin assignment selector only; does not alter monitoring selection until saved
});

monPeriodEl?.addEventListener("change", refreshMonitorStats);

monAssignBtn?.addEventListener("click", async () => {
  const targetInterId = Number(monIntersectionEl?.value || selectedMonitorIntersectionId);
  const targetSigId = Number(monSignalEl?.value || selectedMonitorSignalId);
  if (!targetInterId || !targetSigId) return;
  monAssignBtn.disabled = true;
  try {
    cameraAssignment = await updateCameraAssignment("CAM-001", {
      intersection_id: targetInterId,
      traffic_light_id: targetSigId,
    });
    populateMonitorDropdowns();
    renderMonitorCameraMeta();
    await refreshMonitorStats();
    showToast(`CAM-001 assigned to SIG-${targetSigId}`);
  } catch (err) {
    showToast(`Assignment failed: ${err.message}`);
  } finally {
    monAssignBtn.disabled = false;
  }
});
