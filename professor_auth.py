"""Flask session authentication for professor (dashboard) access."""

from __future__ import annotations

import os
import re
from functools import wraps
from typing import Callable, Optional

from flask import Flask, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

PROFESSOR_SESSION_KEY = "professor_username"
DEFAULT_ADMIN_USERNAME = "admin"
DEFAULT_ADMIN_PASSWORD = "admin123"

# Routes that never require professor login.
_PUBLIC_EXACT = frozenset(
    {
        "/login",
        "/register",
        "/logout",
        "/student",
        "/mobile",
        "/mobile/login",
        "/mobile/monitor",
        "/api/health",
        "/api/alert",
    }
)

_PUBLIC_PREFIXES = (
    "/static/",
    "/uploads/",
    "/api/student/",
)

# Path → allowed HTTP methods (others require auth).
_PUBLIC_METHODS: dict[str, frozenset[str]] = {
    "/": frozenset({"POST"}),
    "/api/status": frozenset({"GET", "POST"}),
    "/api/alert/image": frozenset({"POST"}),
    "/api/mobile/register": frozenset({"POST"}),
}


def hash_password(password: str) -> str:
    return generate_password_hash(password, method="pbkdf2:sha256")


def verify_password(stored_hash: str, password: str) -> bool:
    return check_password_hash(stored_hash, password)


def is_authenticated() -> bool:
    return bool(session.get(PROFESSOR_SESSION_KEY))


def login_professor(username: str, *, remember: bool = False) -> None:
    session[PROFESSOR_SESSION_KEY] = username
    session.permanent = bool(remember)


def logout_professor() -> None:
    session.pop(PROFESSOR_SESSION_KEY, None)


def professor_required(view: Callable):
    """Decorator for routes that must have an active professor session."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        if not is_authenticated():
            if request.path.startswith("/api/"):
                return jsonify({"error": "Authentication required."}), 401
            return redirect(url_for("professor_login_get", next=request.path))
        return view(*args, **kwargs)

    return wrapped


def _normalize_path(path: str) -> str:
    if path != "/" and path.endswith("/"):
        return path.rstrip("/")
    return path or "/"


def is_public_request(req) -> bool:
    path = _normalize_path(req.path)

    if path.startswith("/socket.io"):
        return True

    if path in _PUBLIC_EXACT:
        return True

    for prefix in _PUBLIC_PREFIXES:
        if path.startswith(prefix):
            return True

    allowed = _PUBLIC_METHODS.get(path)
    if allowed and req.method in allowed:
        return True

    return False


_USERNAME_RE = re.compile(r"^[a-zA-Z0-9_]{3,32}$")


def validate_registration(username: str, password: str, password_confirm: str) -> Optional[str]:
    username = (username or "").strip()
    if not _USERNAME_RE.match(username):
        return "Username must be 3–32 characters (letters, numbers, underscore only)."
    if len(password or "") < 6:
        return "Password must be at least 6 characters."
    if password != password_confirm:
        return "Passwords do not match."
    return None


def ensure_default_professor(conn) -> None:
    row = conn.execute("SELECT COUNT(*) AS c FROM professors").fetchone()
    if row["c"] > 0:
        return
    from examshield_payload import utc_now_iso

    conn.execute(
        """
        INSERT INTO professors (username, password_hash, display_name, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (
            DEFAULT_ADMIN_USERNAME,
            hash_password(DEFAULT_ADMIN_PASSWORD),
            "Administrator",
            utc_now_iso(),
        ),
    )


def configure_session(app: Flask) -> None:
    secret = os.environ.get("FLASK_SECRET_KEY", "").strip()
    if not secret:
        secret = os.environ.get("SECRET_KEY", "").strip()
    if not secret:
        secret = "examshield-dev-change-me-in-production"
    app.config["SECRET_KEY"] = secret
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["PERMANENT_SESSION_LIFETIME"] = 60 * 60 * 24 * 30  # 30 days (remember me)


def register_professor_auth(app: Flask, connect) -> None:
    configure_session(app)

    @app.get("/login")
    def professor_login_get():
        if is_authenticated():
            return redirect(url_for("index"))
        return render_template("login.html", error=None)

    @app.post("/login")
    def professor_login_post():
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        remember = request.form.get("remember") == "on"
        next_url = (request.form.get("next") or request.args.get("next") or "").strip()

        if not username or not password:
            return (
                render_template("login.html", error="Username and password are required."),
                401,
            )

        with connect() as conn:
            row = conn.execute(
                """
                SELECT username, password_hash
                FROM professors
                WHERE username = ?
                """,
                (username,),
            ).fetchone()

        if not row or not verify_password(row["password_hash"], password):
            return (
                render_template("login.html", error="Invalid username or password."),
                401,
            )

        login_professor(username, remember=remember)

        if next_url and next_url.startswith("/") and not next_url.startswith("//"):
            return redirect(next_url)
        return redirect(url_for("index"))

    @app.get("/register")
    def professor_register_get():
        if is_authenticated():
            return redirect(url_for("index"))
        return render_template("register.html", error=None)

    @app.post("/register")
    def professor_register_post():
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        password_confirm = request.form.get("password_confirm") or ""
        display_name = (request.form.get("display_name") or "").strip() or username

        err = validate_registration(username, password, password_confirm)
        if err:
            return render_template("register.html", error=err), 400

        from examshield_payload import utc_now_iso

        with connect() as conn:
            existing = conn.execute(
                "SELECT 1 FROM professors WHERE username = ?",
                (username,),
            ).fetchone()
            if existing:
                return (
                    render_template(
                        "register.html",
                        error="That username is already taken. Try another or sign in.",
                    ),
                    409,
                )
            conn.execute(
                """
                INSERT INTO professors (username, password_hash, display_name, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (username, hash_password(password), display_name, utc_now_iso()),
            )

        login_professor(username, remember=False)
        return redirect(url_for("index"))

    @app.get("/logout")
    def professor_logout():
        logout_professor()
        return redirect(url_for("professor_login_get"))

    @app.before_request
    def require_professor_session():
        if request.method == "OPTIONS":
            return None
        if is_public_request(request):
            return None
        if is_authenticated():
            return None
        if request.path.startswith("/api/"):
            return jsonify({"error": "Authentication required."}), 401
        return redirect(url_for("professor_login_get", next=request.path))
