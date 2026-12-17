from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import tempfile
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Any, Callable

from flask import Flask, abort, jsonify, request, send_from_directory, session
from werkzeug.security import check_password_hash, generate_password_hash


PROJECT_DIR = Path(__file__).resolve().parent
EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
STATIC_FILES = {
    "index.html",
    "details.html",
    "invite.html",
    "image1.jpg",
    "og-image.jpg",
    "desktop_arti.webm",
    "mobile_arti.webm",
    "ganesh_mantra.mp3",
    "wedding_song.mp3",
}


def create_app(test_config: dict[str, Any] | None = None) -> Flask:
    app = Flask(__name__, static_folder=None)
    default_database = default_database_path(app.instance_path)
    app.config.from_mapping(
        DATABASE=default_database,
        SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE") == "1",
        MAX_CONTENT_LENGTH=4 * 1024 * 1024,
    )
    if test_config:
        app.config.update(test_config)

    Path(app.config["DATABASE"]).parent.mkdir(parents=True, exist_ok=True)
    initialize_database(app.config["DATABASE"])

    def connect_db() -> sqlite3.Connection:
        connection = sqlite3.connect(app.config["DATABASE"])
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def current_user() -> sqlite3.Row | None:
        user_id = session.get("user_id")
        if not isinstance(user_id, int):
            return None
        connection = connect_db()
        try:
            return connection.execute(
                "SELECT id, email FROM users WHERE id = ?", (user_id,)
            ).fetchone()
        finally:
            connection.close()

    def login_required(view: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(view)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            user = current_user()
            if user is None:
                return jsonify(error="Please log in to continue."), 401
            return view(user, *args, **kwargs)

        return wrapped

    @app.errorhandler(413)
    def request_too_large(_error: Exception) -> tuple[Any, int]:
        return jsonify(error="Request is too large."), 413

    @app.get("/")
    @app.get("/index.html")
    def home() -> Any:
        return send_from_directory(PROJECT_DIR, "index.html")

    @app.get("/<path:filename>")
    def static_file(filename: str) -> Any:
        if filename not in STATIC_FILES:
            abort(404)
        return send_from_directory(PROJECT_DIR, filename)

    @app.get("/api/session")
    def api_session() -> Any:
        user = current_user()
        if user is None:
            return jsonify(authenticated=False)
        return jsonify(authenticated=True, email=user["email"])

    @app.post("/api/signup")
    def api_signup() -> Any:
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error="Send email and password as JSON."), 400
        email = str(body.get("email", "")).strip().lower()
        password = body.get("password")
        if len(email) > 254 or not EMAIL_PATTERN.fullmatch(email):
            return jsonify(error="Enter a valid email address."), 400
        if not isinstance(password, str) or len(password) < 8:
            return jsonify(error="Password must be at least 8 characters."), 400

        connection = connect_db()
        try:
            cursor = connection.execute(
                "INSERT INTO users (email, password_hash, created_at) VALUES (?, ?, ?)",
                (email, generate_password_hash(password), utc_now()),
            )
            connection.commit()
            user_id = cursor.lastrowid
        except sqlite3.IntegrityError:
            return jsonify(error="An account with this email already exists."), 409
        finally:
            connection.close()

        session.clear()
        session["user_id"] = user_id
        return jsonify(authenticated=True, email=email), 201

    @app.post("/api/login")
    def api_login() -> Any:
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify(error="Send email and password as JSON."), 400
        email = str(body.get("email", "")).strip().lower()
        password = body.get("password")
        if not isinstance(password, str):
            return jsonify(error="Email or password is incorrect."), 401

        connection = connect_db()
        try:
            user = connection.execute(
                "SELECT id, email, password_hash FROM users WHERE email = ?", (email,)
            ).fetchone()
        finally:
            connection.close()
        if user is None or not check_password_hash(user["password_hash"], password):
            return jsonify(error="Email or password is incorrect."), 401

        session.clear()
        session["user_id"] = user["id"]
        return jsonify(authenticated=True, email=user["email"])

    @app.post("/api/logout")
    def api_logout() -> Any:
        session.clear()
        return jsonify(authenticated=False)

    @app.get("/api/invitation")
    @login_required
    def get_invitation(user: sqlite3.Row) -> Any:
        connection = connect_db()
        try:
            row = connection.execute(
                "SELECT data, share_token, updated_at FROM invitations WHERE user_id = ?",
                (user["id"],),
            ).fetchone()
        finally:
            connection.close()
        if row is None:
            return jsonify(invitation=None, token=None, updated_at=None)
        return jsonify(
            invitation=json.loads(row["data"]),
            token=row["share_token"],
            updated_at=row["updated_at"],
        )

    @app.put("/api/invitation")
    @login_required
    def save_invitation(user: sqlite3.Row) -> Any:
        body = request.get_json(silent=True)
        invitation = body.get("invitation") if isinstance(body, dict) else None
        if not isinstance(invitation, dict):
            return jsonify(error="Invitation data is required."), 400
        required_sections = ("couple", "hosts", "event", "venue", "schedule", "media", "footer")
        if any(not isinstance(invitation.get(section), dict) for section in required_sections):
            return jsonify(error="Invitation data is incomplete."), 400
        if not isinstance(invitation["schedule"].get("events"), list):
            return jsonify(error="The event schedule must be a list."), 400

        serialized = json.dumps(invitation, ensure_ascii=False, separators=(",", ":"))
        if len(serialized.encode("utf-8")) > 3_800_000:
            return jsonify(error="Invitation data is too large to save."), 413

        connection = connect_db()
        try:
            existing = connection.execute(
                "SELECT share_token FROM invitations WHERE user_id = ?", (user["id"],)
            ).fetchone()
            share_token = existing["share_token"] if existing else secrets.token_urlsafe(24)
            updated_at = utc_now()
            connection.execute(
                """INSERT INTO invitations (user_id, share_token, data, updated_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(user_id) DO UPDATE SET
                     share_token = excluded.share_token,
                     data = excluded.data,
                     updated_at = excluded.updated_at""",
                (user["id"], share_token, serialized, updated_at),
            )
            connection.commit()
        finally:
            connection.close()
        return jsonify(token=share_token, updated_at=updated_at)

    @app.post("/api/invitation/share")
    @login_required
    def create_share_link(user: sqlite3.Row) -> Any:
        connection = connect_db()
        try:
            row = connection.execute(
                "SELECT share_token FROM invitations WHERE user_id = ?", (user["id"],)
            ).fetchone()
        finally:
            connection.close()
        if row is None:
            return jsonify(error="Save the invitation before sharing it."), 400
        return jsonify(token=row["share_token"])

    @app.get("/api/shared/<token>")
    def get_shared_invitation(token: str) -> Any:
        connection = connect_db()
        try:
            row = connection.execute(
                "SELECT data FROM invitations WHERE share_token = ?", (token,)
            ).fetchone()
        finally:
            connection.close()
        if row is None:
            return jsonify(error="Invitation link is invalid or expired."), 404
        return jsonify(invitation=json.loads(row["data"]))

    return app


def initialize_database(database_path: str) -> None:
    connection = sqlite3.connect(database_path)
    try:
        connection.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS invitations (
                user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                share_token TEXT NOT NULL UNIQUE,
                data TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        connection.commit()
    finally:
        connection.close()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def default_database_path(instance_path: str) -> str:
    if os.environ.get("VERCEL") == "1":
        return str(Path(tempfile.gettempdir()) / "wedding_invites.sqlite3")
    return str(Path(instance_path) / "wedding_invites.sqlite3")


app = create_app()


if __name__ == "__main__":
    app.run(
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "5000")),
        debug=os.environ.get("FLASK_DEBUG") == "1",
    )