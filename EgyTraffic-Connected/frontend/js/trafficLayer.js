// ==========================================================================
// Traffic layer: draws real backend roads colored strictly by backend traffic state:
// low -> green, medium -> yellow, high -> orange, standstill -> red, unknown -> gray.
// ==========================================================================

import { TRAFFIC as T } from "./config.js";
import { escapeHtml, formatTime } from "./utils.js";

export function weightForZoom(zoom) {
  if (zoom >= 18) return 11;
  if (zoom >= 16) return 8;
  if (zoom >= 14) return 6;
  return 4;
}

export function roadColorFor(road) {
  if (!road || road.is_stale) return T.colorsByLevel.unknown;
  return T.colorsByLevel[road.congestion] || T.colorsByLevel.unknown;
}

function buildRoadPopup(road) {
  const countText =
    road.vehicle_count !== null && road.vehicle_count !== undefined
      ? `${road.vehicle_count} vehicles`
      : "Unavailable";
  const speedText =
    road.average_speed_kmh !== null && road.average_speed_kmh !== undefined
      ? `${Math.round(road.average_speed_kmh)} km/h`
      : "Unavailable";
  const statusLabel = road.is_stale
    ? "Stale / Unknown"
    : road.is_standstill
    ? "Standstill (Stopped)"
    : String(road.congestion || "unknown").toUpperCase();

  return `
    <h3 class="popup__title">${escapeHtml(road.name)}</h3>
    <p class="popup__location">Road #${escapeHtml(road.id)}</p>
    <dl class="popup__rows">
      <dt>Condition</dt><dd>${escapeHtml(statusLabel)}</dd>
      <dt>Vehicle count</dt><dd>${escapeHtml(countText)}</dd>
      <dt>Avg speed</dt><dd>${escapeHtml(speedText)}</dd>
      <dt>Last observation</dt><dd>${escapeHtml(formatTime(road.last_observation_at || road.updated_at))}</dd>
    </dl>`;
}

export function createTrafficLayer(map) {
  const linePane = map.createPane("traffic");
  linePane.style.zIndex = 350;

  const lineGroup = L.layerGroup().addTo(map);
  const entries = new Map(); // roadId -> { road, line }
  let weight = weightForZoom(map.getZoom());

  function addRoad(road, points) {
    if (!points || points.length < 2) return;
    const existing = entries.get(road.id);
    if (existing) {
      lineGroup.removeLayer(existing.line);
    }

    const line = L.polyline(points, {
      color: roadColorFor(road),
      weight,
      opacity: 0.9,
      lineCap: "round",
      lineJoin: "round",
      pane: "traffic",
    });
    line.bindPopup(() => buildRoadPopup(entries.get(road.id)?.road ?? road));
    line.addTo(lineGroup);
    entries.set(road.id, { road, line });
  }

  function updateRoad(road) {
    const entry = entries.get(road.id);
    if (!entry) return;
    entry.road = { ...entry.road, ...road };
    entry.line.setStyle({ color: roadColorFor(entry.road) });
    if (entry.line.isPopupOpen()) {
      entry.line.getPopup().setContent(buildRoadPopup(entry.road));
    }
  }

  function clear() {
    lineGroup.clearLayers();
    entries.clear();
  }

  map.on("zoomend", () => {
    weight = weightForZoom(map.getZoom());
    entries.forEach((entry) => entry.line.setStyle({ weight }));
  });

  return { addRoad, updateRoad, clear };
}
