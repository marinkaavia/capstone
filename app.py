import base64
import hashlib
import json
import logging
import os
import sqlite3
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, List, Optional

from flask import Flask, jsonify, render_template, request, send_from_directory
from flask_cors import CORS
from flask_socketio import SocketIO, emit, join_room

from alert_presenter import mobile_push_body, presentation_for_stored_alert
from examshield_modes import (
    decode_modes,
    encode_modes,
    modes_to_allowed_flags,
    modes_to_legacy_primary_mode,
    parse_modes_payload,
)
from examshield_payload import (
    extract_screenshot_b64_from_alert_payload,
    normalize_alert_payload_before_validate,
    utc_now_iso,
)
from examshield_ingest_hooks import register_alert_ingest
from professor_auth import ensure_default_professor, register_professor_auth
from smart_alerts import (
    AlertClusterer,
    PIPELINE_SOURCES,
    TEAMMATE_ALERT_SOURCES,
    apply_quality_filters,
    rule_for_type,
    save_base64_jpeg,
    severity_tier_for_alert,
)

logger = logging.getLogger("examshield")

# In-memory mobile device registry
mobile_devices: dict = {}

# Maps SocketIO session ID → student_id for disconnect tracking
_sid_to_student: dict = {}

# SocketIO instance (init_app called inside create_app)
socketio = SocketIO(cors_allowed_origins="*", async_mode="eventlet")


def _sha256_hex(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


# Backward-compatible aliases used throughout create_app().
_utc_now_iso = utc_now_iso
_normalize_alert_payload_before_validate = normalize_alert_payload_before_validate
_extract_screenshot_b64_from_alert_payload = extract_screenshot_b64_from_alert_payload


UPLOADS_DIR = os.path.join(os.path.dirname(__file__), "uploads")
os.makedirs(UPLOADS_DIR, exist_ok=True)
SCREENSHOTS_DIR = os.path.join(os.path.dirname(__file__), "static", "screenshots")
os.makedirs(SCREENSHOTS_DIR, exist_ok=True)

ALLOWED_IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "gif", "webp"}


def _ensure_import_paths() -> None:
    """Project root (frame_receiver, mobile_stream_worker, webcam bridge)."""
    root = os.path.dirname(os.path.abspath(__file__))
    if root not in sys.path:
        sys.path.insert(0, root)


def create_app() -> Flask:
    app = Flask(__name__)

    _ensure_import_paths()

    # Allow browser-based clients to call the API.
    CORS(app, resources={r"/api/*": {"origins": "*"}})

    if not logging.root.handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        )

    socketio.init_app(app)

    # In-memory session state.
    app.config["SESSION_ACTIVE"] = False
    app.config["SESSION_STARTED_AT"] = None

    db_path = os.environ.get(
        "ALERTS_DB_PATH",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "alerts.sqlite3"),
    )
    app.config["ALERTS_DB_PATH"] = db_path

    def connect():
        # Create table on first startup via init_db().
        conn = sqlite3.connect(db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def init_db():
        with connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source TEXT NOT NULL,
                    student_id TEXT NOT NULL,
                    type TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_alerts_created_at ON alerts(created_at DESC);"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_alerts_source ON alerts(source);")

            # ---- Exam session + student auth schema ----
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS exams (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    exam_name TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    allowed_camera INTEGER NOT NULL,
                    allowed_screen INTEGER NOT NULL,
                    modes TEXT,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    ended_at TEXT
                );
                """
            )

            # Migration: add/convert `modes` + state machine status values.
            exam_cols = {r["name"] for r in conn.execute("PRAGMA table_info(exams);").fetchall()}
            if "modes" not in exam_cols:
                conn.execute("ALTER TABLE exams ADD COLUMN modes TEXT;")

            # Normalize legacy statuses.
            conn.execute("UPDATE exams SET status='created' WHERE status='waiting';")

            # Backfill `modes` from legacy single `mode` if needed.
            conn.execute(
                """
                UPDATE exams
                SET modes = mode
                WHERE (modes IS NULL OR modes = '')
                  AND mode IS NOT NULL
                """
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS students (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    student_id TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    name TEXT
                );
                """
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS exam_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    exam_id INTEGER NOT NULL,
                    student_id TEXT NOT NULL,
                    joined_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    UNIQUE(exam_id, student_id)
                );
                """
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS student_status (
                    student_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    last_seen TEXT NOT NULL,
                    online_since TEXT
                );
                """
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS class_roster (
                    student_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    major TEXT
                );
                """
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS professors (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT UNIQUE NOT NULL,
                    password_hash TEXT NOT NULL,
                    display_name TEXT,
                    created_at TEXT NOT NULL
                );
                """
            )
            ensure_default_professor(conn)

            # Migrate alerts table: add missing columns.
            col_names = {r["name"] for r in conn.execute("PRAGMA table_info(alerts);").fetchall()}
            if "exam_id" not in col_names:
                conn.execute("ALTER TABLE alerts ADD COLUMN exam_id INTEGER;")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_alerts_exam_id ON alerts(exam_id);")
            if "image_url" not in col_names:
                conn.execute("ALTER TABLE alerts ADD COLUMN image_url TEXT;")
            if "occurrences" not in col_names:
                conn.execute("ALTER TABLE alerts ADD COLUMN occurrences INTEGER DEFAULT 1;")
            if "duration" not in col_names:
                conn.execute("ALTER TABLE alerts ADD COLUMN duration REAL DEFAULT 0;")

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS exam_session (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    state TEXT NOT NULL,
                    timestamp TEXT NOT NULL
                );
                """
            )

            # Seed 5 demo students if empty.
            student_count = conn.execute("SELECT COUNT(*) AS c FROM students").fetchone()["c"]
            if student_count == 0:
                demo_password_hash = _sha256_hex("password123")
                demo_students = ["S001", "S002", "S003", "S004", "S005"]
                conn.executemany(
                    """
                    INSERT INTO students (student_id, password_hash, name)
                    VALUES (?, ?, ?)
                    """,
                    [(sid, demo_password_hash, sid) for sid in demo_students],
                )

    init_db()
    register_professor_auth(app, connect)

    def _alerts_require_active_exam() -> bool:
        """When true, POST /api/alert rejects unless an exam with status *active* exists."""
        return os.environ.get("EXAMSHIELD_REQUIRE_ACTIVE_EXAM", "0").strip().lower() in (
            "1",
            "true",
            "yes",
        )

    # Smart alert clustering (in-memory); flushed on exam end.
    alert_clusterer = AlertClusterer(window_sec=30.0)

    def _log_exam_session_state(state_label: str) -> None:
        try:
            with connect() as conn:
                conn.execute(
                    "INSERT INTO exam_session (state, timestamp) VALUES (?, ?)",
                    (state_label, _utc_now_iso()),
                )
        except Exception:
            pass

    def trigger_mobile_alert(student_id: str, alert_type: str, severity: str, detail: str, rule: dict) -> None:
        if not rule.get("auto_mobile_alert"):
            logger.info(
                "mobile critical_alert suppressed_rule student=%s type=%s",
                student_id,
                alert_type,
            )
            return
        msg = mobile_push_body(alert_type, detail)
        pres = presentation_for_stored_alert(
            alert_type=str(alert_type),
            severity=str(severity),
            detail=str(detail or ""),
            occurrences=1,
            duration=0.0,
            created_at=None,
        )
        tier = severity_tier_for_alert(alert_type, severity)
        payload = {
            "type": alert_type,
            "severity": severity,
            "severity_tier": tier,
            "message": msg,
            "display_title": pres["display_title"],
            "display_description": pres["display_description"],
            "display_action": pres["display_action"],
            "detail": detail[:2000],
            "vibrate": True,
            "flash_red": True,
        }
        try:
            socketio.emit("critical_alert", payload, room=f"student_{student_id}")
            logger.info(
                "mobile critical_alert emitted student=%s type=%s tier=%s",
                student_id,
                alert_type,
                tier,
            )
        except Exception as ex:
            logger.warning(
                "mobile critical_alert emit_failed student=%s type=%s err=%s",
                student_id,
                alert_type,
                ex,
            )

    def _smart_insert_alert_row(
        *,
        source: str,
        student_id: str,
        typ: str,
        severity: str,
        detail: str,
        confidence: float,
        created_at: str,
        exam_id,
        image_url,
        occurrences: int,
        duration_sec: float,
    ) -> int:
        with connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO alerts (source, student_id, type, severity, detail, confidence, created_at, exam_id, image_url, occurrences, duration)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source,
                    student_id,
                    typ,
                    severity,
                    detail,
                    float(confidence),
                    created_at,
                    exam_id,
                    image_url,
                    int(occurrences),
                    float(duration_sec),
                ),
            )
            aid = cur.lastrowid
        trigger_mobile_alert(
            student_id,
            typ,
            severity,
            detail,
            rule_for_type(typ, source),
        )
        try:
            pres = presentation_for_stored_alert(
                alert_type=str(typ),
                severity=str(severity),
                detail=str(detail or ""),
                occurrences=int(occurrences),
                duration=float(duration_sec),
                created_at=str(created_at or ""),
            )
            socketio.emit(
                "dashboard_new_alert",
                {
                    "id": int(aid),
                    "source": source,
                    "student_id": student_id,
                    "type": typ,
                    "severity": severity,
                    "detail": detail,
                    "confidence": float(confidence),
                    "created_at": created_at,
                    "exam_id": exam_id,
                    "image_url": image_url,
                    **pres,
                },
                broadcast=True,
            )
        except Exception:
            pass
        return int(aid)

    def _process_incoming_alert(
        *,
        alert: dict,
        image_url: Optional[str],
        created_at: str,
        force_instant: bool = False,
    ):
        """
        Quality filters + clustering. Returns (http_code, dict body).
        """
        exam_active = _active_exam_id() is not None
        has_img = bool(image_url)
        ok, reason, rule = apply_quality_filters(
            alert_type=alert["type"],
            confidence=float(alert["confidence"]),
            has_evidence_image=has_img,
            exam_is_active=exam_active,
            require_active_exam=_alerts_require_active_exam(),
            source=str(alert.get("source", "")),
        )
        if not ok:
            logger.info(
                "alert filtered type=%s student=%s source=%s reason=%s conf=%.3f exam_active=%s",
                alert.get("type"),
                alert.get("student_id"),
                alert.get("source"),
                reason,
                float(alert.get("confidence", 0)),
                exam_active,
            )
            body = {
                "status": "filtered",
                "reason": reason,
                "min_required": rule.get("min_confidence") if rule else None,
            }
            if reason == "photo_required":
                body["requires_photo"] = True
            return 200, body

        exam_id_to_store = alert.get("exam_id")
        if exam_id_to_store is None:
            exam_id_to_store = _active_exam_id()

        rule = rule_for_type(alert["type"], str(alert.get("source", "")))
        cd = float(rule.get("max_cooldown", 20))

        def insert_fn(
            source,
            student_id,
            typ,
            severity,
            detail,
            confidence,
            exam_id,
            image_url2,
            occurrences,
            duration_sec,
        ):
            return _smart_insert_alert_row(
                source=source,
                student_id=student_id,
                typ=typ,
                severity=severity,
                detail=detail,
                confidence=confidence,
                created_at=created_at,
                exam_id=exam_id,
                image_url=image_url2,
                occurrences=occurrences,
                duration_sec=duration_sec,
            )

        typ_u = str(alert["type"]).strip().upper()
        src_lc = str(alert.get("source") or "").strip().lower()
        _instant_types = {
            "MOBILE_DEVICE",
            "EXTRA_DEVICE",
            "TABLET_DEVICE",
            "SUSPICIOUS_ELECTRONICS",
            "CAMERA_HIDDEN",
            "CHEATING_DETECTED",
            "NO_FACE",
            "NO_FACE_CONFIRMED",
            "MULTI_FACE",
        }
        if (
            force_instant
            or src_lc in TEAMMATE_ALERT_SOURCES
            or src_lc in PIPELINE_SOURCES
            or typ_u in _instant_types
        ):
            aid = insert_fn(
                alert["source"],
                alert["student_id"],
                alert["type"],
                alert["severity"],
                alert["detail"],
                float(alert["confidence"]),
                exam_id_to_store,
                image_url,
                1,
                0.0,
            )
            out = {
                "status": "accepted",
                "alert_id": aid,
                "exam_id": exam_id_to_store,
                "clustering": "bypass_instant",
            }
            return 200, out

        res = alert_clusterer.feed(
            student_id=alert["student_id"],
            alert_type=alert["type"],
            source=alert["source"],
            severity=alert["severity"],
            detail=alert["detail"],
            confidence=float(alert["confidence"]),
            exam_id=exam_id_to_store,
            image_url=image_url,
            created_at_iso=created_at,
            insert_fn=insert_fn,
            cooldown_sec=cd,
        )
        res["exam_id"] = exam_id_to_store
        st = res.get("status")
        if st == "incident_finalized":
            logger.info(
                "alert stored id=%s type=%s student=%s occurrences=%s",
                res.get("alert_id"),
                alert.get("type"),
                alert.get("student_id"),
                res.get("occurrences"),
            )
        elif st == "clustering":
            logger.debug(
                "alert clustering type=%s student=%s n=%s",
                alert.get("type"),
                alert.get("student_id"),
                res.get("occurrences"),
            )
        return 200, res

    @app.get("/")
    def index():
        return send_from_directory(os.path.dirname(os.path.abspath(__file__)), "dashboard.html")

    @app.post("/")
    def root_post_forward():
        """Accept POST / and treat it identically to POST /api/alert.
        Teammate's monitor sends to the base ngrok URL without the path."""
        return post_alert()

    HEARTBEAT_TIMEOUT_SEC = 60

    def _auto_offline_worker():
        """Background thread: mark students offline if no signal for 60 s."""
        while True:
            time.sleep(30)
            cutoff = datetime.now(timezone.utc)
            with connect() as conn:
                rows = conn.execute(
                    "SELECT student_id, last_seen FROM student_status WHERE status='online'"
                ).fetchall()
                for row in rows:
                    try:
                        ls = datetime.fromisoformat(row["last_seen"].replace("Z", "+00:00"))
                        if ls.tzinfo is None:
                            ls = ls.replace(tzinfo=timezone.utc)
                        if (cutoff - ls).total_seconds() >= HEARTBEAT_TIMEOUT_SEC:
                            conn.execute(
                                "UPDATE student_status SET status='offline' WHERE student_id=?",
                                (row["student_id"],),
                            )
                    except Exception:
                        pass

    _worker_thread = threading.Thread(target=_auto_offline_worker, daemon=True)
    _worker_thread.start()

    @app.post("/api/class/init")
    def init_class():
        payload = request.get_json(silent=True) or {}
        class_type = str(payload.get("class_type", "")).strip()
        csv_data = payload.get("csv_data", None)

        students: list[dict] = []

        if class_type.startswith("template_"):
            try:
                count = int(class_type.split("_")[1])
            except (IndexError, ValueError):
                return jsonify({"error": "Invalid template size."}), 400
            if count not in (10, 30, 45):
                return jsonify({"error": "Supported templates: template_10, template_30, template_45"}), 400
            students = [
                {"student_id": f"2024{1000 + i:04d}", "name": f"Student {i}", "major": ""}
                for i in range(1, count + 1)
            ]
        elif class_type == "custom":
            if not isinstance(csv_data, list) or len(csv_data) == 0:
                return jsonify({"error": "csv_data must be a non-empty list for custom class."}), 400
            if len(csv_data) > 100:
                return jsonify({"error": "Max 100 students per upload."}), 400
            seen_ids: set[str] = set()
            for i, row in enumerate(csv_data):
                sid = str(row.get("student_id", "")).strip()
                name = str(row.get("name", "")).strip()
                if not sid:
                    return jsonify({"error": f"Row {i+1}: student_id is required."}), 400
                if not name:
                    return jsonify({"error": f"Row {i+1}: name is required."}), 400
                if sid in seen_ids:
                    return jsonify({"error": f"Duplicate student_id: {sid}"}), 400
                seen_ids.add(sid)
                students.append({"student_id": sid, "name": name, "major": str(row.get("major", "")).strip()})
        else:
            return jsonify({"error": "class_type must be 'template_10', 'template_30', 'template_45', or 'custom'."}), 400

        with connect() as conn:
            conn.execute("DELETE FROM class_roster")
            conn.execute("DELETE FROM student_status")
            conn.executemany(
                "INSERT INTO class_roster (student_id, name, major) VALUES (?, ?, ?)",
                [(s["student_id"], s["name"], s["major"]) for s in students],
            )

        return jsonify({"status": "ok", "count": len(students)}), 200

    @app.get("/api/students")
    def get_students():
        now = datetime.now(timezone.utc)
        with connect() as conn:
            rows = conn.execute(
                """
                SELECT cr.student_id, cr.name, cr.major,
                       COALESCE(ss.status, 'offline') AS status,
                       ss.last_seen, ss.online_since
                FROM class_roster cr
                LEFT JOIN student_status ss ON cr.student_id = ss.student_id
                ORDER BY cr.name, cr.student_id
                """
            ).fetchall()

            result = []
            for row in rows:
                status = row["status"]
                last_seen = row["last_seen"]
                # Apply auto-offline at read time too
                if status == "online" and last_seen:
                    try:
                        ls = datetime.fromisoformat(last_seen.replace("Z", "+00:00"))
                        if ls.tzinfo is None:
                            ls = ls.replace(tzinfo=timezone.utc)
                        if (now - ls).total_seconds() >= HEARTBEAT_TIMEOUT_SEC:
                            status = "offline"
                            conn.execute(
                                "UPDATE student_status SET status='offline' WHERE student_id=?",
                                (row["student_id"],),
                            )
                    except Exception:
                        pass
                result.append({
                    "student_id": row["student_id"],
                    "name": row["name"],
                    "major": row["major"],
                    "status": status,
                    "last_seen": last_seen,
                    "online_since": row["online_since"],
                })

            roster_count = conn.execute("SELECT COUNT(*) AS c FROM class_roster").fetchone()["c"]
            unknown = []
            if roster_count > 0:
                unk_rows = conn.execute(
                    """
                    SELECT ss.student_id, ss.status, ss.last_seen, ss.online_since
                    FROM student_status ss
                    WHERE ss.student_id NOT IN (SELECT student_id FROM class_roster)
                    ORDER BY ss.student_id
                    """
                ).fetchall()
                for row in unk_rows:
                    unknown.append({
                        "student_id": row["student_id"],
                        "status": row["status"],
                        "last_seen": row["last_seen"],
                        "online_since": row["online_since"],
                    })

        return jsonify({"students": result, "unknown": unknown})

    @app.post("/api/status")
    def post_student_status():
        payload = request.get_json(silent=True) or {}
        student_id = str(payload.get("student_id", "")).strip()
        status = str(payload.get("status", "")).strip().lower()
        timestamp = str(payload.get("timestamp", "")).strip() or _utc_now_iso()

        if not student_id:
            return jsonify({"error": "student_id is required"}), 400
        if status not in ("online", "offline", "heartbeat"):
            return jsonify({"error": "status must be 'online', 'offline', or 'heartbeat'"}), 400

        unregistered = False
        with connect() as conn:
            roster_count = conn.execute("SELECT COUNT(*) AS c FROM class_roster").fetchone()["c"]
            if roster_count > 0:
                in_roster = conn.execute(
                    "SELECT 1 FROM class_roster WHERE student_id = ?", (student_id,)
                ).fetchone()
                if not in_roster:
                    unregistered = True  # still store, but flag in response

            existing = conn.execute(
                "SELECT status, online_since FROM student_status WHERE student_id = ?",
                (student_id,),
            ).fetchone()

            if status == "online":
                online_since = timestamp
                conn.execute(
                    """
                    INSERT INTO student_status (student_id, status, last_seen, online_since)
                    VALUES (?, 'online', ?, ?)
                    ON CONFLICT(student_id) DO UPDATE SET
                        status = 'online',
                        last_seen = excluded.last_seen,
                        online_since = excluded.online_since
                    """,
                    (student_id, timestamp, online_since),
                )
            elif status == "offline":
                was_online = existing and existing["status"] == "online"
                online_since = existing["online_since"] if existing else None
                conn.execute(
                    """
                    INSERT INTO student_status (student_id, status, last_seen, online_since)
                    VALUES (?, 'offline', ?, ?)
                    ON CONFLICT(student_id) DO UPDATE SET
                        status = 'offline',
                        last_seen = excluded.last_seen
                    """,
                    (student_id, timestamp, online_since),
                )
                # Fire an info alert only when exam is active and student was online
                if was_online:
                    active_exam_id = _active_exam_id()
                    if active_exam_id is not None:
                        conn.execute(
                            """
                            INSERT INTO alerts
                                (source, student_id, type, severity, detail, confidence, created_at, exam_id)
                            VALUES ('system', ?, 'student_offline', 'info',
                                    'Student disconnected during active exam', '1.0', ?, ?)
                            """,
                            (student_id, timestamp, active_exam_id),
                        )
            else:  # heartbeat — update last_seen only, no status change
                if existing:
                    conn.execute(
                        "UPDATE student_status SET last_seen = ? WHERE student_id = ?",
                        (timestamp, student_id),
                    )
                else:
                    # First signal is a heartbeat — treat as online
                    conn.execute(
                        """
                        INSERT INTO student_status (student_id, status, last_seen, online_since)
                        VALUES (?, 'online', ?, ?)
                        """,
                        (student_id, timestamp, timestamp),
                    )

        resp = {"status": "ok", "student_id": student_id}
        if unregistered:
            resp["warning"] = f"Student '{student_id}' is not in the class roster and will appear in the Unknown section."
        return jsonify(resp), 200

    @app.get("/api/status")
    def get_student_status():
        now = datetime.now(timezone.utc)
        with connect() as conn:
            rows = conn.execute(
                "SELECT student_id, status, last_seen, online_since FROM student_status ORDER BY student_id"
            ).fetchall()

            result = []
            for row in rows:
                status = row["status"]
                last_seen = row["last_seen"]

                # Auto-offline: if no signal for 60+ seconds and currently online
                if status == "online" and last_seen:
                    try:
                        ls_dt = datetime.fromisoformat(last_seen.replace("Z", "+00:00"))
                        if ls_dt.tzinfo is None:
                            ls_dt = ls_dt.replace(tzinfo=timezone.utc)
                        elapsed = (now - ls_dt).total_seconds()
                        if elapsed >= HEARTBEAT_TIMEOUT_SEC:
                            status = "offline"
                            conn.execute(
                                "UPDATE student_status SET status='offline' WHERE student_id=?",
                                (row["student_id"],),
                            )
                    except Exception:
                        pass

                result.append({
                    "student_id": row["student_id"],
                    "status": status,
                    "last_seen": last_seen,
                    "online_since": row["online_since"],
                })

        return jsonify({"students": result})

    @app.get("/student")
    def student_page():
        return send_from_directory(os.path.dirname(os.path.abspath(__file__)), "student.html")

    def validate_alert_payload(payload: dict) -> dict:
        required_fields = ["source", "student_id", "type", "severity", "detail", "confidence"]
        if not isinstance(payload, dict):
            raise ValueError("Request body must be a JSON object.")

        missing = [f for f in required_fields if f not in payload]
        if missing:
            raise ValueError(f"Missing required fields: {', '.join(missing)}")

        def non_blank_string(field_name: str) -> str:
            v = payload.get(field_name)
            if v is None:
                raise ValueError(f"Field '{field_name}' cannot be null.")
            if not isinstance(v, str):
                raise ValueError(f"Field '{field_name}' must be a string.")
            v = v.strip()
            if not v:
                raise ValueError(f"Field '{field_name}' cannot be blank.")
            return v

        confidence_raw = payload.get("confidence")
        try:
            confidence = float(confidence_raw)
        except (TypeError, ValueError):
            raise ValueError("Field 'confidence' must be a number.")

        # No strict bounds were requested; only ensure it's numeric.
        exam_id_raw = payload.get("exam_id")
        exam_id = None
        if exam_id_raw is not None:
            try:
                exam_id = int(exam_id_raw)
            except (TypeError, ValueError):
                raise ValueError("Field 'exam_id' must be an integer if provided.")

        return {
            "source": non_blank_string("source"),
            "student_id": non_blank_string("student_id"),
            "type": non_blank_string("type"),
            "severity": non_blank_string("severity"),
            "detail": non_blank_string("detail"),
            "confidence": confidence,
            "exam_id": exam_id,
        }

    def _current_exam_state():
        """
        Returns one of:
        - {"status": "active", "exam": {...}}
        - {"status": "created", "exam": {...}}
        - {"status": "none", "exam": None}
        """
        with connect() as conn:
            active = conn.execute(
                """
                SELECT id, exam_name, modes, allowed_camera, allowed_screen, started_at
                FROM exams
                WHERE status='active'
                ORDER BY started_at DESC, created_at DESC
                LIMIT 1
                """
            ).fetchone()
            if active:
                modes_list = decode_modes(active["modes"]) or []
                allowed_flags = modes_to_allowed_flags(modes_list)
                return {
                    "status": "active",
                    "exam": {
                        "id": active["id"],
                        "exam_name": active["exam_name"],
                        "modes": modes_list,
                        "mode": modes_to_legacy_primary_mode(modes_list),
                        "allowed_camera": bool(allowed_flags["allowed_camera"]),
                        "allowed_screen": bool(allowed_flags["allowed_screen"]),
                        "allowed_mobile": bool(allowed_flags["allowed_mobile"]),
                        "started_at": active["started_at"],
                    },
                }

            created = conn.execute(
                """
                SELECT id, exam_name, modes, allowed_camera, allowed_screen, started_at
                FROM exams
                WHERE status='created'
                ORDER BY created_at DESC
                LIMIT 1
                """
            ).fetchone()
            if created:
                modes_list = decode_modes(created["modes"]) or []
                allowed_flags = modes_to_allowed_flags(modes_list)
                return {
                    "status": "created",
                    "exam": {
                        "id": created["id"],
                        "exam_name": created["exam_name"],
                        "modes": modes_list,
                        "mode": modes_to_legacy_primary_mode(modes_list),
                        "allowed_camera": bool(allowed_flags["allowed_camera"]),
                        "allowed_screen": bool(allowed_flags["allowed_screen"]),
                        "allowed_mobile": bool(allowed_flags["allowed_mobile"]),
                        "started_at": created["started_at"],
                    },
                }
            return {"status": "none", "exam": None}

    def _active_exam_config_for_student():
        """
        Backward compatible response used by the student polling page/client.
        Returns status: active | waiting | ended.
        """
        state = _current_exam_state()
        if state["status"] == "active":
            return {"status": "active", "exam": state["exam"]}
        if state["status"] == "created":
            return {"status": "waiting", "exam": state["exam"]}
        return {"status": "ended", "exam": None}

    def _active_exam_id():
        with connect() as conn:
            row = conn.execute(
                """
                SELECT id
                FROM exams
                WHERE status='active'
                ORDER BY started_at DESC, created_at DESC
                LIMIT 1
                """
            ).fetchone()
            return row["id"] if row else None

    def _exam_by_id(exam_id):
        with connect() as conn:
            row = conn.execute(
                """
                SELECT id, exam_name, modes, allowed_camera, allowed_screen, status
                FROM exams
                WHERE id=?
                """,
                (exam_id,),
            ).fetchone()
            return row

    def _ingest_alert_payload_dict(payload: dict) -> tuple[int, dict]:
        """Shared path for HTTP ``/api/alert``, teammate forwarder, and frame pipeline."""
        if not isinstance(payload, dict):
            return 400, {"error": "Request body must be a JSON object."}
        payload = _normalize_alert_payload_before_validate(dict(payload))
        screenshot_b64 = _extract_screenshot_b64_from_alert_payload(payload)
        try:
            alert = validate_alert_payload(payload)
        except ValueError as e:
            return 400, {"error": str(e)}
        created_at = _utc_now_iso()
        image_url = None
        if isinstance(screenshot_b64, str) and screenshot_b64.strip():
            image_url = save_base64_jpeg(
                screenshot_b64,
                dest_dir=SCREENSHOTS_DIR,
                student_id=alert["student_id"],
                alert_type=alert["type"],
            )
        return _process_incoming_alert(
            alert=alert,
            image_url=image_url,
            created_at=created_at,
            force_instant=True,
        )

    register_alert_ingest(_ingest_alert_payload_dict)

    @app.post("/api/alert")
    def post_alert():
        payload = request.get_json(silent=True)
        if payload is None:
            return jsonify({"error": "Invalid or missing JSON body."}), 400

        if not isinstance(payload, dict):
            return jsonify({"error": "Request body must be a JSON object."}), 400

        try:
            alert_preview = validate_alert_payload(
                _normalize_alert_payload_before_validate(dict(payload))
            )
        except ValueError as e:
            logger.warning(
                "POST /api/alert validation failed: %s student=%s keys=%s",
                e,
                (payload or {}).get("student_id"),
                list((payload or {}).keys())[:50],
            )
            return jsonify({"error": str(e)}), 400

        code, body = _ingest_alert_payload_dict(payload)
        if body.get("status") == "incident_finalized" and body.get("alert_id") is not None:
            body = {**body, "status": "accepted"}
        logger.info(
            "POST /api/alert done student=%s type=%s status=%s reason=%s",
            alert_preview.get("student_id"),
            alert_preview.get("type"),
            body.get("status"),
            body.get("reason", ""),
        )
        return jsonify(body), code

    @app.post("/api/alert/image")
    def post_alert_with_image():
        """Accept multipart/form-data with alert fields + an optional 'image' file."""

        def form_val(key, default=""):
            return request.form.get(key, default)

        raw = {
            "source": form_val("source"),
            "student_id": form_val("student_id"),
            "type": form_val("type"),
            "severity": form_val("severity", "low"),
            "detail": form_val("detail", ""),
            "confidence": form_val("confidence", "1.0"),
        }
        if form_val("exam_id"):
            raw["exam_id"] = form_val("exam_id")

        raw = _normalize_alert_payload_before_validate(raw)

        try:
            alert = validate_alert_payload(raw)
        except ValueError as e:
            return jsonify({"error": str(e)}), 400

        image_url = None
        image_file = request.files.get("image")
        if image_file and image_file.filename:
            ext = image_file.filename.rsplit(".", 1)[-1].lower() if "." in image_file.filename else ""
            if ext not in ALLOWED_IMAGE_EXTENSIONS:
                return jsonify(
                    {
                        "error": f"File type '.{ext}' not allowed. Use: {', '.join(ALLOWED_IMAGE_EXTENSIONS)}"
                    }
                ), 400
            filename = f"{uuid.uuid4().hex}.{ext}"
            image_file.save(os.path.join(UPLOADS_DIR, filename))
            image_url = f"/uploads/{filename}"

        created_at = _utc_now_iso()
        code, body = _process_incoming_alert(
            alert=alert,
            image_url=image_url,
            created_at=created_at,
            force_instant=True,
        )
        if body.get("status") == "incident_finalized" and body.get("alert_id") is not None:
            body = {**body, "status": "accepted"}
        body["image_url"] = image_url
        logger.info(
            "POST /api/alert/image done student=%s type=%s status=%s has_image=%s reason=%s",
            alert.get("student_id"),
            alert.get("type"),
            body.get("status"),
            bool(image_url),
            body.get("reason", ""),
        )
        return jsonify(body), code

    @app.get("/static/screenshots/<path:filename>")
    def serve_screenshot(filename):
        return send_from_directory(SCREENSHOTS_DIR, filename)

    @app.get("/uploads/<path:filename>")
    def serve_upload(filename):
        return send_from_directory(UPLOADS_DIR, filename)

    def _exam_scope_sql(exam_id: Optional[int], include_unassigned: bool) -> tuple[str, List]:
        """WHERE fragment for alerts tied to an exam (optionally plus exam_id IS NULL)."""
        if exam_id is None:
            return "", []
        if include_unassigned:
            return "(exam_id = ? OR exam_id IS NULL)", [exam_id]
        return "exam_id = ?", [exam_id]

    @app.get("/api/alerts")
    def get_alerts():
        exam_id_raw = request.args.get("exam_id")
        exam_id = None
        if exam_id_raw is not None:
            try:
                exam_id = int(exam_id_raw)
            except (TypeError, ValueError):
                return jsonify({"error": "Field 'exam_id' must be an integer if provided."}), 400

        include_unassigned = request.args.get("include_unassigned", "").strip().lower() in (
            "1",
            "true",
            "yes",
        )

        student_id_raw = (request.args.get("student_id") or "").strip()
        try:
            limit = int(request.args.get("limit", "100"))
        except (TypeError, ValueError):
            limit = 100
        limit = max(1, min(limit, 200))

        with connect() as conn:
            sql = """
                SELECT id, source, student_id, type, severity, detail, confidence, created_at, exam_id, image_url,
                       COALESCE(occurrences, 1) AS occurrences,
                       COALESCE(duration, 0) AS duration
                FROM alerts
            """
            where_parts: List[str] = []
            params: List = []
            exam_clause, exam_params = _exam_scope_sql(exam_id, include_unassigned)
            if exam_clause:
                where_parts.append(exam_clause)
                params.extend(exam_params)
            if student_id_raw:
                where_parts.append("student_id = ?")
                params.append(student_id_raw)
            if where_parts:
                sql += " WHERE " + " AND ".join(where_parts)
            sql += " ORDER BY created_at DESC LIMIT ?"
            params.append(limit)
            rows = conn.execute(sql, params).fetchall()

        alerts = []
        for row in rows:
            base = {
                "id": row["id"],
                "source": row["source"],
                "student_id": row["student_id"],
                "type": row["type"],
                "severity": row["severity"],
                "detail": row["detail"],
                "confidence": row["confidence"],
                "created_at": row["created_at"],
                "exam_id": row["exam_id"],
                "image_url": row["image_url"],
                "occurrences": row["occurrences"],
                "duration": row["duration"],
            }
            base.update(
                presentation_for_stored_alert(
                    alert_type=str(base["type"]),
                    severity=str(base["severity"]),
                    detail=str(base["detail"] or ""),
                    occurrences=base["occurrences"],
                    duration=base["duration"],
                    created_at=str(base["created_at"] or ""),
                )
            )
            alerts.append(base)
        return jsonify({"alerts": alerts})

    @app.get("/api/mobile/pipeline/status")
    def api_mobile_pipeline_status():
        """Debug: frame buffer + webcam_model worker (why dashboard may be empty)."""
        from mobile_pipeline_status import snapshot

        fresh: List[str] = []
        try:
            from frame_receiver import get_mobile_frame_buffer

            fresh = get_mobile_frame_buffer().list_fresh_student_ids()
        except Exception as e:
            return jsonify({"error": str(e), **snapshot()}), 500

        body = snapshot(buffer_fresh_ids=fresh)
        try:
            from mobile_stream_worker import (
                mobile_ai_pipeline_explicitly_disabled,
                webcam_model_share_configured,
            )

            body["mobile_ai_enabled"] = not mobile_ai_pipeline_explicitly_disabled()
            body["webcam_model_share"] = webcam_model_share_configured()
        except Exception:
            pass
        body["active_exam_id"] = _active_exam_id()
        return jsonify(body)

    @app.get("/api/health")
    def api_health():
        """Lightweight connectivity check for teammates and monitoring scripts."""
        active_id = _active_exam_id()
        mobile_ai_on = None
        try:
            from mobile_stream_worker import mobile_ai_pipeline_explicitly_disabled

            mobile_ai_on = not mobile_ai_pipeline_explicitly_disabled()
        except Exception:
            pass
        return jsonify(
            {
                "status": "ok",
                "service": "examshield",
                "active_exam_id": active_id,
                "teammate_alert_path": "/api/alert",
                "mobile_ai_pipeline": mobile_ai_on,
            }
        )

    @app.get("/api/stats")
    def get_stats():
        exam_id_raw = request.args.get("exam_id")
        exam_id = None
        if exam_id_raw is not None:
            try:
                exam_id = int(exam_id_raw)
            except (TypeError, ValueError):
                return jsonify({"error": "Field 'exam_id' must be an integer if provided."}), 400

        include_unassigned = request.args.get("include_unassigned", "").strip().lower() in (
            "1",
            "true",
            "yes",
        )

        with connect() as conn:
            sql_counts = """
                SELECT source, COUNT(*) AS count
                FROM alerts
            """
            params: List = []
            exam_clause, exam_params = _exam_scope_sql(exam_id, include_unassigned)
            if exam_clause:
                sql_counts += " WHERE " + exam_clause + " "
                params.extend(exam_params)
            sql_counts += " GROUP BY source ORDER BY count DESC "
            counts = conn.execute(sql_counts, params).fetchall()

            sql_total = "SELECT COUNT(*) AS count FROM alerts"
            if exam_clause:
                sql_total += " WHERE " + exam_clause
                total = conn.execute(sql_total, exam_params).fetchone()["count"]
            else:
                total = conn.execute(sql_total).fetchone()["count"]

        counts_by_source = {row["source"]: row["count"] for row in counts}
        return jsonify({"total": total, "counts_by_source": counts_by_source})

    @app.delete("/api/alerts")
    def clear_alerts():
        with connect() as conn:
            conn.execute("DELETE FROM alerts")
        return jsonify({"status": "ok", "message": "All alerts cleared"})

    @app.get("/api/exam/active")
    def api_get_exam_active():
        return jsonify(_active_exam_config_for_student())

    @app.get("/api/exam/current")
    def api_get_exam_current():
        state = _current_exam_state()
        if state["status"] == "none":
            return jsonify({"exam": None})

        exam_obj = state["exam"] or {}
        exam_obj["status"] = state["status"]
        return jsonify({"exam": exam_obj})

    @app.post("/api/exam/create")
    def api_exam_create():
        payload = request.get_json(silent=True)
        if payload is None:
            return jsonify({"error": "Invalid or missing JSON body."}), 400

        exam_name = payload.get("name") if payload.get("name") is not None else payload.get("exam_name")
        if not isinstance(exam_name, str) or not exam_name.strip():
            return jsonify({"error": "Field 'name' (or 'exam_name') must be a non-empty string."}), 400
        exam_name = exam_name.strip()

        try:
            modes_list = parse_modes_payload(payload)
            if not modes_list:
                return jsonify({"error": "At least one monitoring mode must be selected."}), 400
            modes_encoded = encode_modes(modes_list)
        except ValueError as e:
            return jsonify({"error": str(e)}), 400

        allowed_flags = modes_to_allowed_flags(modes_list)
        primary_mode = modes_to_legacy_primary_mode(modes_list) or "cctv"

        with connect() as conn:
            existing = conn.execute(
                """
                SELECT id, exam_name, status
                FROM exams
                WHERE status IN ('created', 'active')
                ORDER BY created_at DESC
                LIMIT 1
                """
            ).fetchone()
            if existing:
                return (
                    jsonify(
                        {
                            "error": "exam_exists",
                            "exam_id": existing["id"],
                            "exam_name": existing["exam_name"],
                        }
                    ),
                    409,
                )

            created_at = _utc_now_iso()
            cur = conn.execute(
                """
                INSERT INTO exams (exam_name, mode, modes, allowed_camera, allowed_screen, status, created_at, started_at, ended_at)
                VALUES (?, ?, ?, ?, ?, 'created', ?, NULL, NULL)
                """,
                (
                    exam_name,
                    primary_mode,
                    modes_encoded,
                    allowed_flags["allowed_camera"],
                    allowed_flags["allowed_screen"],
                    created_at,
                ),
            )
            exam_id = cur.lastrowid

        return jsonify({"status": "ok", "exam_id": exam_id}), 201

    @app.post("/api/exam/start")
    def api_exam_start():
        payload = request.get_json(silent=True) or {}
        exam_id_raw = payload.get("exam_id")
        now = _utc_now_iso()

        with connect() as conn:
            if exam_id_raw is not None:
                try:
                    exam_id = int(exam_id_raw)
                except (TypeError, ValueError):
                    return jsonify({"error": "Field 'exam_id' must be an integer."}), 400

                row = conn.execute(
                    "SELECT id, status FROM exams WHERE id = ?",
                    (exam_id,),
                ).fetchone()
                if not row:
                    return jsonify({"error": "Exam not found."}), 404
                if row["status"] != "created":
                    return (
                        jsonify({"error": f"Exam must be in 'created' status to start (current: {row['status']})."}),
                        400,
                    )
                target_id = row["id"]
            else:
                row = conn.execute(
                    """
                    SELECT id, status FROM exams
                    WHERE status='created'
                    ORDER BY created_at DESC
                    LIMIT 1
                    """
                ).fetchone()
                if not row:
                    return jsonify({"error": "No created exam exists to start."}), 404
                target_id = row["id"]

            active = conn.execute(
                "SELECT id FROM exams WHERE status='active' LIMIT 1"
            ).fetchone()
            if active and int(active["id"]) != int(target_id):
                return jsonify({"error": "Another exam is already active."}), 409

            conn.execute(
                """
                UPDATE exams
                SET status='active', started_at=?, ended_at=NULL
                WHERE id=?
                """,
                (now, target_id),
            )

            # Fresh alert feed for this exam session (dashboard counts from zero).
            conn.execute("DELETE FROM alerts")

        alert_clusterer.reset_pending()
        logger.info("Exam %s started: alert feed reset (DB cleared, clusterer flushed)", target_id)

        app.config["SESSION_ACTIVE"] = True
        app.config["SESSION_STARTED_AT"] = now

        return jsonify(
            {
                "status": "ok",
                "exam_id": target_id,
                "started_at": now,
                "alerts_reset": True,
            }
        ), 200

    @app.post("/api/exam/end")
    def api_exam_end():
        payload = request.get_json(silent=True) or {}
        now = _utc_now_iso()

        with connect() as conn:
            exam_id_raw = payload.get("exam_id")
            target_id = None

            if exam_id_raw is not None:
                try:
                    target_id = int(exam_id_raw)
                except (TypeError, ValueError):
                    return jsonify({"error": "Field 'exam_id' must be an integer."}), 400

                row = conn.execute(
                    "SELECT id, status FROM exams WHERE id=?",
                    (target_id,),
                ).fetchone()
                if not row:
                    return jsonify({"error": "Exam not found."}), 404
                if row["status"] != "active":
                    return jsonify({"error": f"Cannot end exam unless status='active' (current: {row['status']})."}), 400
            else:
                row = conn.execute(
                    """
                    SELECT id FROM exams
                    WHERE status='active'
                    ORDER BY started_at DESC, created_at DESC
                    LIMIT 1
                    """
                ).fetchone()
                target_id = row["id"] if row else None

            if target_id is None:
                return jsonify({"error": "No active exam to end."}), 404

        def _insert_flushed(
            source,
            student_id,
            typ,
            severity,
            detail,
            confidence,
            exam_id,
            image_url2,
            occurrences,
            duration_sec,
        ):
            return _smart_insert_alert_row(
                source=source,
                student_id=student_id,
                typ=typ,
                severity=severity,
                detail=detail,
                confidence=confidence,
                created_at=now,
                exam_id=target_id,
                image_url=image_url2,
                occurrences=occurrences,
                duration_sec=duration_sec,
            )

        flushed = alert_clusterer.finalize_all(_insert_flushed)

        with connect() as conn:
            conn.execute(
                """
                UPDATE exams
                SET status='ended', ended_at=?
                WHERE id=?
                """,
                (now, target_id),
            )

        app.config["SESSION_ACTIVE"] = False

        return jsonify(
            {"status": "ok", "exam_id": target_id, "ended_at": now, "finalized_incidents": flushed}
        ), 200

    @app.get("/api/exam/state")
    def api_exam_state_get():
        st = _current_exam_state()
        return jsonify({"exam_state": st["status"], "exam": st.get("exam")}), 200

    @app.post("/api/exam/state")
    def api_exam_state_post():
        payload = request.get_json(silent=True) or {}
        raw = str(payload.get("state", "")).strip().upper()
        _log_exam_session_state(raw or "UNKNOWN")
        if raw in ("ACTIVE", "START"):
            return api_exam_start()
        if raw in ("ENDED", "END", "STOP"):
            return api_exam_end()
        return jsonify({"error": "Unsupported state; use ACTIVE or ENDED."}), 400

    @app.delete("/api/exam/<int:exam_id>")
    def api_exam_delete(exam_id: int):
        with connect() as conn:
            row = conn.execute(
                "SELECT id, status FROM exams WHERE id=?",
                (exam_id,),
            ).fetchone()
            if not row:
                return jsonify({"error": "Exam not found."}), 404
            if row["status"] != "created":
                return jsonify({"error": "Delete is only allowed when exam status is 'created'."}), 403

            conn.execute("DELETE FROM exam_sessions WHERE exam_id=?", (exam_id,))
            conn.execute("DELETE FROM exams WHERE id=?", (exam_id,))

        return jsonify({"status": "ok", "deleted_exam_id": exam_id}), 200

    @app.post("/api/student/login")
    def api_student_login():
        payload = request.get_json(silent=True)
        if payload is None:
            return jsonify({"error": "Invalid or missing JSON body."}), 400

        student_id = payload.get("student_id")
        password = payload.get("password")
        if not isinstance(student_id, str) or not student_id.strip():
            return jsonify({"error": "Field 'student_id' must be a non-empty string."}), 400
        if not isinstance(password, str) or not password:
            return jsonify({"error": "Field 'password' must be a non-empty string."}), 400
        student_id = student_id.strip()

        password_hash = _sha256_hex(password)

        with connect() as conn:
            row = conn.execute(
                """
                SELECT id, student_id, password_hash, name
                FROM students
                WHERE student_id = ?
                """,
                (student_id,),
            ).fetchone()
            if not row or row["password_hash"] != password_hash:
                return jsonify({"error": "Invalid student_id or password."}), 401

        exam_cfg = _active_exam_config_for_student()
        return jsonify(
            {
                "status": "ok",
                "token": student_id,
                "student": {"student_id": student_id, "name": row["name"]},
                "exam": exam_cfg,
            }
        )

    @app.post("/api/student/join")
    def api_student_join():
        payload = request.get_json(silent=True)
        if payload is None:
            return jsonify({"error": "Invalid or missing JSON body."}), 400

        exam_id_raw = payload.get("exam_id")
        student_id = payload.get("student_id")
        if not isinstance(student_id, str) or not student_id.strip():
            return jsonify({"error": "Field 'student_id' must be a non-empty string."}), 400
        student_id = student_id.strip()

        if exam_id_raw is None:
            return jsonify({"error": "Field 'exam_id' is required."}), 400
        try:
            exam_id = int(exam_id_raw)
        except (TypeError, ValueError):
            return jsonify({"error": "Field 'exam_id' must be an integer."}), 400

        joined_at = _utc_now_iso()

        with connect() as conn:
            student = conn.execute(
                "SELECT student_id FROM students WHERE student_id = ?",
                (student_id,),
            ).fetchone()
            if not student:
                return jsonify({"error": "Student not found."}), 404

            exam = conn.execute(
                "SELECT id, status FROM exams WHERE id = ?",
                (exam_id,),
            ).fetchone()
            if not exam:
                return jsonify({"error": "Exam not found."}), 404
            if exam["status"] not in {"created", "active"}:
                return jsonify({"error": f"Cannot join exam in status '{exam['status']}'."}), 400

            conn.execute(
                """
                INSERT OR IGNORE INTO exam_sessions (exam_id, student_id, joined_at, status)
                VALUES (?, ?, ?, 'joined')
                """,
                (exam_id, student_id, joined_at),
            )

            sess = conn.execute(
                """
                SELECT id, exam_id, student_id, joined_at, status
                FROM exam_sessions
                WHERE exam_id=? AND student_id=?
                """,
                (exam_id, student_id),
            ).fetchone()

        return jsonify({"status": "ok", "session": dict(sess)}), 200

    @app.get("/api/exams/recent")
    def api_exams_recent():
        limit_raw = request.args.get("limit", "20")
        try:
            limit = int(limit_raw)
        except ValueError:
            limit = 20
        if limit < 1:
            limit = 1
        if limit > 50:
            limit = 50

        with connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    id,
                    exam_name,
                    status,
                    created_at,
                    started_at,
                    ended_at,
                    modes,
                    (SELECT COUNT(*) FROM alerts a WHERE a.exam_id = exams.id) AS total_alerts
                FROM exams
                WHERE status='ended'
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

        exams = [
            {
                "id": row["id"],
                "exam_name": row["exam_name"],
                "status": row["status"],
                "created_at": row["created_at"],
                "started_at": row["started_at"],
                "ended_at": row["ended_at"],
                "modes": decode_modes(row["modes"]) or [],
                "total_alerts": row["total_alerts"],
            }
            for row in rows
        ]
        return jsonify({"exams": exams})

    @app.get("/api/exam/history")
    def api_exam_history():
        with connect() as conn:
            rows = conn.execute(
                """
                SELECT
                    id,
                    exam_name,
                    status,
                    modes,
                    started_at,
                    ended_at,
                    (SELECT COUNT(*) FROM alerts a WHERE a.exam_id = exams.id) AS total_alerts
                FROM exams
                WHERE status='ended'
                ORDER BY ended_at DESC
                """
            ).fetchall()

        exams = [
            {
                "id": row["id"],
                "exam_name": row["exam_name"],
                "status": row["status"],
                "modes": decode_modes(row["modes"]) or [],
                "started_at": row["started_at"],
                "ended_at": row["ended_at"],
                "total_alerts": row["total_alerts"],
            }
            for row in rows
        ]
        return jsonify({"exams": exams})

    @app.get("/api/exams/<int:exam_id>/report")
    def api_exams_report(exam_id: int):
        with connect() as conn:
            exam = conn.execute(
                """
                SELECT id, exam_name, modes, status
                FROM exams
                WHERE id=?
                """,
                (exam_id,),
            ).fetchone()
            if not exam:
                return jsonify({"error": "Exam not found."}), 404

            total_alerts = conn.execute(
                "SELECT COUNT(*) AS c FROM alerts WHERE exam_id=?",
                (exam_id,),
            ).fetchone()["c"]

            top_types_rows = conn.execute(
                """
                SELECT type, COUNT(*) AS c
                FROM alerts
                WHERE exam_id=?
                GROUP BY type
                ORDER BY c DESC
                LIMIT 3
                """,
                (exam_id,),
            ).fetchall()

        top_types = [{"type": r["type"], "count": r["c"]} for r in top_types_rows]
        return jsonify(
            {
                "exam_id": exam["id"],
                "exam_name": exam["exam_name"],
                "modes": decode_modes(exam["modes"]) or [],
                "status": exam["status"],
                "total_alerts": total_alerts,
                "top_types": top_types,
            }
        )

    @app.get("/api/session")
    def get_session():
        return jsonify({
            "active": app.config["SESSION_ACTIVE"],
            "started_at": app.config["SESSION_STARTED_AT"],
        })

    @app.post("/api/session/start")
    def start_session():
        now = _utc_now_iso()
        with connect() as conn:
            waiting = conn.execute(
                """
                SELECT id FROM exams
                WHERE status='created'
                ORDER BY created_at DESC
                LIMIT 1
                """
            ).fetchone()

            if not waiting:
                created_at = now
                cur = conn.execute(
                    """
                    INSERT INTO exams (exam_name, mode, modes, allowed_camera, allowed_screen, status, created_at, started_at, ended_at)
                    VALUES (?, ?, ?, 0, 1, 'created', ?, NULL, NULL)
                    """,
                    ("Legacy Session", "screen", "screen", created_at),
                )
                waiting_id = cur.lastrowid
            else:
                waiting_id = waiting["id"]

            conn.execute(
                "UPDATE exams SET status='ended', ended_at=? WHERE status='active'",
                (now,),
            )
            conn.execute(
                """
                UPDATE exams
                SET status='active', started_at=?, ended_at=NULL
                WHERE id=?
                """,
                (now, waiting_id),
            )
            conn.execute("DELETE FROM alerts")

        app.config["SESSION_ACTIVE"] = True
        app.config["SESSION_STARTED_AT"] = now
        return jsonify({"status": "ok", "started_at": now, "exam_id": waiting_id})

    @app.post("/api/session/stop")
    def stop_session():
        now = _utc_now_iso()
        app.config["SESSION_ACTIVE"] = False
        with connect() as conn:
            conn.execute(
                "UPDATE exams SET status='ended', ended_at=? WHERE status='active'",
                (now,),
            )
        return jsonify({"status": "ok", "ended_at": now})

    # ── Mobile PWA endpoints ──────────────────────────────────────────

    _static_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

    @app.get("/mobile/login")
    def mobile_login_page():
        return render_template("mobile_login.html")

    @app.get("/mobile/monitor")
    def mobile_monitor_page():
        return render_template("mobile_monitor.html")

    @app.get("/mobile")
    def mobile_app():
        return send_from_directory(_static_dir, "mobile.html")

    @app.post("/api/mobile/register")
    def mobile_register():
        data = request.get_json(silent=True) or {}
        student_id = str(data.get("student_id", "")).strip()
        if not student_id:
            return jsonify({"error": "student_id is required"}), 400

        mobile_devices[student_id] = {
            "student_id": student_id,
            "device_info": data.get("device_info", {}),
            "registered_at": datetime.now(timezone.utc).isoformat(),
            "status": "active",
        }
        return jsonify({"success": True, "student_id": student_id})

    # ── SocketIO event handlers ───────────────────────────────────────

    @socketio.on("mobile_connect")
    def handle_mobile_connect(data):
        from flask import request as flask_request
        student_id = data.get("student_id", "unknown")
        now = _utc_now_iso()

        mobile_devices[student_id] = mobile_devices.get(student_id, {})
        mobile_devices[student_id]["status"] = "connected"

        # Track SID so we can mark offline on disconnect
        _sid_to_student[flask_request.sid] = student_id

        # Mark student online in DB
        with connect() as conn:
            conn.execute(
                """
                INSERT INTO student_status (student_id, status, last_seen, online_since)
                VALUES (?, 'online', ?, ?)
                ON CONFLICT(student_id) DO UPDATE SET
                    status = 'online',
                    last_seen = excluded.last_seen,
                    online_since = excluded.online_since
                """,
                (student_id, now, now),
            )

        room = f"student_{student_id}"
        join_room(room)
        emit("joined_room", {"room": room, "student_id": student_id})

        emit("mobile_connected", {"student_id": student_id}, broadcast=True)

    @socketio.on("join")
    def handle_join_room(data):
        from flask import request as flask_request

        student_id = str(data.get("student_id", "")).strip()
        if not student_id:
            emit("error", {"message": "student_id required"})
            return
        room = f"student_{student_id}"
        join_room(room)
        emit("joined_room", {"room": room, "student_id": student_id})

    @socketio.on("disconnect")
    def handle_disconnect():
        from flask import request as flask_request
        student_id = _sid_to_student.pop(flask_request.sid, None)
        if student_id:
            now = _utc_now_iso()
            mobile_devices.pop(student_id, None)
            with connect() as conn:
                conn.execute(
                    "UPDATE student_status SET status='offline', last_seen=? WHERE student_id=?",
                    (now, student_id),
                )

    @socketio.on("mobile_frame")
    def handle_mobile_frame(data):
        student_id = str(data.get("student_id", "unknown")).strip() or "unknown"
        now = _utc_now_iso()
        decode_ok = False

        try:
            from frame_receiver import decode_mobile_frame_payload, get_mobile_frame_buffer
            from mobile_stream_worker import (
                ensure_mobile_ai_worker_started,
                log_mobile_frame_network_ingest,
            )

            buf = get_mobile_frame_buffer()
            decode_ok = bool(
                decode_mobile_frame_payload(data, buf.push_data_url)
            )
            log_mobile_frame_network_ingest(student_id, decode_ok)
            ensure_mobile_ai_worker_started(socketio_module=socketio)
        except Exception as e:
            logger.warning("mobile_frame handler error student=%s: %s", student_id, e)

        # Keep last_seen fresh so auto-offline worker doesn't time them out
        with connect() as conn:
            conn.execute(
                "UPDATE student_status SET last_seen=? WHERE student_id=? AND status='online'",
                (now, student_id),
            )

        emit("mobile_frame_update", {
            "student_id": student_id,
            "frame": data.get("frame"),
            "timestamp": now,
        }, broadcast=True)

    @socketio.on("mobile_alert")
    def handle_mobile_alert(data):
        """Legacy client-side alerts — gaze/posture disabled; evidence required."""
        _blocked = frozenset(
            {
                "head_down",
                "head_turned",
                "looking_away",
                "gaze_away",
                "looking_away_long",
                "arms_under_table",
                "hand_detected",
                "phone_detected",
                "extra_person",
                "suspicious_object",
                "app_switch",
            }
        )
        alert_type = str(data.get("type", "unknown")).strip()
        if alert_type.lower() in _blocked:
            return {"status": "ignored", "reason": "disabled_client_alert_type"}

        b64 = data.get("image_base64") or data.get("screenshot")
        if not b64:
            return {"status": "ignored", "reason": "photo_required"}

        student_id = data.get("student_id", "unknown")
        detail = data.get("detail", "")
        severity = "HIGH" if alert_type == "hand_detected" else "MEDIUM"
        created_at = datetime.now(timezone.utc).isoformat()
        image_url = save_base64_jpeg(
            str(b64),
            dest_dir=SCREENSHOTS_DIR,
            student_id=str(student_id),
            alert_type=alert_type,
        )
        if not image_url:
            return {"status": "ignored", "reason": "photo_save_failed"}

        with connect() as conn:
            conn.execute(
                """
                INSERT INTO alerts (source, student_id, type, severity, detail, confidence, created_at, image_url)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "mobile_monitor",
                    student_id,
                    alert_type,
                    severity,
                    detail,
                    float(data.get("confidence", 1.0)),
                    created_at,
                    image_url,
                ),
            )

        emit(
            "new_mobile_alert",
            {
                "source": "mobile_monitor",
                "student_id": student_id,
                "type": alert_type,
                "severity": severity,
                "detail": detail,
                "timestamp": created_at,
                "image_url": image_url,
            },
            broadcast=True,
        )
        emit("dashboard_new_alert", {}, broadcast=True)
        return {"status": "accepted"}

    try:
        from mobile_stream_worker import start_mobile_ai_worker_if_enabled

        start_mobile_ai_worker_if_enabled(socketio_module=socketio)
    except Exception as e:
        logger.warning("Mobile AI pipeline thread not started: %s", e)

    return app


app = create_app()

if __name__ == "__main__":
    _ensure_import_paths()
    from mobile_stream_worker import mobile_ai_pipeline_explicitly_disabled

    socketio.run(
        app,
        host="0.0.0.0",
        port=5050,
        debug=True,
        use_reloader=mobile_ai_pipeline_explicitly_disabled(),
    )

