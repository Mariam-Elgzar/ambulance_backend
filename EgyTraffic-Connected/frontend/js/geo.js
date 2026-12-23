// ==========================================================================
// Small geographic helpers (distance, bearing, moving along a polyline).
// Points are always [lat, lng] arrays.
// ==========================================================================

const EARTH_RADIUS_M = 6371000;
const toRad = (deg) => (deg * Math.PI) / 180;
const toDeg = (rad) => (rad * 180) / Math.PI;

/** Great-circle distance between two [lat, lng] points, in meters. */
export function distanceMeters(a, b) {
  const dLat = toRad(b[0] - a[0]);
  const dLng = toRad(b[1] - a[1]);
  const h =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(a[0])) * Math.cos(toRad(b[0])) * Math.sin(dLng / 2) ** 2;
  return 2 * EARTH_RADIUS_M * Math.asin(Math.min(1, Math.sqrt(h)));
}

/** Initial bearing from a to b in degrees (0 = north, 90 = east). */
export function bearingDegrees(a, b) {
  const lat1 = toRad(a[0]);
  const lat2 = toRad(b[0]);
  const dLng = toRad(b[1] - a[1]);
  const y = Math.sin(dLng) * Math.cos(lat2);
  const x = Math.cos(lat1) * Math.sin(lat2) - Math.sin(lat1) * Math.cos(lat2) * Math.cos(dLng);
  return (toDeg(Math.atan2(y, x)) + 360) % 360;
}

const COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"];

/** 0-360 degrees -> "N", "NE", "E", ... */
export function compassDirection(degrees) {
  return COMPASS[Math.round((((degrees % 360) + 360) % 360) / 45) % 8];
}

/** Pre-computes cumulative distances so positions can be found quickly. */
export function buildPath(points) {
  const cumulative = [0];
  for (let i = 1; i < points.length; i += 1) {
    cumulative.push(cumulative[i - 1] + distanceMeters(points[i - 1], points[i]));
  }
  return { points, cumulative, total: cumulative[cumulative.length - 1] };
}

/**
 * Position after travelling `distance` meters along a path.
 * Returns { lat, lng, heading, nextIndex } where nextIndex is the index of
 * the next waypoint the traveller is heading to.
 */
export function pointAtDistance(path, distance) {
  const { points, cumulative, total } = path;

  if (points.length < 2) {
    return { lat: points[0][0], lng: points[0][1], heading: 0, nextIndex: 0 };
  }

  const d = Math.min(Math.max(distance, 0), total);

  // Binary search: largest i with cumulative[i] <= d (and i <= length - 2).
  let lo = 0;
  let hi = points.length - 2;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (cumulative[mid] <= d) lo = mid;
    else hi = mid - 1;
  }

  const segmentLength = cumulative[lo + 1] - cumulative[lo];
  const t = segmentLength > 0 ? (d - cumulative[lo]) / segmentLength : 0;
  const a = points[lo];
  const b = points[lo + 1];

  return {
    lat: a[0] + (b[0] - a[0]) * t,
    lng: a[1] + (b[1] - a[1]) * t,
    heading: bearingDegrees(a, b),
    nextIndex: lo + 1,
  };
}

/** Index of the path vertex closest to `target`, searching from `fromIndex` onwards. */
export function nearestVertexIndex(points, target, fromIndex = 0) {
  const cosLat = Math.cos(toRad(target[0]));
  let best = fromIndex;
  let bestDist = Infinity;

  for (let i = fromIndex; i < points.length; i += 1) {
    const dx = (points[i][1] - target[1]) * cosLat;
    const dy = points[i][0] - target[0];
    const d = dx * dx + dy * dy;
    if (d < bestDist) {
      bestDist = d;
      best = i;
    }
  }
  return best;
}

/** Heading (degrees) of a traveller arriving at path vertex `index`. */
export function approachHeadingAt(path, index, lookbackM = 25) {
  const { points, cumulative } = path;

  let j = index;
  while (j > 0 && cumulative[index] - cumulative[j] < lookbackM) j -= 1;

  if (j === index) {
    const next = Math.min(index + 1, points.length - 1);
    return bearingDegrees(points[index], points[next]);
  }
  return bearingDegrees(points[j], points[index]);
}

/** Removes points closer than minGapM to the previous kept point (keeps first and last). */
export function thinPoints(points, minGapM) {
  if (points.length <= 2) return points;

  const kept = [points[0]];
  let last = points[0];
  for (let i = 1; i < points.length - 1; i += 1) {
    if (distanceMeters(last, points[i]) >= minGapM) {
      kept.push(points[i]);
      last = points[i];
    }
  }
  kept.push(points[points.length - 1]);
  return kept;
}

/** The part of a path between two distances (meters), as a list of [lat, lng]. */
export function slicePath(path, from, to) {
  const { points, cumulative } = path;
  const start = pointAtDistance(path, from);
  const end = pointAtDistance(path, to);

  const slice = [[start.lat, start.lng]];
  for (let i = 0; i < points.length; i += 1) {
    if (cumulative[i] > from && cumulative[i] < to) slice.push(points[i]);
  }
  slice.push([end.lat, end.lng]);
  return slice;
}
/**
 * Nearest point on a polyline to `target` ([lat, lng]). Returns [lat, lng].
 * Uses a flat approximation, which is accurate enough over a few hundred meters.
 */
export function nearestPointOnPolyline(points, target) {
  const k = Math.cos((target[0] * Math.PI) / 180);
  const px = target[1] * k;
  const py = target[0];

  let best = points[0];
  let bestD = Infinity;
  for (let i = 0; i < points.length - 1; i += 1) {
    const ax = points[i][1] * k;
    const ay = points[i][0];
    const dx = points[i + 1][1] * k - ax;
    const dy = points[i + 1][0] - ay;
    const len2 = dx * dx + dy * dy;
    const t = len2 > 0 ? Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / len2)) : 0;
    const qx = ax + t * dx;
    const qy = ay + t * dy;
    const d = (qx - px) ** 2 + (qy - py) ** 2;
    if (d < bestD) {
      bestD = d;
      best = [qy, qx / k];
    }
  }
  return best;
}
