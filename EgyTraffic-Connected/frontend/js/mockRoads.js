// ==========================================================================
// MOCK road corridors - simulated. Used for the colored traffic lanes and the
// decorative cars. The ambulance route (mockVehicles.js) is drawn too, so this
// file only adds the roads that the ambulance route does not cover.
//
// Waypoints (in driving order):
//   [lat, lng]   a plain coordinate (snapped to the nearest real street), or
//   "SIG-001"    the position of a traffic signal
// The real street shape between the waypoints comes from OpenStreetMap data.
//
// Optional `label` + `labelAt` (0..1 along the road) put a name tag on the map.
// Only dataService.js should import this file.
// ==========================================================================

export const MOCK_ROADS = [
  {
    id: "ROAD-NORTH-90",
    //foq
    name: "North 90 St, New Cairo",
    city: "new-cairo",
    label: "North 90 St",
    labelAt: 0.5,
    waypoints: [[30.02118, 31.42244],  [ 30.04890, 31.52956]],
  },
  {
    id: "ROAD-SOUTH-90",
     // t7t
    name: "South 90 St, New Cairo",
    city: "new-cairo",
    label: "South 90 St",
    labelAt: 0.5,
    waypoints: [[30.01609, 31.43510],   [30.01167, 31.52205]],
  },
  {
    id: "ROAD-WEST-AXIS",
//tol
    name: "West axis, New Cairo",
    city: "new-cairo",
    labelAt: 0.5,
    
    waypoints: [[30.07023, 31.47471],   [29.99872, 31.46881]],
  },
  {
    id: "ROAD-EAST-AXIS",
    
     // side street: used only to place the signals, no colored lanes
    name: "East axis, New Cairo",
    city: "new-cairo",
    labelAt: 0.5,
    waypoints: [[30.01577, 31.44583],[30.01150, 31.52134]],
  },
    {
    id: "ROAD",
    
     // side street: used only to place the signals, no colored lanes
    name: "East axis, New Cairo",
    city: "new-cairo",
    labelAt: 0.5,

    waypoints: [[29.99850, 31.46879],[29.97606, 31.47067]],
  },
];
