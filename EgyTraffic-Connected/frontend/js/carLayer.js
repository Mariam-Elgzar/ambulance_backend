// ==========================================================================
// Car layer: decorative cars driving along the roads (canvas based, so it
// stays smooth with many cars). Cars are drawn from small top-down SVG car
// images (blue, red, purple ...), keep to the right side of the road, drive in
// both directions, slow down on congested chunks, and keep a safe gap to the
// car in front so they do not overlap.
// These cars are decoration only - they do not represent real vehicles.
// ==========================================================================

import { TRAFFIC as T } from "./config.js";
import { pointAtDistance } from "./geo.js";
import { carLengthPx, laneOffsetPx } from "./lane.js";

// Body colors. Blue, red and purple appear most often.
const CAR_COLORS = [
  "#2563eb",
  "#dc2626",
  "#7c3aed",
  "#2563eb",
  "#dc2626",
  "#7c3aed",
  "#0891b2",
  "#e2e8f0",
  "#64748b",
];

const clamp = (value, min, max) => Math.min(max, Math.max(min, value));

/** Top-down car pointing up (north). viewBox 40 x 80. */
function carSvg(color) {
  return `
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 80" width="80" height="160">
  <ellipse cx="20" cy="42" rx="19" ry="38" fill="rgba(0,0,0,.22)"/>
  <rect x="2" y="14" width="5" height="14" rx="2.2" fill="#0f172a"/>
  <rect x="33" y="14" width="5" height="14" rx="2.2" fill="#0f172a"/>
  <rect x="2" y="52" width="5" height="14" rx="2.2" fill="#0f172a"/>
  <rect x="33" y="52" width="5" height="14" rx="2.2" fill="#0f172a"/>
  <path d="M10 4h20c4 0 7 3 7.5 8l1 52c.3 6-3 11-8 11H9.5c-5 0-8.300-5-8-11l1-52C3 7 6 4 10 4Z"
        fill="${color}" stroke="rgba(15,23,42,.55)" stroke-width="1.6"/>
  <path d="M10 5.500h20c2.500 0 4.500 1.500 5.500 4.200C30 8 10 8 4.500 9.700 5.500 7 7.500 5.500 10 5.500Z" fill="rgba(255,255,255,.28)"/>
  <path d="M8.500 22c1.500-3.500 5-5 11.500-5s10 1.500 11.500 5l1.200 9H7.300l1.200-9Z" fill="#1e293b" stroke="rgba(255,255,255,.35)" stroke-width="1"/>
  <rect x="8" y="33" width="24" height="19" rx="3.500" fill="${color}" stroke="rgba(15,23,42,.35)" stroke-width="1"/>
  <rect x="8" y="33" width="24" height="19" rx="3.500" fill="rgba(255,255,255,.14)"/>
  <path d="M9 56h22l-1.500 8c-.3 1.500-1.500 2.500-3 2.500H13.500c-1.500 0-2.700-1-3-2.500L9 56Z" fill="#1e293b" stroke="rgba(255,255,255,.3)" stroke-width="1"/>
  <rect x="6" y="5" width="6" height="3" rx="1.500" fill="#fde68a"/>
  <rect x="28" y="5" width="6" height="3" rx="1.500" fill="#fde68a"/>
  <rect x="5.500" y="73" width="7" height="3" rx="1.500" fill="#ef4444"/>
  <rect x="27.500" y="73" width="7" height="3" rx="1.500" fill="#ef4444"/>
  <rect x="0" y="27" width="4" height="5" rx="1.500" fill="${color}" stroke="rgba(15,23,42,.5)" stroke-width="1"/>
  <rect x="36" y="27" width="4" height="5" rx="1.500" fill="${color}" stroke="rgba(15,23,42,.5)" stroke-width="1"/>
</svg>`;
}

// One image per color, created once.
const carImages = new Map();
CAR_COLORS.forEach((color) => {
  if (carImages.has(color)) return;
  const image = new Image();
  image.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(carSvg(color))}`;
  carImages.set(color, image);
});

export function createCarLayer(map) {
  const pane = map.createPane("cars");
  pane.style.zIndex = 450;
  pane.style.pointerEvents = "none";

  const canvas = L.DomUtil.create("canvas", "car-canvas", pane);
  const ctx = canvas.getContext("2d");
  const cars = [];
  let signalPoints = []; // [lat, lng] of the traffic signals: cars fade out around them
  let rafId = null;
  let lastTime = performance.now();

  function resize() {
    const size = map.getSize();
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(size.x * dpr);
    canvas.height = Math.round(size.y * dpr);
    canvas.style.width = `${size.x}px`;
    canvas.style.height = `${size.y}px`;
  }

  function addCorridor(corridor) {
    const total = corridor.path.total;
    if (total < 50) return;

    const count = clamp(
      Math.round((total / 1000) * T.carsPerKm),
      T.minCarsPerRoad,
      T.maxCarsPerRoad,
    );

    // Evenly spread starting points (+ a little jitter) so cars never start on top of each other.
    const slot = total / count;
    for (let i = 0; i < count; i += 1) {
      cars.push({
        corridor,
        s: (i + 0.25 + Math.random() * 0.5) * slot,
        dir: i % 2 === 0 ? 1 : -1,
        speed: 8 + Math.random() * 6, // m/s, before the demo time scale
        color: CAR_COLORS[Math.floor(Math.random() * CAR_COLORS.length)],
      });
    }
  }

  function clear() {
    cars.length = 0;
  }

  function setSignals(signals) {
    signalPoints = signals.map((signal) => [signal.lat, signal.lng]);
  }

  function step(dt) {
    cars.forEach((car) => {
      const { corridor } = car;
      const total = corridor.path.total;

      const index = Math.min(corridor.levels.length - 1, Math.floor(car.s / T.chunkM));
      const lanes = corridor.levelsByDir?.[car.dir] ?? corridor.levels;
      const level = lanes[index] ?? 0;
      const speed = car.speed * T.carSpeedFactor[level] * T.carTimeScale;

      // Gap to the nearest car in front (same road, same direction).
      let gap = Infinity;
      cars.forEach((other) => {
        if (other === car || other.corridor !== corridor || other.dir !== car.dir) return;
        const ahead = (other.s - car.s) * car.dir;
        if (ahead > 0 && ahead < gap) gap = ahead;
      });

      let move = speed * dt;
      if (gap < T.carGapM * 1.6) move *= clamp((gap - T.carGapM) / (T.carGapM * 0.6), 0, 1);

      car.s += car.dir * move;
      if (car.s > total) car.s -= total;
      else if (car.s < 0) car.s += total;
    });
  }

  function draw() {
    const size = map.getSize();
    const zoom = map.getZoom();
    const k = canvas.width / size.x;

    L.DomUtil.setPosition(canvas, map.containerPointToLayerPoint([0, 0]));
    ctx.setTransform(k, 0, 0, k, 0, 0);
    ctx.clearRect(0, 0, size.x, size.y);

    if (zoom < T.carMinZoom) return;

    const length = carLengthPx(zoom);
    const width = length * 0.5;
    const lane = laneOffsetPx(zoom); // each direction has its own lane
    const topLeft = map.getPixelBounds().min;
    const signalPixels = signalPoints.map((point) => map.project(point, zoom).subtract(topLeft));

    cars.forEach((car) => {
      const image = carImages.get(car.color);
      if (!image || !image.complete) return;

      const position = pointAtDistance(car.corridor.path, car.s);
      const pixel = map.project([position.lat, position.lng], zoom).subtract(topLeft);

      const heading = car.dir === 1 ? position.heading : position.heading + 180;
      const angle = ((heading - 90) * Math.PI) / 180;

      // Keep to the right side of the direction of travel.
      const x = pixel.x + Math.cos(angle + Math.PI / 2) * lane;
      const y = pixel.y + Math.sin(angle + Math.PI / 2) * lane;
      if (x < -40 || y < -40 || x > size.x + 40 || y > size.y + 40) return;

      const total = car.corridor.path.total;
      // Fade out near a traffic light so cars never sit on top of it.
      let nearSignal = 1;
      signalPixels.forEach((signal) => {
        const d = Math.hypot(signal.x - x, signal.y - y);
        nearSignal = Math.min(nearSignal, clamp((d - 20) / 22, 0, 1));
      });

      ctx.globalAlpha = clamp(Math.min(car.s, total - car.s) / 80, 0, 1) * nearSignal;
      if (ctx.globalAlpha <= 0.02) return;

      ctx.save();
      ctx.translate(x, y);
      ctx.rotate(angle + Math.PI / 2); // the image points up, the angle points along +x
      ctx.drawImage(image, -width / 2, -length / 2, width, length);
      ctx.restore();
    });

    ctx.globalAlpha = 1;
  }

  function frame(now) {
    rafId = requestAnimationFrame(frame);
    const dt = Math.min((now - lastTime) / 1000, 0.1);
    lastTime = now;
    step(dt);
    draw();
  }

  // The canvas can not follow the zoom animation, so hide it while zooming.
  map.on("zoomstart", () => {
    canvas.style.visibility = "hidden";
  });
  map.on("zoomend", () => {
    canvas.style.visibility = "visible";
  });
  map.on("resize", resize);

  resize();
  rafId = requestAnimationFrame(frame);

  function destroy() {
    if (rafId) cancelAnimationFrame(rafId);
    rafId = null;
  }

  return { addCorridor, clear, setSignals, destroy };
}
