"""
Pure helpers for normalizing external alert JSON before validation in ``app.py``.

No Flask or database dependencies — safe to import from tests and scripts.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_severity_for_alert_api(raw: Any) -> str:
    """Map teammate strings like ``LOW | MEDIUM | HIGH`` to a single API severity."""
    s = str(raw or "").lower()
    best_name, best_rank = "medium", 2
    for name, rank in (
        ("critical", 4),
        ("high", 3),
        ("medium", 2),
        ("low", 1),
        ("info", 0),
    ):
        if name in s and rank > best_rank:
            best_name, best_rank = name, rank
    return best_name


def looks_like_embedded_image_string(s: str) -> bool:
    t = str(s or "").strip()
    if len(t) < 80:
        return False
    if t.startswith("data:image"):
        return True
    low = t.lower()
    if low.startswith(("http://", "https://", "file:")):
        return False
    # Reject filesystem paths like /uploads/foo.jpg or C:\path\file.jpg
    if t.startswith(("/", "\\")):
        tail = t.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        if "." in tail and len(t) < 512:
            return False
    elif len(t) > 2 and t[1:3] == ":\\" and t[0].isalpha():
        return False
    # Raw base64 (JPEG often starts with /9j/ — must not be treated as a path)
    return True


def extract_screenshot_b64_from_alert_payload(payload: dict) -> Optional[str]:
    """
    Collect a screenshot/data payload from teammate shapes:

    * ``screenshot`` (data URL or raw base64)
    * ``evidence_image_file.data_base64`` / ``dataBase64`` / ``base64``
    * ``image_base64`` / ``imageBase64``
    Ignores ``evidence_image`` when it is only a local filesystem path.
    """
    if not isinstance(payload, dict):
        return None
    for key in ("screenshot", "image_base64", "imageBase64", "jpeg_base64", "frame_base64"):
        v = payload.get(key)
        if isinstance(v, str) and looks_like_embedded_image_string(v):
            return v.strip()
    ev = payload.get("evidence_image_file")
    if isinstance(ev, dict):
        for key in ("data_base64", "dataBase64", "base64", "content", "image_base64"):
            v = ev.get(key)
            if isinstance(v, str) and v.strip():
                vv = v.strip()
                if vv.startswith("data:image") or len(vv) >= 200:
                    return vv
    return None


def normalize_alert_payload_before_validate(payload: dict) -> dict:
    """Normalize external monitor JSON so it satisfies ``validate_alert_payload``."""
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    sid = str(out.get("student_id", "")).strip()
    if not sid:
        for alt in ("studentId", "StudentID", "studentID"):
            v = out.get(alt)
            if v is not None and str(v).strip():
                out["student_id"] = str(v).strip()
                break
    typ = str(out.get("type", "")).strip()
    if not typ:
        for alt in ("alert_type", "alertType", "event", "title"):
            v = out.get(alt)
            if v is not None and str(v).strip():
                out["type"] = str(v).strip()
                break
    src = str(out.get("source", "")).strip()
    if not src:
        if isinstance(out.get("evidence_image_file"), dict) or out.get("evidence_image"):
            out["source"] = "object_detector"
        else:
            out["source"] = "online_monitor"
    out["severity"] = normalize_severity_for_alert_api(out.get("severity"))
    typ = str(out.get("type", "")).strip()
    det = str(out.get("detail", "")).strip()
    if not det:
        out["detail"] = typ if typ else '{"note":"empty"}'
    if out.get("confidence") is None:
        out["confidence"] = 1.0
    return out
