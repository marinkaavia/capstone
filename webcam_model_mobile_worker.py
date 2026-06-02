"""
Mobile frames → ``webcam_model_share`` (unchanged) → ``POST /api/alert``.

Only connects ``/mobile`` JPEGs to ``WebcamCheatingDetector.analyze_after_inactivity``
by substituting the mobile frame for ``_capture_frame``.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import sys
import time
import traceback
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger("examshield.webcam_model")

_no_frame_log_last = 0.0
_tick_count = 0


def _project_root() -> str:
    return os.path.dirname(os.path.abspath(__file__))


def _package_root() -> str:
    env = os.environ.get("WEBCAM_MODEL_SHARE_PATH", "").strip()
    if env:
        return os.path.abspath(env)
    return os.path.join(_project_root(), "webcam_model_share")


def webcam_model_share_configured() -> bool:
    root = _package_root()
    return os.path.isdir(root) and os.path.isdir(os.path.join(root, "app"))


def _app_dir() -> str:
    app_dir = os.path.join(_package_root(), "app")
    if not os.path.isdir(app_dir):
        raise RuntimeError(f"webcam_model_share missing app/: {app_dir}")
    return app_dir


def _run_model_on_frame(detector: Any, frame: Any) -> Dict[str, Any]:
    from webcam_detection import _empty_result  # noqa: WPS433

    if frame is None:
        return _empty_result("mobile_frame")

    mobile_bgr = frame.copy()
    original = detector._capture_frame

    def _capture_mobile(_cv2):
        return mobile_bgr

    detector._capture_frame = _capture_mobile
    try:
        return detector.analyze_after_inactivity(trigger="mobile_frame")
    finally:
        detector._capture_frame = original


def _alert_type(result: Dict[str, Any]) -> str:
    if result.get("camera_error"):
        return "CAMERA_HIDDEN"
    if not result.get("student_visible", True):
        return "NO_FACE_CONFIRMED"
    if result.get("phone_detected"):
        return "MOBILE_DEVICE"
    return "CAMERA_HIDDEN"


def _should_alert(result: Dict[str, Any]) -> bool:
    points = int(result.get("risk_score", 0) or 0)
    if points <= 0:
        return False
    if result.get("phone_detected") or result.get("camera_error"):
        return True
    if not result.get("student_visible", True):
        return True
    return False


def _build_alert(student_id: str, result: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not _should_alert(result):
        return None

    points = int(result.get("risk_score", 0) or 0)
    confidence = min(1.0, points / 10.0)
    if result.get("phone_detected") and result.get("phone_confidence"):
        confidence = float(result["phone_confidence"])

    evidence_path = result.get("evidence_image") or ""
    if not evidence_path or not os.path.isfile(evidence_path):
        logger.warning(
            "webcam_model: no evidence file student=%s path=%r",
            student_id,
            evidence_path,
        )
        return None

    try:
        with open(evidence_path, "rb") as f:
            raw_b64 = base64.b64encode(f.read()).decode("ascii")
    except OSError as ex:
        logger.warning("webcam_model: read evidence failed %s: %s", evidence_path, ex)
        return None

    data_url = f"data:image/jpeg;base64,{raw_b64}"
    severity = "high" if points >= 5 else "medium"
    return {
        "source": os.environ.get("PROCTOR_ALERT_SOURCE", "webcam").strip() or "webcam",
        "student_id": student_id,
        "type": _alert_type(result),
        "severity": severity,
        "detail": json.dumps(result, default=str)[:12000],
        "confidence": round(confidence, 4),
        "screenshot": data_url,
        "image_base64": raw_b64,
    }


def _post_alert(payload: Dict[str, Any]) -> Dict[str, Any]:
    from examshield_ingest_hooks import ingest_alert_dict, ingest_ready
    from examshield_payload import normalize_alert_payload_before_validate

    norm = normalize_alert_payload_before_validate(dict(payload))
    if not ingest_ready():
        logger.error("webcam_model: ingest_not_ready — alert dropped type=%s", norm.get("type"))
        return {"status": "error", "reason": "ingest_not_ready"}

    code, body = ingest_alert_dict(norm)
    out = {**body, "http_code": code}
    if body.get("status") == "accepted":
        logger.info(
            "webcam_model: DB alert inserted id=%s type=%s student=%s",
            body.get("alert_id"),
            norm.get("type"),
            norm.get("student_id"),
        )
    elif body.get("status") == "filtered":
        logger.warning(
            "webcam_model: alert filtered type=%s student=%s reason=%s",
            norm.get("type"),
            norm.get("student_id"),
            body.get("reason"),
        )
    return out


def run_mobile_webcam_model_loop(
    *,
    mobile_frame_buffer,
    mobile_student_id: Optional[str] = None,
    debug_emit: Optional[Callable[[dict], None]] = None,
) -> None:
    from mobile_pipeline_status import record_error, record_ingest, record_tick, record_worker_start

    app_dir = _app_dir()
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)

    record_worker_start("webcam_model_share")
    interval = max(0.5, float(os.environ.get("WEBCAM_MODEL_CHECK_INTERVAL_S", "1")))
    detector = None

    logger.info(
        "webcam_model: START root=%s app_dir=%s interval=%.1fs",
        _package_root(),
        app_dir,
        interval,
    )

    global _no_frame_log_last, _tick_count

    while True:
        try:
            sids = mobile_frame_buffer.list_fresh_student_ids()
            if mobile_student_id:
                sids = [mobile_student_id]
            elif not sids:
                sid = mobile_frame_buffer.get_last_student_id()
                sids = [sid] if sid else []

            if not sids:
                now = time.monotonic()
                if now - _no_frame_log_last >= 15.0:
                    logger.info("webcam_model: waiting for /mobile frames")
                    _no_frame_log_last = now
                time.sleep(min(0.5, interval))
                continue

            if detector is None:
                prev = os.getcwd()
                try:
                    os.chdir(app_dir)
                    from webcam_detection import WebcamCheatingDetector  # noqa: WPS433

                    detector = WebcamCheatingDetector(config={"save_training_samples": False})
                    paths = detector._model_paths()
                    loaded = [p for p, _ in paths if os.path.isfile(p)]
                    missing = [p for p, _ in paths if not os.path.isfile(p)]
                    logger.info(
                        "webcam_model: MODEL LOADED cwd=%s loaded=%s missing=%s",
                        os.getcwd(),
                        loaded,
                        missing,
                    )
                finally:
                    os.chdir(prev)

            prev = os.getcwd()
            try:
                os.chdir(app_dir)
                for sid in sids:
                    pack = mobile_frame_buffer.get_bgr_copy(sid)
                    if not pack:
                        continue

                    t0 = time.monotonic()
                    result = _run_model_on_frame(detector, pack["bgr"])
                    infer_ms = int((time.monotonic() - t0) * 1000)
                    _tick_count += 1

                    risk = result.get("risk_score")
                    phone = result.get("phone_detected")
                    conf = result.get("phone_confidence")
                    box = result.get("phone_box")
                    visible = result.get("student_visible")
                    evidence = result.get("evidence_image")

                    record_tick(
                        student_ids=sids,
                        analysis={
                            "student_id": sid,
                            "risk_score": risk,
                            "phone_detected": phone,
                            "phone_confidence": conf,
                            "infer_ms": infer_ms,
                        },
                    )

                    if _tick_count <= 3 or phone or (risk and int(risk) > 0) or _tick_count % 10 == 0:
                        logger.info(
                            "webcam_model: INFERENCE student=%s ms=%s risk=%s phone=%s conf=%s "
                            "visible=%s box=%s evidence=%s",
                            sid,
                            infer_ms,
                            risk,
                            phone,
                            conf,
                            visible,
                            box,
                            evidence,
                        )

                    if debug_emit:
                        preview: Dict[str, Any] = {
                            "student_id": sid,
                            "risk_score": risk,
                            "phone_detected": phone,
                            "phone_confidence": conf,
                            "infer_ms": infer_ms,
                        }
                        if evidence and os.path.isfile(evidence):
                            try:
                                with open(evidence, "rb") as f:
                                    preview["annotated_frame"] = (
                                        "data:image/jpeg;base64,"
                                        + base64.b64encode(f.read()).decode("ascii")
                                    )
                            except OSError:
                                pass
                        try:
                            debug_emit(preview)
                        except Exception:
                            pass

                    alert = _build_alert(sid, result)
                    if not alert:
                        continue

                    logger.info(
                        "webcam_model: ALERT CANDIDATE student=%s type=%s conf=%.3f evidence_bytes=%s",
                        sid,
                        alert["type"],
                        alert["confidence"],
                        len(alert.get("image_base64") or ""),
                    )

                    body = _post_alert(alert)
                    record_ingest(
                        str(body.get("status", "")),
                        alert_id=body.get("alert_id"),
                        detail=body.get("reason"),
                    )
            finally:
                os.chdir(prev)

        except Exception as ex:
            record_error(traceback.format_exc())
            logger.exception("webcam_model: loop error")

        time.sleep(interval)
