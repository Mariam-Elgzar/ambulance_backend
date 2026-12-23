
export const MOCK_ROUTES = [
  {
    id: "ROUTE-NC-NAGUIB",
    traffic: false, // the ambulance still drives this road; it just gets no colored traffic lanes
    name: "Mohamed Naguib Axis emergency route, New Cairo",
    city: "new-cairo",
    from: "New Cairo Ambulance Point",
    to: "North 90 St hospital area",
    // Naguib axis, driven from south to north: first SIG-002 (South 90), then SIG-005 (North 90).
    waypoints: [[30.06030, 31.46901],  [29.98162, 31.46881] , [30.06984, 31.47480] ,[30.06030, 31.46901] ],
  },

    {
    id: "ROUTE-NC-sasa",
    traffic: false, // the ambulance still drives this road; it just gets no colored traffic lanes
    name: "Mohamed Naguib Axis emergency route, New Cairo",
    city: "new-cairo",
    from: "New Cairo Ambulance Point",
    to: "North 90 St hospital area",
    // Naguib axis, driven from south to north: first SIG-002 (South 90), then SIG-005 (North 90).
    waypoints: [[30.01765, 31.43433],   [30.04540, 31.52613], [30.02156, 31.42356],[30.01765, 31.43433] ],
  },
  {
   id: "ROUTE-NC-7lem",
    traffic: false, // the ambulance still drives this road; it just gets no colored traffic lanes
    name: "Mohamed Naguib Axis emergency route, New Cairo",
    city: "new-cairo",
    from: "New Cairo Ambulance Point",
    to: "North 90 St hospital area",
    // Naguib axis, driven from south to north: first SIG-002 (South 90), then SIG-005 (North 90).
    waypoints: [[30.01594, 31.43373],   [30.01332, 31.51840], [30.01029, 31.52295], [30.01334, 31.51984] , [30.01594, 31.43373]  ],
  },

    {
   id: "ROUTE-NC-ana-t3pt",
    traffic: false, // the ambulance still drives this road; it just gets no colored traffic lanes
    name: "Mohamed Naguib Axis emergency route, New Cairo",
    city: "new-cairo",
    from: "New Cairo Ambulance Point",
    to: "North 90 St hospital area",
    // Naguib axis, driven from south to north: first SIG-002 (South 90), then SIG-005 (North 90).
    waypoints: [[29.99974, 31.47657],   [30.01009, 31.52195], [30.00914, 31.52046], [29.99934, 31.44910] , [30.01499, 31.44581], [30.01640, 31.43991], [30.01594, 31.43373]  ],
  },
];

// startDelayMs = when the ambulance is first dispatched after the page loads.
export const MOCK_VEHICLES = [
  { id: "AMB-01", type: "AMBULANCE", callSign: "Ambulance 01", routeId: "ROUTE-NC-NAGUIB", speedKmh: 155, startDelayMs: 3000 },
    { id: "AMB-02", type: "AMBULANCE", callSign: "Ambulance 02", routeId: "ROUTE-NC-sasa", speedKmh: 155, startDelayMs: 3000 },
    { id: "AMB-03", type: "AMBULANCE", callSign: "Ambulance 03", routeId: "ROUTE-NC-7lem", speedKmh: 155, startDelayMs: 3000 },
    { id: "AMB-04", type: "AMBULANCE", callSign: "Ambulance 04", routeId: "ROUTE-NC-ana-t3pt", speedKmh: 155, startDelayMs: 3000 },

];
