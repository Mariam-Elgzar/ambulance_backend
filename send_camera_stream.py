"""
send_camera_stream.py
=====================
Python OpenCV camera frame sender for EgyTraffic AI.
Reads real frames from a webcam or video file using OpenCV and pushes JPEG
frames to `POST /ai/cameras/{camera_id}/frame` for live MJPEG display.

Usage (from Anaconda CMD):
    python send_camera_stream.py --camera CAM-001 --source 0
    python send_camera_stream.py --camera CAM-001 --source path/to/video.mp4 --fps 8
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time

import requests

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
)
logger = logging.getLogger("camera_sender")

BACKEND_URL = os.getenv("BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")
API_KEY = os.getenv("AI_API_KEY", "sk-ai-ambulance-2024-secret-key-change-me")


def stream_frames(
    camera_id: str,
    source: str,
    fps: float,
    max_width: int = 800,
    jpeg_quality: int = 65,
) -> None:
    try:
        import cv2
    except ImportError:
        logger.error("opencv-python (cv2) is not installed. Install with: pip install opencv-python")
        sys.exit(1)

    cap_source: int | str = int(source) if source.isdigit() else source
    cap = cv2.VideoCapture(cap_source)
    if not cap.isOpened():
        logger.error("Camera initialization failed: could not open video source=%r", source)
        sys.exit(1)

    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    native_fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
    logger.info(
        "Camera opened: camera_id=%s source=%r resolution=%dx%d native_fps=%.1f target_fps=%.1f",
        camera_id,
        source,
        width,
        height,
        native_fps,
        fps,
    )

    url = f"{BACKEND_URL}/ai/cameras/{camera_id}/frame"
    headers = {"X-API-Key": API_KEY}
    is_prerecorded = isinstance(cap_source, str)
    source_type = "prerecorded" if is_prerecorded else "live"
    source_name = os.path.basename(source) if is_prerecorded else f"camera:{source}"

    session_uid: str | None = None
    try:
        s_resp = requests.post(
            f"{BACKEND_URL}/ai/sessions/start",
            json={
                "camera_id": camera_id,
                "source_type": source_type,
                "source_name": source_name,
            },
            headers=headers,
            timeout=5,
        )
        s_resp.raise_for_status()
        session_uid = s_resp.json().get("session_uid")
        logger.info("Started %s session: %s", source_type, session_uid)
    except Exception as exc:
        logger.warning("Could not pre-start session (will auto-resolve on first frame): %s", exc)

    interval = 1.0 / max(1.0, fps)
    sent = 0
    consecutive_read_failures = 0
    http_session = requests.Session()

    # 1-slot latest-frame buffer so network latency never stalls capture
    latest_lock = threading.Lock()
    latest_payload: dict[str, object] = {"bytes": None, "shape": None}
    frame_ready = threading.Event()
    stop_event = threading.Event()

    def _uploader_loop() -> None:
        nonlocal sent, session_uid
        upload_headers = {**headers, "Content-Type": "image/jpeg"}
        while not stop_event.is_set() or frame_ready.is_set():
            if not frame_ready.wait(timeout=0.25):
                continue
            with latest_lock:
                frame_ready.clear()
                payload_bytes = latest_payload["bytes"]
                shape = latest_payload["shape"]
                latest_payload["bytes"] = None
            if not payload_bytes:
                continue

            params = {"source_type": source_type}
            if session_uid:
                params["session_id"] = session_uid
            try:
                r = http_session.post(
                    url,
                    data=payload_bytes,
                    params=params,
                    headers=upload_headers,
                    timeout=3,
                )
                r.raise_for_status()
                body = r.json()
                if not session_uid and body.get("session_id"):
                    session_uid = body["session_id"]
                if body.get("status") != "ok" or not body.get("bytes"):
                    logger.warning("Unexpected backend response: %s", body)
                else:
                    sent += 1
                    if sent == 1 or sent % 30 == 0:
                        logger.info(
                            "Transmitted frame #%d (session=%s seq=%s, bytes=%s, shape=%s)",
                            sent,
                            session_uid or "-",
                            body.get("frame_seq"),
                            body.get("bytes"),
                            shape,
                        )
            except Exception as exc:
                logger.warning("Frame upload failed (%s): %s", url, exc)
                time.sleep(0.2)

    uploader = threading.Thread(target=_uploader_loop, daemon=True)
    uploader.start()

    try:
        while True:
            t0 = time.monotonic()
            ok, frame = cap.read()
            if not ok or frame is None or getattr(frame, "size", 0) == 0:
                if is_prerecorded:
                    logger.info("Pre-recorded video reached EOF (%d frames sent).", sent)
                    break
                consecutive_read_failures += 1
                logger.warning(
                    "Frame read failed (attempt=%d) from source=%r",
                    consecutive_read_failures,
                    source,
                )
                time.sleep(0.5)
                continue

            consecutive_read_failures = 0
            if max_width > 0 and frame.shape[1] > max_width:
                scale = max_width / float(frame.shape[1])
                new_h = max(1, int(frame.shape[0] * scale))
                frame = cv2.resize(frame, (max_width, new_h), interpolation=cv2.INTER_AREA)

            ok_enc, buf = cv2.imencode(
                ".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), jpeg_quality]
            )
            if not ok_enc or buf is None or len(buf) == 0:
                logger.warning("JPEG encoding failed for captured frame")
                continue

            with latest_lock:
                latest_payload["bytes"] = buf.tobytes()
                latest_payload["shape"] = frame.shape
                frame_ready.set()

            elapsed = time.monotonic() - t0
            if elapsed < interval:
                time.sleep(interval - elapsed)
    except KeyboardInterrupt:
        logger.info("Camera stream stopped by user (Ctrl+C).")
    finally:
        stop_event.set()
        frame_ready.set()
        uploader.join(timeout=2.0)
        if session_uid:
            try:
                requests.post(
                    f"{BACKEND_URL}/ai/sessions/{session_uid}/stop",
                    headers=headers,
                    timeout=4,
                )
                logger.info("Closed session %s cleanly.", session_uid)
            except Exception as exc:
                logger.warning("Failed closing session %s: %s", session_uid, exc)
        cap.release()
        http_session.close()
        logger.info("Camera handle released cleanly.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Stream OpenCV camera frames to EgyTraffic AI")
    parser.add_argument("--camera", default="CAM-001", help="Camera ID (default: CAM-001)")
    parser.add_argument("--source", default="0", help="OpenCV source index (0) or video file path")
    parser.add_argument("--fps", type=float, default=12.0, help="Target upload FPS (default: 12.0)")
    parser.add_argument("--width", type=int, default=800, help="Max frame width in px, 0=original (default: 800)")
    parser.add_argument("--quality", type=int, default=65, help="JPEG quality 1-100 (default: 65)")
    args = parser.parse_args()
    stream_frames(args.camera, args.source, args.fps, max_width=args.width, jpeg_quality=args.quality)
