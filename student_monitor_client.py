#!/usr/bin/env python3
import argparse
import json
import random
import sys
import time
import urllib.error
import urllib.request


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Student monitor client (reference prototype)")
    parser.add_argument("--server-base-url", default="http://127.0.0.1:5050", help="Flask server base URL")
    parser.add_argument("--student-id", required=True, help="Student ID (e.g., S001)")
    parser.add_argument("--password", required=True, help="Student password (use password123 for demo)")
    return parser.parse_args()


def post_json(url: str, body: dict) -> dict:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            txt = resp.read().decode("utf-8", errors="replace")
            return json.loads(txt) if txt else {}
    except urllib.error.HTTPError as exc:
        txt = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {txt[:400]}")


def get_json(url: str) -> dict:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            txt = resp.read().decode("utf-8", errors="replace")
            return json.loads(txt) if txt else {}
    except urllib.error.HTTPError as exc:
        txt = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {txt[:400]}")


SEVERITIES = ["low", "medium", "high", "critical"]

# These are placeholder detections so the end-to-end pipeline is visible.
SCREEN_ALERT_POOL = [
    ("copy_paste", "medium", "Ctrl+C -> Ctrl+V within 4s", 0.9),
    ("tab_switch", "high", "Rapid window switching detected", 0.86),
    ("phone", "critical", "Phone detected near desk", 0.92),
    ("away_from_exam_page", "medium", "Away from exam page for 5+ seconds", 0.78),
]

WEBCAM_ALERT_POOL = [
    ("head_rotation", "medium", "Looking away from screen", 0.8),
    ("phone", "critical", "Phone detected in webcam view", 0.93),
    ("face_down", "high", "Face down / out of view for too long", 0.87),
]


def send_alert(server_base_url: str, student_id: str, exam_id: int, source: str, alert_type: str, severity: str, detail: str, confidence: float) -> None:
    payload = {
        "source": source,
        "student_id": student_id,
        "type": alert_type,
        "severity": severity,
        "detail": detail,
        "confidence": float(confidence),
        "exam_id": int(exam_id),
    }
    post_json(server_base_url.rstrip("/") + "/api/alert", payload)


def poll_until_active(server_base_url: str, poll_ms: int = 2000) -> dict:
    while True:
        exam_resp = get_json(server_base_url.rstrip("/") + "/api/exam/active")
        if exam_resp.get("status") == "active" and exam_resp.get("exam") and exam_resp["exam"].get("id"):
            return exam_resp
        time.sleep(poll_ms / 1000.0)


def run_screen_monitor_loop(server_base_url: str, student_id: str, exam_id: int) -> None:
    print("[info] Screen monitoring loop started (placeholder). Ctrl+C to stop.")
    while True:
        alert_type, severity, detail, conf = random.choice(SCREEN_ALERT_POOL)
        source = "screen"
        send_alert(
            server_base_url=server_base_url,
            student_id=student_id,
            exam_id=exam_id,
            source=source,
            alert_type=alert_type,
            severity=severity,
            detail=detail,
            confidence=conf,
        )
        time.sleep(3)


def run_webcam_monitor_loop(server_base_url: str, student_id: str, exam_id: int) -> None:
    print("[info] Webcam monitoring loop started (placeholder). Ctrl+C to stop.")
    while True:
        alert_type, severity, detail, conf = random.choice(WEBCAM_ALERT_POOL)
        source = "webcam"
        send_alert(
            server_base_url=server_base_url,
            student_id=student_id,
            exam_id=exam_id,
            source=source,
            alert_type=alert_type,
            severity=severity,
            detail=detail,
            confidence=conf,
        )
        time.sleep(3)


def main() -> int:
    args = parse_args()
    server_base_url = args.server_base_url.rstrip("/")
    student_id = args.student_id
    password = args.password

    try:
        login_resp = post_json(server_base_url + "/api/student/login", {"student_id": student_id, "password": password})
    except Exception as exc:
        print(f"[error] Login failed: {exc}")
        return 2

    token = login_resp.get("token")
    if not token:
        print("[error] Login returned no token.")
        return 2

    print(f"[info] Logged in as {student_id}. Waiting for exam to become active...")
    exam_resp = poll_until_active(server_base_url)
    exam = exam_resp["exam"]
    exam_id = int(exam["id"])

    # Join the exam session for tracking (idempotent).
    try:
        post_json(server_base_url + "/api/student/join", {"exam_id": exam_id, "student_id": student_id})
    except Exception as exc:
        print(f"[warn] join failed (continuing anyway): {exc}")

    mode = str(exam.get("mode") or "").lower()
    allowed_screen = bool(exam.get("allowed_screen", False))
    allowed_camera = bool(exam.get("allowed_camera", False))

    if mode == "cctv":
        print("[info] Exam is in CCTV mode. No monitoring runs on student machine.")
        while True:
            time.sleep(5)
    elif mode == "screen":
        if not allowed_screen:
            print("[info] Screen monitoring is not permitted for this exam. Waiting idle.")
            while True:
                time.sleep(5)
        run_screen_monitor_loop(server_base_url, student_id, exam_id)
    elif mode == "webcam":
        if not allowed_camera:
            print("[info] Webcam monitoring is not permitted for this exam. Waiting idle.")
            while True:
                time.sleep(5)
        run_webcam_monitor_loop(server_base_url, student_id, exam_id)
    else:
        print(f"[error] Unknown exam mode: {mode}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

