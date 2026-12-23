import { API_CONFIG } from "./config.js";
import {
  connectTrafficStream,
  fetchAllSignals,
  fetchCameraAssignment,
  fetchSignalDashboard,
  updateCameraAssignment,
} from "./dataService.js?v=20261222";
import { computeRemainingSeconds, normalizeState } from "./signals.js";
import { escapeHtml, formatTime } from "./utils.js";

const signalSelectEl = document.getElementById("dash-signal-select");
const sessionSelectEl = document.getElementById("dash-session-select");
const periodEl = document.getElementById("dash-period");
const sourceEl = document.getElementById("dash-source");
const refreshBtn = document.getElementById("dash-refresh");
const connPillEl = document.getElementById("dash-conn-pill");

const adminInterEl = document.getElementById("admin-cam-inter");
const adminSignalEl = document.getElementById("admin-cam-signal");
const adminAssignBtn = document.getElementById("admin-cam-assign-btn");
const adminCurrentEl = document.getElementById("dash-admin-current");

let allSignals = [];
let selectedSignalId = null;
let currentDash = null;
let disconnectStream = null;
let activeStreamCamId = null;

function setConnPill(sseState, aiStatus) {
  const ai = String(aiStatus || "unknown").toUpperCase();
  connPillEl.textContent = `${sseState === "connected" ? "Live" : "Reconnecting"} • AI: ${ai}`;
  connPillEl.className = `pill ${sseState === "connected" ? "pill--green" : "pill--yellow"}`;
}

function populateSignalSelector(signals) {
  const prev = selectedSignalId;
  signalSelectEl.innerHTML = "";
  signals.forEach((s) => {
    const opt = document.createElement("option");
    opt.value = String(s.id);
    const camTag = s.assigned_camera_id ? ` [${s.assigned_camera_id}]` : "";
    opt.textContent = `${s.label}${camTag}`;
    signalSelectEl.appendChild(opt);
  });

  if (prev && signals.some((s) => s.id === Number(prev))) {
    signalSelectEl.value = String(prev);
  } else if (signals.length) {
    selectedSignalId = signals[0].id;
    signalSelectEl.value = String(selectedSignalId);
  }
}

function populateAdminSelectors(signals, assignment) {
  const byInter = new Map();
  signals.forEach((s) => {
    if (!s.intersection_id) return;
    if (!byInter.has(s.intersection_id)) {
      byInter.set(s.intersection_id, {
        id: s.intersection_id,
        name: s.intersection_name || `Intersection #${s.intersection_id}`,
        signals: [],
      });
    }
    byInter.get(s.intersection_id).signals.push(s);
  });

  adminInterEl.innerHTML = "";
  [...byInter.values()].forEach((inter) => {
    const opt = document.createElement("option");
    opt.value = String(inter.id);
    opt.textContent = `${inter.name} (#${inter.id})`;
    adminInterEl.appendChild(opt);
  });

  if (assignment?.intersection_id && byInter.has(assignment.intersection_id)) {
    adminInterEl.value = String(assignment.intersection_id);
  }

  const fillAdminSignals = () => {
    const inter = byInter.get(Number(adminInterEl.value));
    adminSignalEl.innerHTML = "";
    (inter?.signals || []).forEach((s) => {
      const opt = document.createElement("option");
      opt.value = String(s.id);
      opt.textContent = `${s.name} (SIG-${s.id})`;
      adminSignalEl.appendChild(opt);
    });
    if (assignment?.traffic_light_id) {
      adminSignalEl.value = String(assignment.traffic_light_id);
    }
  };
  fillAdminSignals();
  adminInterEl.onchange = fillAdminSignals;

  if (assignment) {
    adminCurrentEl.textContent = `Current CAM-001 assignment (v${assignment.assignment_version}): ${
      assignment.intersection_name || "-"
    } -> ${assignment.signal_name || "Unassigned"}`;
  }
}

function renderSignalSection(dash) {
  const sig = dash.signal;
  const state = normalizeState(sig.state);
  const rem = computeRemainingSeconds(sig);
  const stateEl = document.getElementById("dash-sig-state");
  stateEl.textContent = sig.is_emergency ? "EMERGENCY PRIORITY" : state;
  stateEl.className = `pill pill--${
    sig.is_emergency ? "red" : state === "GREEN" ? "green" : state === "YELLOW" ? "yellow" : "red"
  }`;

  document.getElementById("dash-sig-name").textContent = `#${sig.id} — ${sig.name}`;
  document.getElementById("dash-sig-inter").textContent = dash.intersection_name
    ? `#${dash.intersection_id} — ${dash.intersection_name}`
    : "Unassigned";
  document.getElementById("dash-sig-phase").textContent =
    sig.phase_mode_label ||
    (sig.control_mode === "emergency"
      ? "Emergency Active"
      : sig.control_mode === "pedestrian"
      ? "Pedestrian Priority"
      : "Normal Cycle");
  document.getElementById("dash-sig-rem").textContent = rem !== null ? `${rem}s` : "--";
  document.getElementById("dash-sig-emg").textContent = sig.is_emergency
    ? `Active (AMB-${sig.controlled_by_ambulance_id ?? "?"})`
    : "Normal";
  document.getElementById("dash-sig-updated").textContent = formatTime(sig.updated_at);
  document.getElementById("dash-sig-passages").textContent = String(sig.passage_count ?? 0);
  const lastPassEl = document.getElementById("dash-sig-last-pass");
  if (lastPassEl) {
    const lastPass = Array.isArray(dash.passages) && dash.passages[0];
    lastPassEl.textContent = lastPass
      ? `AMB-${lastPass.ambulance_id} (${formatTime(lastPass.passed_at)})`
      : "None";
  }
}

function renderCameraSection(cam) {
  const idEl = document.getElementById("dash-cam-id");
  const statusEl = document.getElementById("dash-cam-status");
  const emptyEl = document.getElementById("dash-cam-empty");
  const imgEl = document.getElementById("dash-cam-img");
  const metaEl = document.getElementById("dash-cam-meta");

  if (!cam || !cam.is_assigned) {
    idEl.textContent = "";
    statusEl.textContent = "No Camera";
    statusEl.className = "pill pill--muted";
    imgEl.hidden = true;
    imgEl.removeAttribute("src");
    activeStreamCamId = null;
    emptyEl.hidden = false;
    emptyEl.textContent = "No camera is currently assigned to this signal.";
    metaEl.textContent = "Select another signal with a camera, or assign CAM-001 in Admin Configuration.";
    return;
  }

  idEl.textContent = `(${cam.camera_id} • v${cam.assignment_version ?? 1})`;
  if (cam.stream_status === "streaming") {
    statusEl.textContent = "Streaming Live";
    statusEl.className = "pill pill--green";
    emptyEl.hidden = true;
    imgEl.hidden = false;
    if (activeStreamCamId !== cam.camera_id) {
      activeStreamCamId = cam.camera_id;
      imgEl.src = `${API_CONFIG.baseUrl}/traffic/cameras/${encodeURIComponent(cam.camera_id)}/stream`;
    }
    metaEl.textContent = `Frames: #${cam.frame_seq} • Last frame: ${formatTime(cam.last_frame_at)}`;
  } else if (cam.stream_status === "disconnected") {
    statusEl.textContent = "Disconnected";
    statusEl.className = "pill pill--red";
    imgEl.hidden = true;
    imgEl.removeAttribute("src");
    activeStreamCamId = null;
    emptyEl.hidden = false;
    emptyEl.textContent = `Camera ${cam.camera_id} stopped sending frames (disconnected).`;
    metaEl.textContent = `Last frame received: ${formatTime(cam.last_frame_at)}`;
  } else {
    statusEl.textContent = "Waiting";
    statusEl.className = "pill pill--yellow";
    imgEl.hidden = true;
    imgEl.removeAttribute("src");
    activeStreamCamId = null;
    emptyEl.hidden = false;
    emptyEl.textContent = `Waiting for camera stream from ${cam.camera_id}...`;
    metaEl.textContent = cam.last_detection_at
      ? `Last detection: ${formatTime(cam.last_detection_at)}`
      : "No frames received yet.";
  }
}

function renderStatsSection(stats) {
  const live = stats?.live_counts || {};
  const cum = stats?.cumulative_counts || {};
  const fmtLive = (v) => (v === null || v === undefined ? "—" : String(v));
  const fmtCum = (v) => (v === null || v === undefined ? "—" : String(v));

  ["persons", "cars", "motorcycles", "buses", "trucks", "ambulances"].forEach((k) => {
    let liveVal = live[k];
    if (k === "ambulances" && (liveVal === null || liveVal === undefined)) {
      const detCount = stats?.detected_ambulances_count;
      if (typeof detCount === "number" && detCount > 0) {
        liveVal = detCount;
      }
    }
    document.getElementById(`d-live-${k}`).textContent = fmtLive(liveVal);
    document.getElementById(`d-cum-${k}`).textContent = fmtCum(cum[k]);
  });
  document.getElementById("d-cum-passages").textContent = String(
    stats?.confirmed_ambulance_passages ?? 0
  );

  const sessBadgeEl = document.getElementById("dash-session-badge");
  if (sessBadgeEl) {
    const activeSess = stats?.active_session;
    const selId = stats?.selected_session_id;
    const selSess =
      (stats?.sessions || []).find((s) => s.id === selId) || activeSess;
    if (selSess) {
      const kind = selSess.source_type === "prerecorded" ? "Pre-recorded" : "Live";
      sessBadgeEl.textContent = `${kind} • ${selSess.status.toUpperCase()} (${selSess.session_uid})`;
      sessBadgeEl.className = `pill ${selSess.status === "active" ? "pill--green" : "pill--muted"}`;
    } else {
      sessBadgeEl.textContent = "No Active Session";
      sessBadgeEl.className = "pill pill--muted";
    }
  }
  if (sessionSelectEl) {
    const prevVal = sessionSelectEl.value;
    const sessions = stats?.sessions || [];
    const keys = sessions.map((s) => String(s.id)).join(",");
    if (sessionSelectEl.dataset.keys !== keys) {
      sessionSelectEl.dataset.keys = keys;
      sessionSelectEl.innerHTML = '<option value="">Active Session Only</option>';
      sessions.forEach((s) => {
        const opt = document.createElement("option");
        opt.value = String(s.id);
        const kind = s.source_type === "prerecorded" ? "Video" : "Live";
        opt.textContent = `${kind} (${s.status}) — ${s.source_name || s.session_uid}`;
        sessionSelectEl.appendChild(opt);
      });
      if (prevVal && [...sessionSelectEl.options].some((o) => o.value === prevVal)) {
        sessionSelectEl.value = prevVal;
      }
    }
  }

  const recent = stats?.recent_events || [];
  const srcEl = document.getElementById("dash-stats-source");
  if (!recent.length) {
    srcEl.textContent = "No AI Data";
    srcEl.className = "pill pill--muted";
  } else {
    const isSim = Boolean(recent[0].is_simulated || recent[0].source === "simulated");
    srcEl.textContent = isSim ? "SIMULATOR" : "REAL AI";
    srcEl.className = `pill ${isSim ? "pill--yellow" : "pill--green"}`;
  }
  document.getElementById("dash-stats-mode").textContent =
    stats?.counting_mode === "line_crossing" || stats?.counting_mode === "track_id"
      ? "(Unique crossings)"
      : "(Frame detections)";
  document.getElementById("dash-stats-updated").textContent = stats?.last_updated_at
    ? `Last AI update: ${formatTime(stats.last_updated_at)}`
    : "Last AI update: --";
}

function renderAmbulanceSection(ambulances) {
  const listEl = document.getElementById("dash-amb-list");
  document.getElementById("dash-amb-count").textContent = String(ambulances.length);
  if (!ambulances.length) {
    listEl.innerHTML =
      '<li class="dash-list__sub">No ambulance activity recorded for this signal.</li>';
    return;
  }
  listEl.innerHTML = ambulances
    .map((a) => {
      const stage = String(a.emergency_status || "").toUpperCase();
      const tone =
        stage === "PASSED" ? "green" : stage === "CROSSING" || stage === "APPROACHING" ? "red" : "muted";
      const sim = a.is_simulated ? " [SIM]" : "";
      const conf = a.confidence != null ? ` • Conf ${(a.confidence * 100).toFixed(0)}%` : "";
      const dist = a.distance_meters != null ? ` • ${a.distance_meters}m` : "";
      const passTime = a.confirmed_passage_at
        ? ` • Passed at ${formatTime(a.confirmed_passage_at)}`
        : "";
      return `
        <li>
          <div>
            <strong>${escapeHtml(a.label)}${escapeHtml(sim)}</strong>
            <div class="dash-list__sub">
              Detected: ${escapeHtml(formatTime(a.detected_at))}${escapeHtml(conf)}${escapeHtml(dist)}${escapeHtml(passTime)}
            </div>
          </div>
          <span class="pill pill--${tone}">${escapeHtml(stage)}</span>
        </li>`;
    })
    .join("");
}

function renderHistorySection(history) {
  const listEl = document.getElementById("dash-hist-list");
  document.getElementById("dash-hist-count").textContent = String(history.length);
  if (!history.length) {
    listEl.innerHTML = '<li class="dash-list__sub">No historical events for this signal yet.</li>';
    return;
  }
  listEl.innerHTML = history
    .map((h) => {
      const sim = h.is_simulated ? " [SIM]" : "";
      return `
        <li>
          <div>
            <strong>${escapeHtml(h.title)}${escapeHtml(sim)}</strong>
            <div class="dash-list__sub">${escapeHtml(h.details)}</div>
          </div>
          <span class="dash-list__sub">${escapeHtml(formatTime(h.timestamp))}</span>
        </li>`;
    })
    .join("");
}

async function loadSignalDashboard() {
  if (!selectedSignalId) return;
  const requestedId = Number(selectedSignalId);
  const dash = await fetchSignalDashboard(requestedId, {
    period: periodEl.value,
    source: sourceEl.value,
    sessionId: sessionSelectEl?.value || null,
  });
  if (Number(selectedSignalId) !== requestedId) return;
  currentDash = dash;
  setConnPill("connected", dash.ai_status?.status);
  renderSignalSection(dash);
  renderCameraSection(dash.camera);
  renderStatsSection(dash.traffic_stats);
  renderAmbulanceSection(dash.ambulances || []);
  renderHistorySection(dash.history || []);
}

async function init() {
  try {
    const [signals, assignment] = await Promise.all([
      fetchAllSignals(),
      fetchCameraAssignment("CAM-001"),
    ]);
    allSignals = signals;
    populateSignalSelector(signals);
    populateAdminSelectors(signals, assignment);
    await loadSignalDashboard();

    disconnectStream = connectTrafficStream({
      onConnectionChange: (state) => setConnPill(state, currentDash?.ai_status?.status),
      onSignalChanged: (evt) => {
        const lid = evt.light_id ?? evt.id ?? evt.traffic_light_id;
        if (Number(lid) === Number(selectedSignalId) && currentDash) {
          currentDash.signal = { ...currentDash.signal, ...evt };
          renderSignalSection(currentDash);
        }
      },
      onTrafficStats: (evt) => {
        if (Number(evt.traffic_light_id) === Number(selectedSignalId)) {
          loadSignalDashboard().catch(() => {});
        }
      },
      onAmbulanceEvent: (evt) => {
        const openedId = evt.traffic_action?.opened_light_id;
        if (!openedId || Number(openedId) === Number(selectedSignalId)) {
          loadSignalDashboard().catch(() => {});
        }
      },
      onOperationUpdated: (evt) => {
        if (!evt?.traffic_light_id || Number(evt.traffic_light_id) === Number(selectedSignalId)) {
          loadSignalDashboard().catch(() => {});
        }
      },
      onPassageRecorded: (evt) => {
        if (Number(evt.traffic_light_id) === Number(selectedSignalId)) {
          loadSignalDashboard().catch(() => {});
        }
      },
      onCameraStreamStatus: (evt) => {
        if (currentDash?.camera?.camera_id === evt.camera_id) {
          currentDash.camera = {
            ...currentDash.camera,
            stream_status: evt.stream_status,
            last_frame_at: evt.last_frame_at || currentDash.camera.last_frame_at,
            frame_seq: evt.frame_seq ?? currentDash.camera.frame_seq,
          };
          renderCameraSection(currentDash.camera);
        }
      },
      onCameraAssignmentChanged: () => {
        Promise.all([fetchAllSignals(), fetchCameraAssignment("CAM-001")]).then(
          ([sigs, assign]) => {
            allSignals = sigs;
            populateSignalSelector(sigs);
            populateAdminSelectors(sigs, assign);
            loadSignalDashboard().catch(() => {});
          }
        );
      },
      onSessionChanged: () => {
        loadSignalDashboard().catch(() => {});
      },
      onAiStatus: (evt) => {
        if (currentDash) {
          currentDash.ai_status = { ...(currentDash.ai_status || {}), ...evt };
        }
        setConnPill("connected", evt.status);
      },
    });
  } catch (err) {
    connPillEl.textContent = "Backend Offline";
    connPillEl.className = "pill pill--red";
    console.error("Dashboard load error:", err);
  }
}

setInterval(() => {
  if (currentDash?.signal) {
    const rem = computeRemainingSeconds(currentDash.signal);
    const remEl = document.getElementById("dash-sig-rem");
    if (remEl) remEl.textContent = rem !== null ? `${rem}s` : "--";
  }
}, 1000);

signalSelectEl.addEventListener("change", () => {
  selectedSignalId = Number(signalSelectEl.value);
  if (sessionSelectEl) sessionSelectEl.value = "";
  loadSignalDashboard().catch(() => {});
});
sessionSelectEl?.addEventListener("change", () => loadSignalDashboard().catch(() => {}));
periodEl.addEventListener("change", () => loadSignalDashboard().catch(() => {}));
sourceEl.addEventListener("change", () => loadSignalDashboard().catch(() => {}));
refreshBtn.addEventListener("click", () => loadSignalDashboard().catch(() => {}));

adminAssignBtn.addEventListener("click", async () => {
  try {
    const updated = await updateCameraAssignment("CAM-001", {
      intersection_id: Number(adminInterEl.value),
      traffic_light_id: Number(adminSignalEl.value),
    });
    const sigs = await fetchAllSignals();
    allSignals = sigs;
    populateSignalSelector(sigs);
    populateAdminSelectors(sigs, updated);
    await loadSignalDashboard();
  } catch (err) {
    alert(`Failed to update CAM-001 assignment: ${err.message}`);
  }
});

window.addEventListener("pagehide", () => {
  if (disconnectStream) disconnectStream();
});

init();
