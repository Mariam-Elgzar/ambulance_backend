// ==========================================================================
// Real-time Backend Data Service (REST + SSE).
// No mock data or client-side simulators: the backend is the single source of truth.
// ==========================================================================

import { API_CONFIG } from "./config.js";
import { getSession } from "./authService.js";
import { getRoadGeometry, resetRoadService } from "./roadService.js";

const roadPoints = new Map();
let serverTimeOffsetMs = 0;

function authHeaders(extra = {}) {
  const session = getSession();
  const headers = { ...extra };
  if (session?.token) {
    headers.Authorization = `Bearer ${session.token}`;
  }
  return headers;
}

async function fetchJson(path, options = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), API_CONFIG.timeoutMs);
  try {
    const response = await fetch(`${API_CONFIG.baseUrl}${path}`, {
      ...options,
      headers: authHeaders(options.headers || {}),
      signal: controller.signal,
    });
    if (!response.ok) {
      const errData = await response.json().catch(() => null);
      throw new Error(errData?.detail || `HTTP ${response.status}`);
    }
    return await response.json();
  } catch (error) {
    if (error.name === "AbortError") {
      throw new Error("Backend request timed out. Check that FastAPI is running.");
    }
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

export function getServerNowMs() {
  return Date.now() + serverTimeOffsetMs;
}

function syncServerClock(serverTimeIso) {
  if (!serverTimeIso) return;
  const parsed = Date.parse(serverTimeIso.endsWith("Z") ? serverTimeIso : `${serverTimeIso}Z`);
  if (Number.isFinite(parsed)) {
    serverTimeOffsetMs = parsed - Date.now();
  }
}

export async function fetchMapSnapshot() {
  const data = await fetchJson("/traffic/map");
  syncServerClock(data.server_time);
  return data;
}

export async function getEvents() {
  return await fetchJson("/traffic/events?limit=50");
}

export async function getPassageStats() {
  return await fetchJson("/traffic/passages");
}

export function getRoadPoints(id) {
  return roadPoints.get(id) ?? null;
}

/**
 * Loads street geometry ONLY for real backend roads that provide coordinates/waypoints.
 */
export async function loadRoadNetwork({ roads = [], onCorridor } = {}) {
  resetRoadService();
  roadPoints.clear();

  for (const road of roads) {
    let coords = null;
    if (Array.isArray(road.waypoints) && road.waypoints.length >= 2) {
      coords = road.waypoints;
    } else if (
      road.start_lat != null &&
      road.start_lng != null &&
      road.end_lat != null &&
      road.end_lng != null
    ) {
      coords = [
        [road.start_lat, road.start_lng],
        [road.end_lat, road.end_lng],
      ];
    }

    if (!coords) continue;

    try {
      const result = await getRoadGeometry(`ROAD-${road.id}`, coords);
      roadPoints.set(road.id, result.points);
      onCorridor?.(road, result.points, result.source);
    } catch (error) {
      console.warn(`Road ${road.id} geometry skipped:`, error.message);
      roadPoints.set(road.id, coords);
      onCorridor?.(road, coords, "fallback");
    }
  }
}

export async function updateAmbulanceStatus(ambulanceId, status) {
  return await fetchJson(`/traffic/ambulances/${ambulanceId}/status`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ status }),
  });
}

export async function syncOverpassSignals(bounds) {
  return await fetchJson("/traffic/lights/sync-overpass", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(bounds),
  });
}

export async function fetchAllSignals() {
  return await fetchJson("/traffic/signals");
}

export async function fetchSignalDashboard(
  signalId,
  { period = "today", source = "all", sessionId = null } = {}
) {
  const params = new URLSearchParams({ period, source });
  if (sessionId) params.set("session_id", String(sessionId));
  return await fetchJson(`/traffic/signals/${signalId}/dashboard?${params.toString()}`);
}

export async function fetchTrafficStats({
  trafficLightId = null,
  intersectionId = null,
  cameraId = "CAM-001",
  period = "today",
  source = "all",
} = {}) {
  const params = new URLSearchParams({ camera_id: cameraId, period, source });
  if (trafficLightId != null) params.set("traffic_light_id", String(trafficLightId));
  if (intersectionId != null) params.set("intersection_id", String(intersectionId));
  return await fetchJson(`/traffic/stats?${params.toString()}`);
}

export async function fetchCameraAssignment(cameraId = "CAM-001") {
  return await fetchJson(`/traffic/cameras/${encodeURIComponent(cameraId)}/assignment`);
}

export async function updateCameraAssignment(
  cameraId = "CAM-001",
  { intersection_id, traffic_light_id, notes = null } = {}
) {
  return await fetchJson(`/traffic/cameras/${encodeURIComponent(cameraId)}/assignment`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ intersection_id, traffic_light_id, notes }),
  });
}

/**
 * Connects to backend SSE stream (/traffic/stream) with automatic reconnection
 * and stale-connection recovery.
 */
export function connectTrafficStream(handlers = {}) {
  let source = null;
  let closed = false;
  let reconnectAttempts = 0;
  let reconnectTimer = null;
  let staleTimer = null;

  const resetStaleWatchdog = () => {
    clearTimeout(staleTimer);
    if (closed) return;
    staleTimer = setTimeout(() => {
      if (closed) return;
      handlers.onConnectionChange?.("reconnecting");
      reconnect();
    }, API_CONFIG.sseStaleMs);
  };

  const cleanupSource = () => {
    clearTimeout(staleTimer);
    if (source) {
      source.close();
      source = null;
    }
  };

  const scheduleReconnect = () => {
    if (closed) return;
    cleanupSource();
    handlers.onConnectionChange?.("reconnecting");
    const delay = Math.min(
      API_CONFIG.sseReconnectBaseMs * Math.pow(1.6, reconnectAttempts),
      API_CONFIG.sseReconnectMaxMs
    );
    reconnectAttempts += 1;
    clearTimeout(reconnectTimer);
    reconnectTimer = setTimeout(open, delay);
  };

  const reconnect = () => {
    cleanupSource();
    open();
  };

  const open = () => {
    if (closed) return;
    cleanupSource();

    source = new EventSource(`${API_CONFIG.baseUrl}/traffic/stream`);

    source.onopen = () => {
      reconnectAttempts = 0;
      handlers.onConnectionChange?.("connected");
      resetStaleWatchdog();
    };

    source.addEventListener("heartbeat", () => {
      resetStaleWatchdog();
    });

    source.onmessage = (msg) => {
      resetStaleWatchdog();
      if (!msg.data) return;
      let payload;
      try {
        payload = JSON.parse(msg.data);
      } catch {
        return;
      }

      if (payload.server_time) {
        syncServerClock(payload.server_time);
      } else if (payload.published_at) {
        syncServerClock(payload.published_at);
      }

      switch (payload.type) {
        case "snapshot":
          handlers.onSnapshot?.(payload);
          break;
        case "light_state_changed":
        case "signal_state_changed":
          handlers.onSignalChanged?.(payload);
          break;
        case "ambulance_event":
        case "ambulance_detected":
        case "ambulance_updated":
        case "ambulance_location_updated":
          handlers.onAmbulanceEvent?.(payload);
          break;
        case "traffic_statistics_updated":
          handlers.onTrafficStats?.(payload);
          break;
        case "camera_assignment_changed":
          handlers.onCameraAssignmentChanged?.(payload);
          break;
        case "camera_stream_status":
          handlers.onCameraStreamStatus?.(payload);
          break;
        case "monitoring_session_started":
        case "monitoring_session_completed":
          handlers.onSessionChanged?.(payload);
          break;
        case "emergency_operation_started":
        case "emergency_operation_updated":
        case "emergency_operation_completed":
        case "emergency_operation_expired":
        case "emergency_operation_cancelled":
        case "ambulance_entered_intersection":
        case "emergency_green_activated":
          handlers.onOperationUpdated?.(payload);
          break;
        case "road_congestion_updated":
          handlers.onRoadUpdated?.(payload);
          break;
        case "pedestrian_phase_changed":
        case "pedestrian_observation":
          handlers.onPedestrianUpdated?.(payload);
          break;
        case "ambulance_passage_recorded":
          handlers.onPassageRecorded?.(payload);
          break;
        case "ai_connection_status":
          handlers.onAiStatus?.(payload);
          break;
        default:
          break;
      }
    };

    source.onerror = () => {
      if (closed) return;
      scheduleReconnect();
    };
  };

  open();

  return () => {
    closed = true;
    clearTimeout(reconnectTimer);
    cleanupSource();
  };
}
