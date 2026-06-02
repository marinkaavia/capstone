"""
Thread-safe ingestion of JPEG frames from the ExamShield ``/mobile`` web client.

Frames arrive as Socket.IO ``mobile_frame`` payloads (data URL). Workers read the
latest decoded BGR image per ``student_id``.
"""

from __future__ import annotations

import base64
import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional

import cv2
import numpy as np

logger = logging.getLogger(__name__)

_BUFFER_SINGLETON: Optional["MobileFrameBuffer"] = None
_BUFFER_LOCK = threading.Lock()

FRESH_FRAME_MAX_AGE_SEC = 45.0


def get_mobile_frame_buffer() -> "MobileFrameBuffer":
    global _BUFFER_SINGLETON
    with _BUFFER_LOCK:
        if _BUFFER_SINGLETON is None:
            _BUFFER_SINGLETON = MobileFrameBuffer()
        return _BUFFER_SINGLETON


class MobileFrameBuffer:
    """Latest-frame buffer keyed by ``student_id``."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._slots: Dict[str, Dict[str, Any]] = {}
        self._last_student_id: Optional[str] = None

    def push_data_url(self, student_id: str, data_url: str) -> bool:
        if not student_id or not isinstance(data_url, str):
            return False
        raw = data_url.strip()
        if not raw.startswith("data:"):
            return False
        try:
            b64 = raw.split(",", 1)[-1]
            blob = base64.b64decode(b64, validate=False)
        except Exception:
            return False
        if len(blob) < 64:
            return False
        arr = np.frombuffer(blob, dtype=np.uint8)
        bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if bgr is None:
            return False
        now = time.monotonic()
        with self._lock:
            self._slots[student_id] = {
                "bgr": bgr,
                "mono_ts": now,
                "wall_ts": time.time(),
            }
            self._last_student_id = student_id
        try:
            from mobile_pipeline_status import record_frame_decoded

            record_frame_decoded(student_id, True)
        except Exception:
            pass
        return True

    def get_bgr_copy(self, student_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            slot = self._slots.get(student_id)
            if not slot:
                return None
            bgr = slot["bgr"]
            return {
                "bgr": bgr.copy(),
                "mono_ts": slot["mono_ts"],
                "age_sec": time.monotonic() - slot["mono_ts"],
            }

    def list_fresh_student_ids(self, max_age_sec: float = FRESH_FRAME_MAX_AGE_SEC) -> List[str]:
        now = time.monotonic()
        with self._lock:
            return [
                sid
                for sid, slot in self._slots.items()
                if (now - slot["mono_ts"]) <= max_age_sec
            ]

    def get_last_student_id(self) -> Optional[str]:
        with self._lock:
            return self._last_student_id

    def has_frame(self, student_id: str) -> bool:
        with self._lock:
            return student_id in self._slots


def decode_mobile_frame_payload(data: Any, push_fn: Callable[[str, str], bool]) -> bool:
    """Decode Socket.IO ``mobile_frame`` body and push into the buffer."""
    if not isinstance(data, dict):
        return False
    student_id = str(data.get("student_id", "")).strip() or "unknown"
    for key in ("frame", "image", "jpeg", "data_url", "dataUrl"):
        val = data.get(key)
        if isinstance(val, str) and val.strip().startswith("data:"):
            return bool(push_fn(student_id, val.strip()))
    return False
