"""
Server-side smart alert filtering, cooldowns, clustering, and evidence helpers.

Used by ``app.py`` ``POST /api/alert`` and ``POST /api/alert/image`` to reduce
dashboard noise while preserving high-confidence incidents.
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional, Tuple

from alert_presenter import human_cluster_summary_line

# Per-type rules: confidence floor, photo required for accept, mobile push, min seconds between *stored* incidents.
CRITICAL_ALERT_RULES: Dict[str, Dict[str, Any]] = {
    "NO_FACE": {
        "min_confidence": 0.70,
        "requires_photo": True,
        "auto_mobile_alert": True,
        "max_cooldown": 10,
    },
    "NO_FACE_CONFIRMED": {
        "min_confidence": 0.70,
        "requires_photo": True,
        "auto_mobile_alert": True,
        "max_cooldown": 10,
    },
    "CAMERA_HIDDEN": {
        "min_confidence": 0.50,
        "requires_photo": True,
        "auto_mobile_alert": True,
        "max_cooldown": 8,
    },
    "MULTI_FACE": {
        "min_confidence": 0.65,
        "requires_photo": True,
        "auto_mobile_alert": True,
        "max_cooldown": 15,
    },
    "MOBILE_DEVICE": {
        "min_confidence": 0.50,
        "requires_photo": False,
        "auto_mobile_alert": True,
        "max_cooldown": 5,
    },
    "EXTRA_DEVICE": {
        "min_confidence": 0.45,
        "requires_photo": False,
        "auto_mobile_alert": True,
        "max_cooldown": 4,
    },
    "TABLET_DEVICE": {
        "min_confidence": 0.45,
        "requires_photo": False,
        "auto_mobile_alert": True,
        "max_cooldown": 5,
    },
    "SUSPICIOUS_ELECTRONICS": {
        "min_confidence": 0.45,
        "requires_photo": False,
        "auto_mobile_alert": False,
        "max_cooldown": 8,
    },
    "HIGH_SUSPICION": {
        "min_confidence": 0.60,
        "requires_photo": True,
        "auto_mobile_alert": False,
        "max_cooldown": 20,
    },
    "GAZE_AWAY": {
        "min_confidence": 0.60,
        "requires_photo": False,
        "auto_mobile_alert": True,
        "max_cooldown": 30,
    },
    "HEAD_MOVEMENT": {
        "min_confidence": 0.70,
        "requires_photo": False,
        "auto_mobile_alert": False,
        "max_cooldown": 60,
    },
}

DEFAULT_ALERT_RULE: Dict[str, Any] = {
    "min_confidence": 0.55,
    "requires_photo": False,
    "auto_mobile_alert": False,
    "max_cooldown": 20,
}

# Screen / OS monitor (teammate): free-text ``type``, push to mobile, no photo required.
ONLINE_MONITOR_ALERT_RULE: Dict[str, Any] = {
    "min_confidence": 0.25,
    "requires_photo": False,
    "auto_mobile_alert": True,
    "max_cooldown": 6,
}

# External teammate integrations (screen / object detector): same relaxed rules as pipeline.
TEAMMATE_ALERT_SOURCES: frozenset[str] = frozenset(
    {
        "online_monitor",
        "object_detector",
        "screen_monitor",
        "os_monitor",
        "screen_monitoring",
        "chatgpt_detector",
        "cctv",
        "detector",
    }
)

# Sources that originate from the on-device CV pipeline (suspicion-as-confidence, optional JPEG).
PIPELINE_SOURCES: frozenset[str] = frozenset(
    {
        "detector",
        "gaze_tracking",
        "webcam",
        "camera",
        "cv",
        "cctv",
        "iot",
        "mobile_stream",
    }
) | TEAMMATE_ALERT_SOURCES

MOBILE_ALERT_MESSAGES: Dict[str, str] = {
    "NO_FACE": "CAMERA BLOCKED — Uncover the camera immediately.",
    "NO_FACE_CONFIRMED": "FACE NOT DETECTED — Return to the camera view.",
    "CAMERA_HIDDEN": "CAMERA OCCLUDED — Show your face to the camera.",
    "MULTI_FACE": "MULTIPLE PEOPLE — Only you should be visible.",
    "MOBILE_DEVICE": "PHONE DETECTED — Put away all devices.",
    "EXTRA_DEVICE": "UNAUTHORIZED OBJECT — Remove it from the desk.",
    "TABLET_DEVICE": "SECOND SCREEN / TABLET — Use only the exam device.",
    "SUSPICIOUS_ELECTRONICS": "SUSPICIOUS ELECTRONICS — Clear your workspace.",
    "HIGH_SUSPICION": "HIGH RISK — Return attention to the exam.",
    "GAZE_AWAY": "LOOKING AWAY — Keep your eyes on the screen.",
    "HEAD_MOVEMENT": "HEAD MOVEMENT — Stay centred in frame.",
}


def severity_tier_for_alert(alert_type: str, severity: str) -> str:
    """
    Coarse tier for mobile overlay / UX (WARNING < HIGH < CRITICAL).

    Falls back to the HTTP ``severity`` string when the type is unknown.
    """
    t = str(alert_type).strip().upper()
    table: Dict[str, str] = {
        "NO_FACE": "CRITICAL",
        "NO_FACE_CONFIRMED": "CRITICAL",
        "CAMERA_HIDDEN": "CRITICAL",
        "MULTI_FACE": "CRITICAL",
        "MOBILE_DEVICE": "CRITICAL",
        "EXTRA_DEVICE": "CRITICAL",
        "TABLET_DEVICE": "CRITICAL",
        "HIGH_SUSPICION": "HIGH",
        "GAZE_AWAY": "HIGH",
        "HEAD_MOVEMENT": "HIGH",
        "PARTIAL_OCCLUSION": "WARNING",
        "SUSPICIOUS_ELECTRONICS": "WARNING",
    }
    if t in table:
        return table[t]
    sev = str(severity).strip().lower()
    if sev == "critical":
        return "CRITICAL"
    if sev in ("high", "medium"):
        return "HIGH"
    if sev in ("low", "warning", "info"):
        return "WARNING"
    return "HIGH"


def rule_for_type(alert_type: str, source: str = "") -> Dict[str, Any]:
    src = (source or "").strip().lower()
    if src in TEAMMATE_ALERT_SOURCES:
        return dict(ONLINE_MONITOR_ALERT_RULE)
    return CRITICAL_ALERT_RULES.get(str(alert_type).strip().upper(), DEFAULT_ALERT_RULE)


def _parse_ts_iso(ts: str) -> float:
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return time.time()


def save_base64_jpeg(
    b64_data: str,
    *,
    dest_dir: str,
    student_id: str,
    alert_type: str,
) -> Optional[str]:
    """Decode JPEG/PNG base64, write under ``dest_dir``, return ``/static/screenshots/...`` URL or None."""
    if not b64_data or not isinstance(b64_data, str):
        return None
    raw = b64_data.strip()
    if raw.startswith("data:"):
        raw = raw.split(",", 1)[-1]
    try:
        blob = base64.b64decode(raw, validate=False)
    except Exception:
        return None
    if len(blob) < 256:
        return None
    # Sniff JPEG / PNG
    ext = "jpg"
    if blob[:8] == b"\x89PNG\r\n\x1a\n":
        ext = "png"
    safe_sid = re.sub(r"[^a-zA-Z0-9_-]+", "_", student_id)[:40]
    safe_type = re.sub(r"[^a-zA-Z0-9_-]+", "_", alert_type)[:40]
    fname = f"{safe_sid}_{safe_type}_{uuid.uuid4().hex[:10]}.{ext}"
    os.makedirs(dest_dir, exist_ok=True)
    path = os.path.join(dest_dir, fname)
    try:
        with open(path, "wb") as f:
            f.write(blob)
    except OSError:
        return None
    return f"/static/screenshots/{fname}"


@dataclass
class _PendingCluster:
    student_id: str
    alert_type: str
    source: str
    severity: str
    exam_id: Optional[int]
    first_ts: float
    last_ts: float
    occurrences: int
    max_confidence: float
    detail_last: str
    image_url: Optional[str]


class AlertClusterer:
    """
    Groups consecutive same (student_id, type) alerts within ``window_sec`` into one incident.

    Inserts a DB row only when a cluster *finalizes* (gap > window or ``finalize_all``).
    """

    def __init__(self, window_sec: float = 30.0) -> None:
        self.window_sec = float(window_sec)
        self._pending: Dict[Tuple[str, str], _PendingCluster] = {}
        self._last_stored_mono: Dict[Tuple[str, str], float] = {}

    def reset_pending(self) -> None:
        """Drop in-memory clusters without writing to the database (e.g. new exam start)."""
        self._pending.clear()
        self._last_stored_mono.clear()

    def _key(self, student_id: str, alert_type: str) -> Tuple[str, str]:
        return (student_id, str(alert_type).strip().upper())

    def _cooldown_allows_new_cluster(self, key: Tuple[str, str], cooldown_sec: float, now_mono: float) -> bool:
        last = self._last_stored_mono.get(key)
        if last is None:
            return True
        return (now_mono - last) >= float(cooldown_sec)

    def _finalize_pending(
        self,
        key: Tuple[str, str],
        insert_fn: Callable[..., int],
    ) -> Optional[Dict[str, Any]]:
        p = self._pending.pop(key, None)
        if p is None:
            return None
        duration = max(0.0, p.last_ts - p.first_ts)
        human = human_cluster_summary_line(p.alert_type, p.occurrences, duration)
        detail_obj = {
            "cluster": True,
            "occurrences": p.occurrences,
            "duration_sec": round(duration, 2),
            "max_confidence": round(p.max_confidence, 4),
            "summary": human,
            "summary_technical": f"{p.occurrences} occurrence(s) over {duration:.1f}s",
        }
        try:
            base = json.loads(p.detail_last) if p.detail_last.strip().startswith("{") else {}
            if not isinstance(base, dict):
                base = {}
        except Exception:
            base = {}
        base.update(detail_obj)
        detail_str = json.dumps(base, separators=(",", ":"), default=str)[:12000]

        alert_id = insert_fn(
            source=p.source,
            student_id=p.student_id,
            typ=p.alert_type,
            severity=p.severity,
            detail=detail_str,
            confidence=min(1.0, p.max_confidence),
            exam_id=p.exam_id,
            image_url2=p.image_url,
            occurrences=p.occurrences,
            duration_sec=duration,
        )
        self._last_stored_mono[key] = time.monotonic()
        return {
            "status": "incident_finalized",
            "alert_id": alert_id,
            "occurrences": p.occurrences,
            "duration_sec": duration,
        }

    def feed(
        self,
        *,
        student_id: str,
        alert_type: str,
        source: str,
        severity: str,
        detail: str,
        confidence: float,
        exam_id: Optional[int],
        image_url: Optional[str],
        created_at_iso: str,
        insert_fn: Callable[..., int],
        cooldown_sec: float,
    ) -> Dict[str, Any]:
        """
        Process one normalized alert after quality filters passed.

        ``insert_fn`` must insert one row and return ``alert_id``.
        """
        now = _parse_ts_iso(created_at_iso)
        now_mono = time.monotonic()
        key = self._key(student_id, alert_type)
        finalized: Optional[Dict[str, Any]] = None

        pend = self._pending.get(key)
        if pend is not None and (now - pend.last_ts) > self.window_sec:
            finalized = self._finalize_pending(key, insert_fn)

        pend = self._pending.get(key)
        if pend is None:
            if not self._cooldown_allows_new_cluster(key, cooldown_sec, now_mono):
                return {
                    "status": "filtered",
                    "reason": "server_cooldown",
                    "min_interval_sec": cooldown_sec,
                }
            self._pending[key] = _PendingCluster(
                student_id=student_id,
                alert_type=str(alert_type).strip().upper(),
                source=source,
                severity=severity,
                exam_id=exam_id,
                first_ts=now,
                last_ts=now,
                occurrences=1,
                max_confidence=float(confidence),
                detail_last=detail,
                image_url=image_url,
            )
            out: Dict[str, Any] = {"status": "clustering", "occurrences": 1}
            if finalized:
                out.update(finalized)
                out["continued"] = "clustering"
            return out

        pend.last_ts = now
        pend.occurrences += 1
        prev_max = pend.max_confidence
        pend.max_confidence = max(prev_max, float(confidence))
        pend.detail_last = detail
        if image_url and (not pend.image_url or float(confidence) >= prev_max):
            pend.image_url = image_url
        out = {"status": "clustering", "occurrences": pend.occurrences}
        if finalized:
            out.update(finalized)
            out["continued"] = "clustering"
        return out

    def finalize_all(self, insert_fn: Callable[..., int]) -> list[Dict[str, Any]]:
        """Flush all pending clusters (e.g. exam end)."""
        out: list[Dict[str, Any]] = []
        for key in list(self._pending.keys()):
            r = self._finalize_pending(key, insert_fn)
            if r:
                out.append(r)
        return out


def apply_quality_filters(
    *,
    alert_type: str,
    confidence: float,
    has_evidence_image: bool,
    exam_is_active: bool,
    require_active_exam: bool = False,
    source: str = "",
) -> Tuple[bool, str, Dict[str, Any]]:
    """
    Returns (ok, reason_code, rule_dict).

    ``exam_is_active`` means an exam row with status ``active`` exists.
    When ``require_active_exam`` is False (default), alerts are accepted outside
    an active exam so CCTV / detector integrations still reach the dashboard.

    ``PIPELINE_SOURCES`` relaxes confidence and optional-screenshot rules because
    ``dashboard_bridge`` encodes model certainty as suspicion_score/100, not a
    calibrated detector probability.
    """
    if require_active_exam and not exam_is_active:
        return False, "exam_not_active", {}

    rule = rule_for_type(alert_type, source)
    src = (source or "").strip().lower()
    conf = float(confidence)
    if src in PIPELINE_SOURCES:
        conf = max(conf, float(rule["min_confidence"]))

  # Use a small tolerance so boosted pipeline confidence (conf == min_confidence) is accepted.
    if conf + 1e-9 < float(rule["min_confidence"]):
        return False, "below_threshold", rule

    need_photo = bool(rule.get("requires_photo"))
    if src in {"webcam", "mobile_stream", "camera", "cv"}:
        need_photo = True
    elif src in PIPELINE_SOURCES:
        need_photo = False
    if need_photo and not has_evidence_image:
        return False, "photo_required", rule
    return True, "", rule
