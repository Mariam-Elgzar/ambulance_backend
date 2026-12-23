// Runtime configuration for EgyTraffic AI frontend.
// Override API base URL via window.EGYTRAFFIC_API_URL or localStorage key "egytraffic.apiUrl".

export const API_CONFIG = {
  baseUrl:
    (typeof window !== "undefined" &&
      (window.EGYTRAFFIC_API_URL ||
        (() => {
          try {
            return window.localStorage.getItem("egytraffic.apiUrl");
          } catch {
            return null;
          }
        })())) ||
    "http://100.114.170.31:8000",
  timeoutMs: 15000,
  sseReconnectBaseMs: 1500,
  sseReconnectMaxMs: 15000,
  sseStaleMs: 35000,
};

export const MAP_CONFIG = {
  // Default viewport covers Cairo / New Cairo; automatically fits backend intersections when loaded.
  defaultCenter: [30.04445, 31.23575],
  defaultZoom: 15,
  minZoom: 5,
  maxZoom: 19,

  maxBounds: [
    [21.5, 24.5],
    [32.2, 37.0],
  ],

  tileUrl: "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
  tileAttribution:
    '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a> contributors',

  focusZoom: 17,
  followZoom: 16,
};

export const CITIES = [
  { id: "cairo", name: "Cairo", center: [30.0444, 31.2357], zoom: 14 },
  { id: "new-cairo", name: "New Cairo", center: [30.0258, 31.47], zoom: 14 },
  { id: "giza", name: "Giza", center: [30.0131, 31.2089], zoom: 13 },
  { id: "alexandria", name: "Alexandria", center: [31.2001, 29.9187], zoom: 12 },
  { id: "port-said", name: "Port Said", center: [31.2653, 32.3019], zoom: 13 },
  { id: "suez", name: "Suez", center: [29.9668, 32.5498], zoom: 13 },
  { id: "mansoura", name: "Mansoura", center: [31.0409, 31.3785], zoom: 13 },
  { id: "luxor", name: "Luxor", center: [25.6872, 32.6396], zoom: 13 },
  { id: "aswan", name: "Aswan", center: [24.0889, 32.8998], zoom: 13 },
  { id: "hurghada", name: "Hurghada", center: [27.2579, 33.8116], zoom: 12 },
];

export const LOG_CONFIG = {
  listSize: 40,
};

export const ROAD_CONFIG = {
  osrmUrls: [
    "https://router.project-osrm.org",
    "https://routing.openstreetmap.de/routed-car",
  ],
  timeoutMs: 15000,
  minGapMs: 500,
  maxFailures: 2,
  cachePrefix: "egytraffic.road.v2.",
  thinningM: 8,
};

// Backend road condition color palette:
// low -> green, medium -> yellow, high -> orange, standstill -> red, unknown -> gray
export const TRAFFIC = {
  chunkM: 60,
  queueM: 450,
  colorsByLevel: {
    low: "#22c55e",
    medium: "#eab308",
    high: "#f97316",
    standstill: "#ef4444",
    unknown: "#64748b",
  },
  colors: ["#22c55e", "#eab308", "#f97316", "#ef4444"],
};
