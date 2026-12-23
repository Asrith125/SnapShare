"""Authentication helpers for SnapShare Studio."""

from __future__ import annotations

from functools import wraps
from typing import Callable

from flask import current_app, g, jsonify, redirect, request, session, url_for


def get_current_user() -> dict | None:
    if hasattr(g, "current_user"):
        return g.current_user
    user_id = session.get("user_id")
    if not user_id:
        g.current_user = None
        return None
    db = current_app.extensions["snapshare_db"]
    user = db.query_one(
        "SELECT id, email, name, role, created_at FROM users WHERE id = ?",
        (int(user_id),),
    )
    if user is None:
        session.clear()
    g.current_user = user
    return user


def login_user(user_row: dict) -> None:
    session.clear()
    session["user_id"] = int(user_row["id"])
    session["user_email"] = user_row["email"]
    session["user_name"] = user_row["name"]
    session.permanent = True


def logout_user() -> None:
    session.clear()
    if hasattr(g, "current_user"):
        g.current_user = None


def login_required(fn: Callable) -> Callable:
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if user is None:
            if request.path.startswith("/api/") or request.is_json:
                return jsonify({"error": "Authentication required."}), 401
            return redirect(url_for("studio.login", next=request.path))
        return fn(*args, **kwargs)

    return wrapper
