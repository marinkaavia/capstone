"""Shared runtime status for ``/mobile`` frame → AI → alert pipeline (debugging)."""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, Optional

_lock = threading.Lock()
_state: Dict[str, Any] = {
    "frames_decoded_total": 0,
    "last_frame_student_id": None,
    "last_frame_mono": None,
    "worker_backend": None,
    "worker_started_mono": None,
    "last_tick_mono": None,
    "last_tick_students": [],
    "last_analysis": None,
    "last_ingest_status": None,
    "last_ingest_alert_id": None,
    "last_error": None,
}


def _update(**kwargs: Any) -> None:
    with _lock:
        _state.update(kwargs)


def record_frame_decoded(student_id: str, ok: bool) -> None:
    with _lock:
        if ok:
            _state["frames_decoded_total"] = int(_state.get("frames_decoded_total") or 0) + 1
            _state["last_frame_student_id"] = student_id
            _state["last_frame_mono"] = time.monotonic()
        _state["last_decode_ok"] = ok


def record_worker_start(backend: str) -> None:
    _update(worker_backend=backend, worker_started_mono=time.monotonic(), last_error=None)


def record_tick(*, student_ids: list, analysis: Optional[dict] = None) -> None:
    _update(
        last_tick_mono=time.monotonic(),
        last_tick_students=list(student_ids),
        last_analysis=dict(analysis) if analysis else None,
    )


def record_ingest(status: str, alert_id: Optional[int] = None, detail: Optional[str] = None) -> None:
    _update(
        last_ingest_status=status,
        last_ingest_alert_id=alert_id,
        last_ingest_detail=detail,
    )


def record_error(msg: str) -> None:
    _update(last_error=str(msg)[:500])


def snapshot(buffer_fresh_ids: Optional[list] = None) -> Dict[str, Any]:
    with _lock:
        out = dict(_state)
    now = time.monotonic()
    lfm = out.get("last_frame_mono")
    out["seconds_since_last_frame"] = round(now - lfm, 1) if lfm else None
    ltm = out.get("last_tick_mono")
    out["seconds_since_last_tick"] = round(now - ltm, 1) if ltm else None
    out["buffer_fresh_student_ids"] = list(buffer_fresh_ids or [])
    return out
