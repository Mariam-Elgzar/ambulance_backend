// ==========================================================================
// Developer tool: record a route by clicking along a road on the map.
// "Copy route" puts a JSON array of [lat, lng] points on the clipboard, ready
// to paste into `waypoints` in mockVehicles.js.
// ==========================================================================

import { distanceMeters } from "./geo.js";

/**
 * @param {L.Map} map
 * @param {{ notify: (message: string) => void, onChange: (active: boolean) => void }} options
 */
export function createRouteRecorder(map, { notify, onChange }) {
  const container = map.getContainer();
  const points = [];
  const dotLayer = L.layerGroup();
  let line = null;
  let active = false;

  const bar = document.createElement("div");
  bar.className = "route-recorder map-panel";
  bar.hidden = true;
  bar.innerHTML = `
    <span class="route-recorder__text" data-role="text"></span>
    <button class="btn btn--sm" type="button" data-action="undo">Undo</button>
    <button class="btn btn--sm" type="button" data-action="clear">Clear</button>
    <button class="btn btn--sm btn--primary" type="button" data-action="copy">Copy route</button>
    <button class="btn btn--sm" type="button" data-action="done">Done</button>`;
  container.parentElement.appendChild(bar);
  const textEl = bar.querySelector("[data-role='text']");

  function refresh() {
    line?.setLatLngs(points);
    dotLayer.clearLayers();
    points.forEach((point) => {
      L.circleMarker(point, {
        radius: 4,
        color: "#0b1220",
        weight: 1,
        fillColor: "#22d3ee",
        fillOpacity: 1,
        interactive: false,
      }).addTo(dotLayer);
    });

    let length = 0;
    for (let i = 1; i < points.length; i += 1) length += distanceMeters(points[i - 1], points[i]);
    textEl.textContent = `Recording: ${points.length} points, ${(length / 1000).toFixed(2)} km. Click along the road.`;
  }

  function onMapClick(event) {
    points.push([Number(event.latlng.lat.toFixed(5)), Number(event.latlng.lng.toFixed(5))]);
    refresh();
  }

  async function copy() {
    if (points.length === 0) {
      notify("Nothing to copy yet. Click on the map to add points.");
      return;
    }
    const text = JSON.stringify(points);
    try {
      await navigator.clipboard.writeText(text);
      notify(`Copied ${points.length} points to the clipboard`);
    } catch {
      console.log(text);
      notify("Could not access the clipboard. The route was printed in the Console.");
    }
  }

  function start() {
    if (active) return;
    active = true;
    points.length = 0;
    line = L.polyline([], { color: "#22d3ee", weight: 4, interactive: false }).addTo(map);
    dotLayer.addTo(map);
    map.on("click", onMapClick);
    container.classList.add("map--recording");
    bar.hidden = false;
    refresh();
    onChange(true);
  }

  function stop() {
    if (!active) return;
    active = false;
    map.off("click", onMapClick);
    if (line) map.removeLayer(line);
    line = null;
    map.removeLayer(dotLayer);
    dotLayer.clearLayers();
    points.length = 0;
    container.classList.remove("map--recording");
    bar.hidden = true;
    onChange(false);
  }

  bar.addEventListener("click", (event) => {
    const action = event.target.closest("[data-action]")?.dataset.action;
    if (action === "undo") {
      points.pop();
      refresh();
    } else if (action === "clear") {
      points.length = 0;
      refresh();
    } else if (action === "copy") {
      copy();
    } else if (action === "done") {
      stop();
    }
  });

  return {
    toggle: () => (active ? stop() : start()),
    isActive: () => active,
  };
}