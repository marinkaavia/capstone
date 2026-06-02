"""
Human-readable alert copy for dashboards, mobile push text, and clustered summaries.

Raw ``detail`` JSON strings are preserved; presentation fields are additive for APIs.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, Optional, Tuple

# type -> (title, description template with {duration}, {occurrences}, recommended action, tier)
_COPY: Dict[str, Tuple[str, str, str, str]] = {
    "NO_FACE": (
        "Student missing from camera",
        "No face was detected for about {duration}.",
        "Verify the student is present and facing the camera.",
        "HIGH",
    ),
    "NO_FACE_CONFIRMED": (
        "Student missing from camera",
        "No face was detected for about {duration}.",
        "Verify the student is present and facing the camera.",
        "HIGH",
    ),
    "CAMERA_HIDDEN": (
        "Camera obstructed or covered",
        "The camera view was blocked or unclear for about {duration}.",
        "Ask the student to uncover the camera and show their face clearly.",
        "CRITICAL",
    ),
    "MULTI_FACE": (
        "Multiple people in frame",
        "More than one person appeared in the camera for about {duration}.",
        "Confirm only the registered student is in view.",
        "CRITICAL",
    ),
    "MOBILE_DEVICE": (
        "Possible phone or handheld device",
        "A mobile phone or similar device may have been visible for about {duration}.",
        "Ask the student to put away phones and unauthorised devices.",
        "CRITICAL",
    ),
    "EXTRA_DEVICE": (
        "Unauthorised object detected",
        "An object that may not be allowed was visible for about {duration}.",
        "Ask the student to clear unapproved items from the desk.",
        "CRITICAL",
    ),
    "TABLET_DEVICE": (
        "Second screen or tablet",
        "A tablet or second screen may have been visible for about {duration}.",
        "Confirm the student uses only the approved exam device.",
        "CRITICAL",
    ),
    "GAZE_AWAY": (
        "Looking away from the screen",
        "The student may have looked away from the exam for about {duration}.",
        "Remind the student to keep eyes on the exam content.",
        "HIGH",
    ),
    "LOOKING_AWAY": (
        "Looking away from the screen",
        "The student may have looked away from the exam for about {duration}.",
        "Remind the student to keep eyes on the exam content.",
        "HIGH",
    ),
    "LOOKING_AWAY_LONG": (
        "Extended time looking away",
        "The student looked away from the screen for an extended period (about {duration}).",
        "Review whether distraction or misconduct occurred.",
        "HIGH",
    ),
    "HEAD_MOVEMENT": (
        "Excessive head movement",
        "Unusually large or repeated head movement was detected for about {duration}.",
        "Check that the student is seated normally and not evading monitoring.",
        "HIGH",
    ),
    "HIGH_SUSPICION": (
        "Elevated risk score",
        "Several proctoring signals combined to raise the suspicion score over about {duration}.",
        "Review recent alerts and live video for this student.",
        "HIGH",
    ),
    "SUSPICIOUS_ELECTRONICS": (
        "Suspicious electronics",
        "Electronics that may not belong in the exam were seen for about {duration}.",
        "Ask the student to remove unapproved electronics from view.",
        "WARNING",
    ),
    "CHEATING_DETECTED": (
        "Possible cheating detected",
        "Suspicious behaviour was observed on CCTV for about {duration}.",
        "Review the recording and speak with the student if needed.",
        "HIGH",
    ),
}


def _fmt_duration(seconds: float) -> str:
    s = max(0.0, float(seconds or 0.0))
    if s <= 0.05:
        return "a brief moment"
        return "less than a second"
    if s < 90:
        return f"{s:.0f} seconds"
    m = int(s // 60)
    sec = int(round(s - m * 60))
    if m == 1 and sec == 0:
        return "about 1 minute"
    if sec == 0:
        return f"about {m} minutes"
    return f"about {m} minute(s) and {sec} seconds"


def _parse_detail(detail: Optional[str]) -> Dict[str, Any]:
    if not detail or not isinstance(detail, str):
        return {}
    t = detail.strip()
    if not t.startswith("{"):
        return {}
    try:
        obj = json.loads(t)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _duration_from_row(detail_obj: Dict[str, Any], duration_field: Any) -> float:
    for key in ("duration_sec", "duration", "window_sec"):
        v = detail_obj.get(key)
        if isinstance(v, (int, float)):
            return float(v)
    try:
        return float(duration_field or 0.0)
    except (TypeError, ValueError):
        return 0.0


def presentation_for_stored_alert(
    *,
    alert_type: str,
    severity: str,
    detail: str,
    occurrences: Any = 1,
    duration: Any = 0.0,
    created_at: Optional[str] = None,
) -> Dict[str, Any]:
    """Return UI-oriented fields (additive; safe for JSON APIs)."""
    original_type = str(alert_type or "").strip() or "Alert"
    typ_key = original_type.upper()
    detail_obj = _parse_detail(detail)
    dur = _duration_from_row(detail_obj, duration)
    occ = int(occurrences or 1)
    duration_human = _fmt_duration(dur)

    entry = _COPY.get(typ_key)
    if entry is None:
        hint = None
        if isinstance(detail_obj, dict):
            hint = detail_obj.get("message") or detail_obj.get("trigger")
        if not hint and detail and not str(detail).strip().startswith("{"):
            hint = str(detail).strip()
        title = original_type if len(original_type) <= 200 else original_type[:197] + "…"
        prim = (hint or original_type)[:900]
        sev_l = str(severity).lower()
        tier = (
            "CRITICAL"
            if sev_l == "critical"
            else "HIGH"
            if sev_l in ("high", "medium")
            else "WARNING"
        )
        desc = f"{prim} (About {duration_human}.)"
        if occ > 1:
            desc = f"{desc} ({occ} related events in one incident.)"
        action = "Review the alert and contact the student if needed."
        time_line = ""
        if created_at:
            try:
                ts = created_at.replace("Z", "+00:00")
                dt = datetime.fromisoformat(ts)
                time_line = dt.strftime("%b %d, %Y · %I:%M %p")
            except Exception:
                time_line = str(created_at)
        return {
            "display_title": title,
            "display_description": desc,
            "display_severity_tier": tier,
            "display_action": action,
            "display_duration_human": duration_human,
            "display_occurrences": occ,
            "display_time_local": time_line,
        }

    title, desc_tpl, action, tier = entry
    if str(severity).lower() == "critical" and tier != "CRITICAL":
        tier = "CRITICAL"
    desc = desc_tpl.format(duration=duration_human, occurrences=occ)
    if occ > 1:
        desc = f"{desc} (logged as {occ} related events in one incident.)"

    time_line = ""
    if created_at:
        try:
            ts = created_at.replace("Z", "+00:00")
            dt = datetime.fromisoformat(ts)
            time_line = dt.strftime("%b %d, %Y · %I:%M %p")
        except Exception:
            time_line = str(created_at)

    return {
        "display_title": title,
        "display_description": desc,
        "display_severity_tier": tier,
        "display_action": action,
        "display_duration_human": duration_human,
        "display_occurrences": occ,
        "display_time_local": time_line,
    }


def human_cluster_summary_line(alert_type: str, occurrences: int, duration_sec: float) -> str:
    """One-line human summary for clustered DB rows / logs."""
    pres = presentation_for_stored_alert(
        alert_type=alert_type,
        severity="critical",
        detail=json.dumps({"duration_sec": duration_sec}),
        occurrences=occurrences,
        duration=duration_sec,
        created_at=None,
    )
    base = pres["display_description"].replace("  ", " ").strip()
    if occurrences > 1:
        return f"{pres['display_title']}: {base}"
    return f"{pres['display_title']} — {base}"


def mobile_push_body(alert_type: str, detail: str) -> str:
    """Short body for Socket.IO ``critical_alert`` (teacher-facing wording, one line)."""
    o = str(alert_type or "").strip()
    if o.upper() in _COPY:
        p = presentation_for_stored_alert(
            alert_type=alert_type,
            severity="high",
            detail=detail,
            occurrences=1,
            duration=0.0,
            created_at=None,
        )
        msg = f"{p['display_title']}: {p['display_description']}"
    else:
        d = _parse_detail(detail)
        extra = ""
        if isinstance(d, dict):
            extra = str(d.get("trigger") or d.get("risk_score") or "").strip()
        tail = f" ({extra})" if extra else ""
        msg = (o + tail)[:220]
        if len(msg) > 220:
            msg = msg[:217] + "…"
        return msg
    if len(msg) > 220:
        return msg[:217] + "…"
    return msg
