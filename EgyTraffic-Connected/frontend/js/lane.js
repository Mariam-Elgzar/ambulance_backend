// ==========================================================================
// Lane helpers. Every main road has TWO carriageways: one for each direction.
// Cars, the colored traffic lines and the ambulance all use the same lane
// offset, so each car drives inside its own lane on the right-hand side.
// ==========================================================================

const clamp = (value, min, max) => Math.min(max, Math.max(min, value));

/** Length of a decorative car in screen pixels at this zoom. */
export function carLengthPx(zoom) {
  return clamp(40 * 2 ** ((zoom - 16) * 0.55), 24, 72);
}

/** Distance (px) from the road's center line to the middle of each lane. */
export function laneOffsetPx(zoom) {
  return carLengthPx(zoom) * 0.5 * 0.62 + 1;
}

/**
 * Moves a line sideways by `px` screen pixels (positive = to the right of the
 * direction of travel). Returns new [lat, lng] points.
 */
export function offsetLatLngs(map, latlngs, px, zoom) {
  if (latlngs.length < 2 || px === 0) return latlngs;

  const projected = latlngs.map((point) => map.project(point, zoom));
  return projected.map((p, i) => {
    const a = projected[Math.max(0, i - 1)];
    const b = projected[Math.min(projected.length - 1, i + 1)];
    let tx = b.x - a.x;
    let ty = b.y - a.y;
    const length = Math.hypot(tx, ty) || 1;
    tx /= length;
    ty /= length;
    // Right-hand normal on a screen whose y axis points down.
    const moved = L.point(p.x - ty * px, p.y + tx * px);
    const result = map.unproject(moved, zoom);
    return [result.lat, result.lng];
  });
}

/** One point moved to the right of `headingDeg` (0 = north, clockwise). */
export function shiftRight(map, latlng, headingDeg, px, zoom) {
  const h = (headingDeg * Math.PI) / 180;
  const p = map.project(latlng, zoom);
  const moved = L.point(p.x + Math.cos(h) * px, p.y + Math.sin(h) * px);
  const result = map.unproject(moved, zoom);
  return [result.lat, result.lng];
}
