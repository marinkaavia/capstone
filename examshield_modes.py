"""
Exam monitoring mode tokens and alert ``source`` → mode mapping.

Used by ``app.py`` when creating exams and filtering ingested alerts.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

# Alert ``source`` values allowed per selected exam mode (lowercase).
MODE_SOURCE_MAP: Dict[str, frozenset[str]] = {
    # Room / fixed-camera proctoring (Cheating-Surveillance-System, YOLO, MediaPipe).
    # Default ``PROCTOR_ALERT_SOURCE`` is ``detector`` — must match CCTV mode, not only ``cctv``.
    "cctv": frozenset(
        {
            "cctv",
            "cctv_monitor",
            "iot",
            "ble",
            "rfid",
            "detector",
            "gaze_tracking",
            "cv",
            "camera",
            "ai_proctor",
        }
    ),
    "screen": frozenset(
        {
            "screen",
            "screen_monitor",
            "screen_monitoring",
            "online_monitor",
            "os_monitor",
            "detector",
            "agent",
            "browser",
        }
    ),
    "webcam": frozenset(
        {
            "webcam",
            "camera",
            "webcam_monitor",
            "cv",
            "gaze_tracking",
        }
    ),
    "mobile": frozenset(
        {
            "mobile_stream",
            "mobile_monitor",
            "mobile",
            "object_detector",
        }
    ),
}

_MODE_SORT_ORDER = {"cctv": 0, "screen": 1, "webcam": 2, "mobile": 3}


def normalize_mode_token(token: str) -> str:
    t = str(token).strip().lower().replace(" ", "_")
    if t in {"cctv", "cctv_monitor", "cctv_only"}:
        return "cctv"
    if t in {"screen", "screen_monitor", "screen_monitoring"}:
        return "screen"
    if t in {"webcam", "camera", "web"}:
        return "webcam"
    if t in {"mobile", "mobile_camera", "mobile_monitor", "phone", "phone_camera"}:
        return "mobile"
    raise ValueError(f"Unknown mode token: {token}")


def decode_modes(modes_text: Optional[str]) -> List[str]:
    if modes_text is None:
        return []
    txt = str(modes_text).strip()
    if not txt:
        return []
    try:
        parsed = json.loads(txt)
        if isinstance(parsed, list):
            return [normalize_mode_token(x) for x in parsed]
    except Exception:
        pass
    parts = [p.strip() for p in txt.split(",") if p.strip()]
    return [normalize_mode_token(p) for p in parts]


def encode_modes(modes_list: List[str]) -> str:
    normalized = [normalize_mode_token(m) for m in modes_list]
    normalized = sorted(set(normalized), key=lambda x: _MODE_SORT_ORDER.get(x, 99))
    return ",".join(normalized)


def parse_modes_payload(payload: dict) -> List[str]:
    if "modes" in payload:
        modes_value = payload.get("modes")
    elif "mode" in payload:
        modes_value = payload.get("mode")
    else:
        modes_value = None

    if modes_value is None:
        return []
    if isinstance(modes_value, list):
        return [normalize_mode_token(m) for m in modes_value]
    if isinstance(modes_value, str):
        return [normalize_mode_token(m) for m in modes_value.split(",") if m.strip()]
    raise ValueError("Field 'modes' must be a list or a string.")


def modes_to_legacy_primary_mode(modes_list: List[str]) -> Optional[str]:
    """Backward-compatible single ``mode`` for older student clients."""
    if "mobile" in modes_list:
        return "mobile"
    if "screen" in modes_list:
        return "screen"
    if "webcam" in modes_list:
        return "webcam"
    if "cctv" in modes_list:
        return "cctv"
    return None


def modes_to_allowed_flags(modes_list: List[str]) -> Dict[str, int]:
    return {
        "allowed_screen": 1 if "screen" in modes_list else 0,
        "allowed_camera": 1 if "webcam" in modes_list else 0,
        "allowed_mobile": 1 if "mobile" in modes_list else 0,
    }


def source_allowed_for_modes(source: str, modes_list: List[str]) -> bool:
    if not modes_list:
        return True
    source_lc = str(source).strip().lower()
    allowed: set[str] = set()
    for m in modes_list:
        allowed |= MODE_SOURCE_MAP.get(m, set())
    return source_lc in allowed
