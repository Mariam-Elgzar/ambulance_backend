"""
monitor_all_signals.py
======================
Standalone Terminal Monitor for ALL Traffic Signals and Ambulance Events.
Connects to the FastAPI backend over HTTP + SSE (no direct DB access).

Usage (from Anaconda Prompt):
    python monitor_all_signals.py
    python monitor_all_signals.py --url http://100.x.y.z:8000
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from typing import Any

import requests


def _hms(iso_str: str | None = None) -> str:
    if iso_str:
        try:
            clean = iso_str.replace("Z", "+00:00")
            dt = datetime.fromisoformat(clean)
            return dt.strftime("%H:%M:%S")
        except Exception:
            pass
    return datetime.now().strftime("%H:%M:%S")


class AllSignalsMonitor:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.signals_by_id: dict[int, dict[str, Any]] = {}
        self.intersections_by_id: dict[int, dict[str, Any]] = {}
        self.seen_event_ids: set[str] = set()
        self.last_signal_states: dict[int, str] = {}

    def fetch_and_print_signals(self) -> list[dict[str, Any]]:
        resp = requests.get(f"{self.base_url}/traffic/signals", timeout=8)
        resp.raise_for_status()
        signals = resp.json()
        for s in signals:
            sid = int(s["id"])
            self.signals_by_id[sid] = s
            self.last_signal_states[sid] = str(s.get("state", "unknown")).upper()

        print("\n" + "=" * 116)
        print(f"[{_hms()}] ALL TRAFFIC SIGNALS ({len(signals)} total) — Backend: {self.base_url}")
        print("=" * 116)
        header = (
            f"{'ID':<4} {'Signal Name':<26} {'IntID':<5} {'Intersection':<20} "
            f"{'State':<8} {'Mode':<11} {'Rem':<6} {'Emg':<5} {'Camera':<10} {'CamStatus':<12}"
        )
        print(header)
        print("-" * 116)
        for s in signals:
            rem = f"{s['remaining_seconds']}s" if s.get("remaining_seconds") is not None else "--"
            emg = "YES" if s.get("is_emergency") else "NO"
            cam = s.get("assigned_camera_id") or "-"
            cam_st = s.get("camera_stream_status") or "no_camera"
            inter_id = str(s.get("intersection_id") or "-")
            inter_name = str(s.get("intersection_name") or "-")[:19]
            sig_name = str(s.get("name") or "-")[:25]
            state = str(s.get("state") or "unknown").upper()
            mode = str(s.get("control_mode") or "normal")[:10]
            print(
                f"{s['id']:<4} {sig_name:<26} {inter_id:<5} {inter_name:<20} "
                f"{state:<8} {mode:<11} {rem:<6} {emg:<5} {cam:<10} {cam_st:<12}"
            )
        print("=" * 116)
        return signals

    def fetch_recent_events(self, limit: int = 10, print_initial: bool = True) -> None:
        try:
            resp = requests.get(
                f"{self.base_url}/traffic/events", params={"limit": limit}, timeout=8
            )
            resp.raise_for_status()
            events = resp.json()
        except Exception as exc:
            print(f"[{_hms()}] [WARN] Could not fetch recent events: {exc}")
            return

        new_items = []
        for ev in reversed(events):
            eid = str(ev.get("id") or "")
            if not eid or eid in self.seen_event_ids:
                continue
            self.seen_event_ids.add(eid)
            new_items.append(ev)

        if print_initial and new_items:
            print(f"\n[{_hms()}] RECENT AMBULANCE / PASSAGE EVENTS ({len(new_items)}):")
            for ev in new_items[-5:]:
                print(
                    f"  [{_hms(ev.get('timestamp'))}] {ev.get('type')} | "
                    f"Vehicle={ev.get('vehicle_id') or '-'} | "
                    f"Signal=#{ev.get('signal_id') or '-'} | "
                    f"{ev.get('location') or '-'} ({ev.get('description') or '-'})"
                )
            print()

    def handle_sse_payload(self, payload: dict[str, Any]) -> None:
        etype = payload.get("type")

        if etype == "snapshot":
            for inter in payload.get("intersections") or []:
                if "id" in inter:
                    self.intersections_by_id[int(inter["id"])] = inter
            for sig in payload.get("traffic_lights") or []:
                if "id" in sig:
                    sid = int(sig["id"])
                    self.signals_by_id[sid] = sig
                    self.last_signal_states[sid] = str(sig.get("state", "unknown")).upper()

        elif etype in ("light_state_changed", "signal_state_changed"):
            sid = payload.get("light_id") or payload.get("id") or payload.get("traffic_light_id")
            if sid is None:
                return
            sid = int(sid)
            new_state = str(payload.get("state") or payload.get("current_state") or "UNKNOWN").upper()
            prev_state = str(
                payload.get("previous_state") or self.last_signal_states.get(sid) or "UNKNOWN"
            ).upper()
            sig_info = self.signals_by_id.get(sid) or {}
            sig_name = payload.get("name") or sig_info.get("name") or f"Signal #{sid}"
            mode = payload.get("phase_mode_label") or payload.get("control_mode") or "normal"
            rem = payload.get("remaining_seconds")
            rem_txt = f" | rem={rem}s" if rem is not None else ""
            if sid in self.signals_by_id:
                self.signals_by_id[sid].update(payload)
            if prev_state != new_state:
                self.last_signal_states[sid] = new_state
                print(
                    f"[{_hms(payload.get('updated_at'))}] SIGNAL UPDATE | "
                    f"Signal #{sid} ({sig_name}) | {prev_state} -> {new_state} | mode={mode}{rem_txt}"
                )

        elif etype in ("ambulance_event", "ambulance_detected"):
            ev_id = payload.get("event_id")
            dedup_key = f"DET-{ev_id}" if ev_id is not None else None
            if dedup_key and dedup_key in self.seen_event_ids:
                return
            if dedup_key:
                self.seen_event_ids.add(dedup_key)

            amb = payload.get("ambulance") or {}
            act = payload.get("traffic_action") or {}
            amb_id = amb.get("id") or "-"
            amb_label = amb.get("label") or amb.get("tracker_id") or f"AMB-{amb_id}"
            opened_id = act.get("opened_light_id")
            opened_name = act.get("opened_light") or (
                self.signals_by_id.get(int(opened_id), {}).get("name") if opened_id else "-"
            )
            inter_id = act.get("intersection_id")
            inter_name = (
                self.intersections_by_id.get(int(inter_id), {}).get("name")
                if inter_id
                else "-"
            )
            closed = ", ".join(act.get("closed_lights") or []) or "None"
            print(
                f"\n[{_hms(amb.get('detected_at'))}] AMBULANCE DETECTED (Event #{ev_id or '-'})\n"
                f"  Ambulance:    #{amb_id} ({amb_label})\n"
                f"  Intersection: {inter_name} (ID={inter_id or '-'})\n"
                f"  Signal:       #{opened_id or '-'} ({opened_name})\n"
                f"  Closed:       {closed}\n"
                f"  Mode/Op:      {act.get('mode') or '-'} | Op #{act.get('operation_id') or '-'} ({act.get('operation_status') or '-'})\n"
                f"  Green Time:   {act.get('green_seconds') if act.get('green_seconds') is not None else '--'}s"
            )

        elif etype == "ambulance_passage_recorded":
            pid = payload.get("passage_id")
            dedup_key = f"PASS-{pid}" if pid is not None else None
            if dedup_key and dedup_key in self.seen_event_ids:
                return
            if dedup_key:
                self.seen_event_ids.add(dedup_key)
            sid = payload.get("traffic_light_id")
            sig_name = self.signals_by_id.get(int(sid), {}).get("name") if sid else "-"
            inter_id = payload.get("intersection_id")
            inter_name = (
                self.intersections_by_id.get(int(inter_id), {}).get("name")
                if inter_id
                else "-"
            )
            print(
                f"\n[{_hms(payload.get('passed_at'))}] AMBULANCE PASSAGE CONFIRMED (Passage #{pid or '-'})\n"
                f"  Ambulance:    #{payload.get('ambulance_id')} ({payload.get('tracker_id') or '-'})\n"
                f"  Intersection: {inter_name}\n"
                f"  Signal:       #{sid} ({sig_name}) | Total passages on signal: {payload.get('light_passage_count', '-')}"
            )

        elif etype in (
            "emergency_operation_started",
            "emergency_operation_completed",
            "emergency_operation_expired",
        ):
            sid = payload.get("traffic_light_id")
            sig_name = self.signals_by_id.get(int(sid), {}).get("name") if sid else "-"
            print(
                f"[{_hms(payload.get('ended_at') or payload.get('started_at'))}] "
                f"OPERATION {str(payload.get('status') or etype).upper()} | "
                f"Op #{payload.get('operation_id')} | AMB #{payload.get('ambulance_id')} | "
                f"Signal #{sid or '-'} ({sig_name})"
            )

    def run(self) -> None:
        backoff = 2.0
        was_disconnected = False

        while True:
            try:
                self.fetch_and_print_signals()
                self.fetch_recent_events(limit=15, print_initial=not was_disconnected)
                if was_disconnected:
                    print(f"[{_hms()}] Reconnected to backend at {self.base_url}")
                    was_disconnected = False
                backoff = 2.0

                print(f"[{_hms()}] Listening to live stream ({self.base_url}/traffic/stream)... Press Ctrl+C to stop.\n")
                with requests.get(
                    f"{self.base_url}/traffic/stream",
                    stream=True,
                    timeout=(5, 35),
                    headers={"Accept": "text/event-stream"},
                ) as resp:
                    resp.raise_for_status()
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
                            self.handle_sse_payload(payload)
            except KeyboardInterrupt:
                raise
            except Exception as exc:
                was_disconnected = True
                print(
                    f"[{_hms()}] [DISCONNECTED] Backend unreachable ({exc}). "
                    f"Reconnecting in {int(backoff)}s..."
                )
                time.sleep(backoff)
                backoff = min(15.0, backoff * 1.5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Monitor all EgyTraffic AI traffic signals and ambulance events in real time"
    )
    parser.add_argument(
        "--url",
        default=os.getenv("BACKEND_URL", "http://127.0.0.1:8000"),
        help="Backend base URL (default: http://127.0.0.1:8000 or BACKEND_URL env var)",
    )
    args = parser.parse_args()
    try:
        AllSignalsMonitor(args.url).run()
    except KeyboardInterrupt:
        print(f"\n[{_hms()}] Monitor stopped by user.")
        sys.exit(0)
