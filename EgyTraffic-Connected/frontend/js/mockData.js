// ==========================================================================
// MOCK DATA - simulated. Nothing here comes from real traffic systems.
//
// The map covers ONE area: New Cairo (Fifth Settlement), with exactly SIX
// traffic signals. They sit where two east-west roads (North 90 and South 90)
// cross three north-south axes (2 rows x 3 columns):
//
//              West axis      Naguib axis     East axis
//   North 90   SIG-004        SIG-005         SIG-006
//   South 90   SIG-001        SIG-002         SIG-003
//
// The roads are the REAL streets of the map (loaded from OpenStreetMap data).
// The coordinates below only need to be close: after the roads load,
// dataService.js moves every signal onto the exact point where its two roads cross.
// Tip: right-click the map to copy exact coordinates and fix any position.
// Only dataService.js should import this file.
// ==========================================================================

export const MOCK_SIGNALS = [
  { id: "SIG-001", city: "new-cairo", location: "South 90 St & West Axis, New Cairo", lat: 30.02527,    lng:   31.46751, density: "LOW" },
  { id: "SIG-002", city: "new-cairo", location: "South 90 St & Naguib Axis, New Cairo", lat: 30.06169,   lng:  31.47488, density: "HIGH" },
  { id: "SIG-003", city: "new-cairo", location: "South 90 St & East Axis, New Cairo", lat: 30.01013,  lng:  31.52213, density: "MEDIUM" },
  { id: "SIG-004", city: "new-cairo", location: "North 90 St & West Axis, New Cairo", lat: 30.03055, lng:   31.45409, density: "HIGH" },
  { id: "SIG-005", city: "new-cairo", location: "North 90 St & Naguib Axis, New Cairo", lat: 30.04425,  lng:   31.47504, density: "MEDIUM" },
  { id: "SIG-006", city: "new-cairo", location: "North 90 St & East Axis, New Cairo", lat: 30.02892,   lng:   31.49441, density: "LOW" },
  { id: "SIG-007", city: "new-cairo", location: "North 90 St & East Axis, New Caairo", lat: 30.00534,     lng:   31.44606, density: "MEDIUM" },
  { id: "SIG-008", city: "new-cairo", location: "North 90 St & East Axis, New Caaairo", lat: 29.99899,      lng:    31.46818, density: "MEDIUM" },
  { id: "SIG-009", city: "new-cairo", location: "North 90 St & East Axis, New Caaaairo", lat: 30.02548,        lng:    31.48475, density: "MEDIUM" },
  { id: "SIG-0010", city: "new-cairo", location: "North 90 St & East Axis, New Caaaaairo", lat: 30.00630,        lng:   31.44539, density: "MEDIUM" },
  { id: "SIG-0011", city: "new-cairo", location: "North 90 St & East Axis, New Caaaaaairo", lat: 29.99952,       lng:    31.46950, density: "MEDIUM" },
  { id: "SIG-0012", city: "new-cairo", location: "North 90 St & East Axis, New Caaaaaaairo", lat: 30.01164,       lng:     31.52262, density: "MEDIUM" },
  { id: "SIG-0013", city: "new-cairo", location: "North 90 St & East Axis, New Caaaaaaaairo", lat: 30.00141,       lng:      31.48859, density: "MEDIUM" },
  { id: "SIG-0014", city: "new-cairo", location: "North 90 St & East Axis, New Caaaaaaaaairo", lat: 30.00300,       lng:       31.50995, density: "MEDIUM" },

];
