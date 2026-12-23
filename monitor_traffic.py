"""
monitor_traffic.py
==================
Terminal Live Monitoring Script for EgyTraffic AI.
Subscribes to the backend SSE stream (/traffic/stream), displays real-time
camera assignment, signal state & countdown, live + cumulative class counts,
confirmed ambulance passages, and recent events, and auto-reconnects on drop.

Run from Anaconda CMD:
    python monitor_traffic.py
"""
from __future__ import annotations

import json
import os
import sys
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any

import requests

BACKEND_URL = os.getenv("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")


class LiveMonitorState:
    def __init__(self) -> None:
        self.backend_status = "CONNECTING"
        self.ai_status = "UNKNOWN"
        self.camera_id = "CAM-001"
        self.assignment_version = 1
        self.intersection_id: int | None = None
        self.intersection_name = "-"
        self.signal_id: int | None = None
        self.signal_name = "-"
        self.signals_by_id: dict[int, dict[str, Any]] = {}
        self.intersections_by_id: dict[int, dict[str, Any]] = {}
        self.live_counts: dict[str, int | None] = {}
        self.cumulative_counts: dict[str, int | None] = {}
        self.confirmed_passages: int = 0
        self.recent_events: deque[str] = deque(maxlen=10)
        self.last_error: str | None = None

    def _now_hms(self) -> str:
        return datetime.now().strftime("%H:%M:%S")

    def _fmt_num(self, val: int | None, default: str = "--") -> str:
        return str(val) if val is not None else default

    def _selected_signal(self) -> dict[str, Any] | None:
        if self.signal_id is None:
            return None
        return self.signals_by_id.get(self.signal_id)

    def _compute_remaining(self, sig: dict[str, Any] | None) -> str:
        if not sig:
            return "--"
        ends_at = sig.get("phase_ends_at")
        if ends_at:
            try:
                iso = ends_at if ends_at.endswith("Z") else f"{ends_at}Z"
                end_dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
                rem = max(0, int((end_dt - datetime.now(timezone.utc)).total_seconds() + 0.99))
                return f"{rem} seconds"
            except Exception:
                pass
        rem_val = sig.get("remaining_seconds")
        return f"{rem_val} seconds" if rem_val is not None else "--"

    def apply_event(self, payload: dict[str, Any]) -> None:
        etype = payload.get("type")

        if etype == "snapshot":
            self.backend_status = "ONLINE"
            self.last_error = None
            self.ai_status = str(payload.get("ai_status", {}).get("status", "unknown")).upper()

            self.intersections_by_id = {
                i["id"]: i for i in (payload.get("intersections") or []) if "id" in i
            }
            self.signals_by_id = {
                s["id"]: s for s in (payload.get("traffic_lights") or []) if "id" in s
            }

            assign = payload.get("camera_assignment") or {}
            if assign:
                self.camera_id = assign.get("camera_id", "CAM-001")
                self.assignment_version = assign.get("assignment_version", 1)
                self.intersection_id = assign.get("intersection_id")
                self.intersection_name = assign.get("intersection_name") or "-"
                self.signal_id = assign.get("traffic_light_id")
                self.signal_name = assign.get("signal_name") or "-"

            stats = payload.get("traffic_stats") or {}
            if stats:
                self.live_counts = stats.get("live_counts") or {}
                self.cumulative_counts = stats.get("cumulative_counts") or {}
                self.confirmed_passages = int(stats.get("confirmed_ambulance_passages") or 0)

            self.recent_events.appendleft(f"[{self._now_hms()}] Connected & synchronized snapshot")

        elif etype == "ai_connection_status":
            self.ai_status = str(payload.get("status", "unknown")).upper()
            self.recent_events.appendleft(f"[{self._now_hms()}] AI status -> {self.ai_status}")

        elif etype == "camera_assignment_changed":
            self.camera_id = payload.get("camera_id", self.camera_id)
            self.assignment_version = payload.get("assignment_version", self.assignment_version)
            self.intersection_id = payload.get("intersection_id")
            self.intersection_name = payload.get("intersection_name") or "-"
            self.signal_id = payload.get("traffic_light_id")
            self.signal_name = payload.get("signal_name") or "-"
            self.live_counts = {}
            self.cumulative_counts = {}
            self.confirmed_passages = 0
            self.recent_events.appendleft(
                f"[{self._now_hms()}] {self.camera_id} reassigned -> {self.signal_name} (v{self.assignment_version})"
            )

        elif etype == "traffic_statistics_updated":
            if self.signal_id is None or payload.get("traffic_light_id") == self.signal_id:
                self.live_counts = payload.get("live_counts") or {}
                self.cumulative_counts = payload.get("cumulative_counts") or {}
                self.confirmed_passages = int(payload.get("confirmed_ambulance_passages") or 0)
                src = "SIM" if payload.get("is_simulated") else "AI"
                lc = self.live_counts
                self.recent_events.appendleft(
                    f"[{self._now_hms()}] [{src}] Cars={self._fmt_num(lc.get('cars'),'0')} "
                    f"Persons={self._fmt_num(lc.get('persons'),'0')} "
                    f"Amb={self._fmt_num(lc.get('ambulances'),'0')}"
                )

        elif etype in ("light_state_changed", "signal_state_changed"):
            lid = payload.get("light_id") or payload.get("id") or payload.get("traffic_light_id")
            if lid in self.signals_by_id:
                self.signals_by_id[lid].update(payload)
            if lid == self.signal_id:
                st = str(payload.get("state") or payload.get("current_state") or "").upper()
                reason = payload.get("reason") or "cycle"
                self.recent_events.appendleft(
                    f"[{self._now_hms()}] SIG-{lid} -> {st} ({reason})"
                )

        elif etype in ("ambulance_event", "ambulance_detected"):
            amb = payload.get("ambulance") or {}
            label = amb.get("label") or amb.get("tracker_id") or f"AMB-{amb.get('id', '?')}"
            act = payload.get("traffic_action") or {}
            opened = act.get("opened_light")
            msg = f"[{self._now_hms()}] Ambulance {label} detected"
            if opened:
                msg += f" -> Priority on {opened}"
            self.recent_events.appendleft(msg)

        elif etype == "ambulance_passage_recorded":
            lid = payload.get("traffic_light_id")
            aid = payload.get("ambulance_id")
            if lid == self.signal_id and isinstance(payload.get("light_passage_count"), int):
                self.confirmed_passages = payload["light_passage_count"]
            self.recent_events.appendleft(
                f"[{self._now_hms()}] Ambulance AMB-{aid} passed SIG-{lid}"
            )

    def render(self) -> None:
        os.system("cls" if os.name == "nt" else "clear")
        sig = self._selected_signal()
        sig_state = (
            "EMERGENCY PRIORITY"
            if sig and sig.get("is_emergency")
            else str(sig.get("state", "UNKNOWN")).upper()
            if sig
            else "UNKNOWN"
        )
        mode_raw = sig.get("control_mode", "normal") if sig else "unknown"
        phase_label = (
            "Emergency Priority"
            if mode_raw == "emergency"
            else "Pedestrian Priority"
            if mode_raw == "pedestrian"
            else "Normal Cycle"
            if mode_raw == "normal"
            else "Unknown"
        )
        rem_txt = self._compute_remaining(sig)
        sig_code = f"SIG-{self.signal_id} ({self.signal_name})" if self.signal_id else "-"

        lc = self.live_counts
        cc = self.cumulative_counts

        lines = [
            "====================================================",
            "          EGYTRAFFIC AI - LIVE MONITOR",
            "====================================================",
            f"Backend:  {self.backend_status}",
            f"AI Model: {self.ai_status}",
            f"Camera:   {self.camera_id} (assignment v{self.assignment_version})",
            "",
            f"Selected Intersection: {self.intersection_name}",
            f"Selected Signal:       {sig_code}",
            "",
            "TRAFFIC SIGNAL",
            "--------------------------------",
            f"Current State:  {sig_state}",
            f"Current Phase:  {phase_label}",
            f"Remaining Time: {rem_txt}",
            "",
            "LIVE TRAFFIC STATISTICS (Latest Observation)",
            "--------------------------------",
            f"Persons:      {self._fmt_num(lc.get('persons')):>4}",
            f"Cars:         {self._fmt_num(lc.get('cars')):>4}",
            f"Motorcycles:  {self._fmt_num(lc.get('motorcycles')):>4}",
            f"Buses:        {self._fmt_num(lc.get('buses')):>4}",
            f"Trucks:       {self._fmt_num(lc.get('trucks')):>4}",
            f"Ambulances:   {self._fmt_num(lc.get('ambulances')):>4}",
            "",
            "CUMULATIVE COUNTS (Today)",
            "--------------------------------",
            f"Total Cars:                    {self._fmt_num(cc.get('cars'), '0'):>6}",
            f"Total Motorcycles:             {self._fmt_num(cc.get('motorcycles'), '0'):>6}",
            f"Total Buses:                   {self._fmt_num(cc.get('buses'), '0'):>6}",
            f"Total Trucks:                  {self._fmt_num(cc.get('trucks'), '0'):>6}",
            f"Total Persons Detected:        {self._fmt_num(cc.get('persons'), '0'):>6}",
            f"Confirmed Ambulance Passages:  {self.confirmed_passages:>6}",
            "",
            "RECENT EVENTS",
            "--------------------------------",
        ]
        if self.recent_events:
            lines.extend(self.recent_events)
        else:
            lines.append("(No events yet)")
        if self.last_error:
            lines.extend(["", f"[WARN] {self.last_error}"])
        lines.extend(["", "====================================================", "Waiting for new events... (Ctrl+C to stop)"])
        sys.stdout.write("\n".join(lines) + "\n")
        sys.stdout.flush()


def stream_loop() -> None:
    state = LiveMonitorState()
    backoff = 2.0

    while True:
        state.backend_status = "CONNECTING"
        state.render()
        try:
            with requests.get(
                f"{BACKEND_URL}/traffic/stream",
                stream=True,
                timeout=(5, 35),
                headers={"Accept": "text/event-stream"},
            ) as resp:
                resp.raise_for_status()
                state.backend_status = "ONLINE"
                state.last_error = None
                backoff = 2.0

                for raw_line in resp.iter_lines(decode_unicode=True):
                    if raw_line is None:
                        continue
                    line = raw_line.strip()
                    if not line or line.startswith(":") or line.startswith("event:"):
                        continue
                    if line.startswith("data:"):
                        raw_json = line[5:].strip()
                        if not raw_json or raw_json == "{}":
                            continue
                        try:
                            payload = json.loads(raw_json)
                        except json.JSONDecodeError:
                            continue
                        state.apply_event(payload)
                        state.render()
        except KeyboardInterrupt:
            raise
        except Exception as exc:
            state.backend_status = "RECONNECTING"
            state.last_error = f"Disconnected from {BACKEND_URL}: {exc}. Retrying in {int(backoff)}s..."
            state.render()
            time.sleep(backoff)
            backoff = min(15.0, backoff * 1.5)


if __name__ == "__main__":
    try:
        stream_loop()
    except KeyboardInterrupt:
        print("\nMonitor stopped cleanly.")
        sys.exit(0)
