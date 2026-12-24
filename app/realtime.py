import asyncio
from datetime import datetime, timezone
from typing import Any, Optional, Set

from .config import settings
from .logging_config import logger


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class RealTimeHub:
    """
    Decoupled in-process SSE fan-out hub with bounded queues.
    Works reliably even when Kafka is unavailable.
    """

    def __init__(self, max_queue_size: int = 200) -> None:
        self._subscribers: Set[asyncio.Queue] = set()
        self._max_queue_size = max_queue_size

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=self._max_queue_size)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    def publish_nowait(self, payload: dict[str, Any]) -> None:
        """Push event to all connected SSE subscribers without blocking."""
        event = dict(payload)
        event.setdefault("published_at", _utc_iso())

        for q in list(self._subscribers):
            try:
                if q.full():
                    # Drop oldest message so slow clients cannot cause unbounded memory growth
                    try:
                        q.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                q.put_nowait(event)
            except Exception as exc:
                logger.warning("Removing broken SSE subscriber queue: %s", exc)
                self._subscribers.discard(q)


class AIMonitor:
    """Tracks AI ingestion/heartbeat timestamps and connection state transitions."""

    def __init__(self) -> None:
        self.last_seen_at: Optional[datetime] = None
        self.last_heartbeat_at: Optional[datetime] = None
        self.last_detection_at: Optional[datetime] = None
        self.status: str = "unknown"  # unknown | online | offline
        self.last_alert_sent_at: Optional[datetime] = None

    def record_activity(
        self, at: Optional[datetime] = None, kind: str = "detection"
    ) -> Optional[str]:
        """Record AI ping/detection. Returns new status if transitioned to online."""
        ts = at or _utcnow_naive()
        self.last_seen_at = ts
        if kind == "heartbeat":
            self.last_heartbeat_at = ts
        else:
            self.last_detection_at = ts
        prev = self.status
        self.status = "online"
        if prev != "online":
            return "online"
        return None

    def check_timeout(self, now: Optional[datetime] = None) -> Optional[str]:
        """Return 'offline' if AI transitioned from online to offline."""
        if self.last_seen_at is None:
            return None
        now = now or _utcnow_naive()
        elapsed = (now - self.last_seen_at).total_seconds()
        if elapsed > settings.AI_OFFLINE_THRESHOLD_SECONDS and self.status == "online":
            self.status = "offline"
            return "offline"
        return None

    def snapshot(self, now: Optional[datetime] = None) -> dict[str, Any]:
        now = now or _utcnow_naive()
        seconds = None
        if self.last_seen_at is not None:
            seconds = round(max(0.0, (now - self.last_seen_at).total_seconds()), 2)
        return {
            "status": self.status,
            "last_seen_at": self.last_seen_at,
            "last_heartbeat_at": self.last_heartbeat_at,
            "last_detection_at": self.last_detection_at,
            "seconds_since_last_seen": seconds,
        }

    def reset(self) -> None:
        self.last_seen_at = None
        self.last_heartbeat_at = None
        self.last_detection_at = None
        self.status = "unknown"
        self.last_alert_sent_at = None


class CameraFrameHub:
    """
    In-memory bounded MJPEG frame hub per camera_id.
    Keeps video transport decoupled from SSE and shares a single camera feed
    across multiple connected frontend viewers without duplicate capture.
    """

    def __init__(self, max_queue_size: int = 2) -> None:
        self._frames: dict[str, bytes] = {}
        self._meta: dict[str, dict[str, Any]] = {}
        self._subscribers: dict[str, Set[asyncio.Queue]] = {}
        self._session_cache: dict[str, dict[str, Any]] = {}
        self._max_queue_size = max_queue_size

    def publish_frame(
        self, camera_id: str, frame_bytes: bytes, source: str = "ai"
    ) -> dict[str, Any]:
        key = camera_id.strip().upper()
        now = _utcnow_naive()
        prev = self._meta.get(key) or {}
        prev_status = prev.get("status", "waiting")
        seq = int(prev.get("frame_seq", 0)) + 1
        meta = {
            "camera_id": key,
            "frame_seq": seq,
            "received_at": now,
            "bytes": len(frame_bytes),
            "source": source,
            "status": "streaming",
            "transition": "streaming" if prev_status != "streaming" else None,
        }
        self._frames[key] = frame_bytes
        self._meta[key] = meta

        for q in list(self._subscribers.get(key, ())):
            try:
                if q.full():
                    try:
                        q.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                q.put_nowait(frame_bytes)
            except Exception:
                self._subscribers.get(key, set()).discard(q)

        return meta

    def check_timeouts(self, now: Optional[datetime] = None) -> list[dict[str, Any]]:
        """Transition any stale streaming cameras to 'disconnected' and return events."""
        now = now or _utcnow_naive()
        transitions: list[dict[str, Any]] = []
        for key, meta in list(self._meta.items()):
            if meta.get("status") != "streaming":
                continue
            elapsed = (now - meta["received_at"]).total_seconds()
            if elapsed > settings.CAMERA_FRAME_STALE_SECONDS:
                meta["status"] = "disconnected"
                transitions.append(
                    {
                        "type": "camera_stream_status",
                        "camera_id": key,
                        "stream_status": "disconnected",
                        "last_frame_at": meta["received_at"].isoformat(),
                        "frame_seq": meta["frame_seq"],
                    }
                )
        return transitions

    def get_latest(self, camera_id: str) -> tuple[Optional[bytes], Optional[dict[str, Any]]]:
        key = camera_id.strip().upper()
        return self._frames.get(key), self._meta.get(key)

    def get_status(self, camera_id: Optional[str], now: Optional[datetime] = None) -> dict[str, Any]:
        if not camera_id:
            return {
                "status": "no_camera",
                "last_frame_at": None,
                "seconds_since_last_frame": None,
                "frame_seq": 0,
            }
        key = camera_id.strip().upper()
        meta = self._meta.get(key)
        if not meta:
            return {
                "status": "waiting",
                "last_frame_at": None,
                "seconds_since_last_frame": None,
                "frame_seq": 0,
            }
        now = now or _utcnow_naive()
        last_at = meta["received_at"]
        elapsed = max(0.0, (now - last_at).total_seconds())
        status = "streaming" if elapsed <= settings.CAMERA_FRAME_STALE_SECONDS else "disconnected"
        meta["status"] = status
        return {
            "status": status,
            "last_frame_at": last_at,
            "seconds_since_last_frame": round(elapsed, 2),
            "frame_seq": meta["frame_seq"],
        }

    def subscribe(self, camera_id: str) -> asyncio.Queue:
        key = camera_id.strip().upper()
        q: asyncio.Queue = asyncio.Queue(maxsize=self._max_queue_size)
        self._subscribers.setdefault(key, set()).add(q)
        return q

    def unsubscribe(self, camera_id: str, q: asyncio.Queue) -> None:
        key = camera_id.strip().upper()
        subs = self._subscribers.get(key)
        if subs:
            subs.discard(q)

    def get_cached_session(self, camera_id: str) -> Optional[dict[str, Any]]:
        return self._session_cache.get(camera_id.strip().upper())

    def set_cached_session(
        self,
        camera_id: str,
        session_uid: str,
        source_type: str,
        now: Optional[datetime] = None,
    ) -> None:
        key = camera_id.strip().upper()
        self._session_cache[key] = {
            "session_uid": session_uid,
            "source_type": source_type,
            "last_db_flush_at": now or _utcnow_naive(),
            "pending_frames": 0,
        }

    def record_frame_for_db_flush(
        self,
        camera_id: str,
        now: Optional[datetime] = None,
        interval_seconds: float = 2.5,
        max_pending: int = 30,
    ) -> tuple[bool, int]:
        """Increment pending frame count; return (True, pending) when DB flush is due."""
        key = camera_id.strip().upper()
        entry = self._session_cache.get(key)
        if not entry:
            return True, 1
        now = now or _utcnow_naive()
        entry["pending_frames"] = int(entry.get("pending_frames", 0)) + 1
        elapsed = (now - entry["last_db_flush_at"]).total_seconds()
        if elapsed >= interval_seconds or entry["pending_frames"] >= max_pending:
            pending = entry["pending_frames"]
            entry["pending_frames"] = 0
            entry["last_db_flush_at"] = now
            return True, pending
        return False, 0

    def invalidate_session(self, camera_id: str) -> None:
        self._session_cache.pop(camera_id.strip().upper(), None)

    def reset(self) -> None:
        self._frames.clear()
        self._meta.clear()
        self._subscribers.clear()
        self._session_cache.clear()


realtime_hub = RealTimeHub()
ai_monitor = AIMonitor()
camera_frame_hub = CameraFrameHub()
