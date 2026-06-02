"""
Start background worker: ``/mobile`` frames → ``webcam_model_share`` → ``/api/alert``.

Disable with ``MOBILE_AI_PIPELINE=0``.
"""

from __future__ import annotations

import logging
import os
import threading
import time

logger = logging.getLogger(__name__)

_started = False
_start_lock = threading.Lock()
_ingest_throttle = {"t": 0.0, "n": 0}


def _default_model_root() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "webcam_model_share")


def _model_root() -> str:
    path = os.environ.get("WEBCAM_MODEL_SHARE_PATH", "").strip()
    if not path:
        path = _default_model_root()
        os.environ.setdefault("WEBCAM_MODEL_SHARE_PATH", path)
    return os.path.abspath(path)


def log_mobile_frame_network_ingest(student_id: str, decode_ok: bool) -> None:
    now = time.monotonic()
    _ingest_throttle["n"] += 1
    if now - _ingest_throttle["t"] >= 2.0:
        logger.info(
            "mobile_frame: student=%s decode_ok=%s frames_last_2s=%s",
            student_id,
            decode_ok,
            _ingest_throttle["n"],
        )
        _ingest_throttle["t"] = now
        _ingest_throttle["n"] = 0


def mobile_ai_pipeline_explicitly_disabled() -> bool:
    return os.environ.get("MOBILE_AI_PIPELINE", "").strip().lower() in (
        "0",
        "false",
        "no",
        "off",
        "disabled",
        "disable",
    )


def webcam_model_share_configured() -> bool:
    root = _model_root()
    return os.path.isdir(root) and os.path.isdir(os.path.join(root, "app"))


def _spawn_worker(*, socketio_module) -> None:
    global _started
    with _start_lock:
        if _started:
            return
        _started = True

    def _target() -> None:
        from frame_receiver import get_mobile_frame_buffer
        from webcam_model_mobile_worker import run_mobile_webcam_model_loop

        if not webcam_model_share_configured():
            logger.error(
                "MOBILE_AI_PIPELINE=1 but webcam_model_share not found at %s",
                _model_root(),
            )
            return

        os.environ.setdefault("PROCTOR_ALERT_SOURCE", "webcam")
        buf = get_mobile_frame_buffer()
        strict = os.environ.get("MOBILE_AI_STRICT_STUDENT_ID", "").strip() or None

        def _debug_emit(payload: dict) -> None:
            if socketio_module is None:
                return
            try:
                sid = str(payload.get("student_id", "")).strip()
                if sid:
                    socketio_module.emit("mobile_ai_debug", payload, room=f"student_{sid}")
                frame = payload.get("annotated_frame")
                if sid and frame:
                    socketio_module.emit(
                        "mobile_ai_preview",
                        {"student_id": sid, "frame": frame},
                        broadcast=True,
                    )
            except Exception:
                pass

        logger.info("Mobile AI: webcam_model_share at %s", _model_root())
        run_mobile_webcam_model_loop(
            mobile_frame_buffer=buf,
            mobile_student_id=strict,
            debug_emit=_debug_emit,
        )

    threading.Thread(target=_target, name="ExamShieldMobileAI", daemon=True).start()
    logger.info("Mobile AI worker thread started.")


def ensure_mobile_ai_worker_started(*, socketio_module) -> None:
    if not mobile_ai_pipeline_explicitly_disabled():
        _spawn_worker(socketio_module=socketio_module)


def start_mobile_ai_worker_if_enabled(*, socketio_module) -> None:
    if mobile_ai_pipeline_explicitly_disabled():
        logger.info("Mobile AI off (MOBILE_AI_PIPELINE=%r).", os.environ.get("MOBILE_AI_PIPELINE"))
        return
    _spawn_worker(socketio_module=socketio_module)
