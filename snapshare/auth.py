"""Authentication and protected-route helpers for SnapShare Studio."""

from __future__ import annotations

import time
from functools import wraps
from typing import Any, Callable

from flask import current_app, g, jsonify, redirect, render_template, request, session, url_for

from snapshare.db import utc_now_iso
from snapshare.supabase_auth import TokenExpiredError


ACCESS_COOKIE = "sb-access-token"
REFRESH_COOKIE = "sb-refresh-token"


def get_supabase_auth():
    return current_app.extensions.get("snapshare_supabase_auth")


def is_supabase_auth_enabled() -> bool:
    return get_supabase_auth() is not None


def queue_supabase_auth_cookies(access_token: str, refresh_token: str = "") -> None:
    g._pending_auth_cookies = (access_token, refresh_token)
    g._clear_auth_cookies = False


def queue_clear_auth_cookies() -> None:
    g._pending_auth_cookies = None
    g._clear_auth_cookies = True


def apply_auth_cookies(response):
    """Persist or clear HttpOnly Supabase session cookies on the outgoing response."""
    secure = bool(request.is_secure)
    if getattr(g, "_clear_auth_cookies", False):
        response.delete_cookie(ACCESS_COOKIE, path="/")
        response.delete_cookie(REFRESH_COOKIE, path="/")
        return response

    pending = getattr(g, "_pending_auth_cookies", None)
    if pending:
        access_token, refresh_token = pending
        response.set_cookie(
            ACCESS_COOKIE,
            access_token,
            max_age=60 * 60 * 24 * 7,
            httponly=True,
            samesite="Lax",
            secure=secure,
            path="/",
        )
        if refresh_token:
            response.set_cookie(
                REFRESH_COOKIE,
                refresh_token,
                max_age=60 * 60 * 24 * 30,
                httponly=True,
                samesite="Lax",
                secure=secure,
                path="/",
            )
    return response


def resolve_authorized_studio_user(
    db,
    config,
    supabase_uid: str,
    email: str,
    claims: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Resolve and authorize a verified Supabase Auth user against Studio users."""
    clean_email = (email or "").strip().lower()
    if not supabase_uid and not clean_email:
        return None

    user = None
    if supabase_uid:
        user = db.query_one(
            "SELECT id, email, name, role, supabase_uid, created_at FROM users WHERE supabase_uid = ?",
            (supabase_uid,),
        )
    if user is None and clean_email:
        user = db.query_one(
            "SELECT id, email, name, role, supabase_uid, created_at FROM users WHERE LOWER(email) = ?",
            (clean_email,),
        )
        if user is not None and supabase_uid and not user.get("supabase_uid"):
            db.execute(
                "UPDATE users SET supabase_uid = ? WHERE id = ?",
                (supabase_uid, int(user["id"])),
            )
            user["supabase_uid"] = supabase_uid

    if user is not None:
        user["auth_provider"] = "supabase"
        return user

    # Allow designated admin emails or active team_members to provision a Studio record
    app_meta = (claims or {}).get("app_metadata") or {}
    role_to_grant = None
    display_name = clean_email.split("@")[0] if clean_email else "Studio Member"
    if clean_email and clean_email in set(config.studio_admin_emails):
        role_to_grant = "owner"
        display_name = "Lead Photographer"
    elif app_meta.get("snapshare_role") in ("owner", "member"):
        role_to_grant = str(app_meta["snapshare_role"])
    elif clean_email:
        member = db.query_one(
            "SELECT id, name FROM team_members WHERE LOWER(email) = ? AND active = 1",
            (clean_email,),
        )
        if member:
            role_to_grant = "member"
            display_name = member["name"]

    if not role_to_grant:
        return None

    new_id = db.insert(
        """
        INSERT INTO users (email, name, password_hash, role, supabase_uid, created_at)
        VALUES (?, ?, '', ?, ?, ?)
        """,
        (clean_email, display_name, role_to_grant, supabase_uid or None, utc_now_iso()),
    )
    created = db.query_one(
        "SELECT id, email, name, role, supabase_uid, created_at FROM users WHERE id = ?",
        (new_id,),
    )
    if created:
        created["auth_provider"] = "supabase"
    return created


def _get_bearer_or_cookie_token() -> str:
    auth_header = request.headers.get("Authorization", "").strip()
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return request.cookies.get(ACCESS_COOKIE, "").strip()


def get_current_user() -> dict[str, Any] | None:
    if hasattr(g, "current_user"):
        return g.current_user

    db = current_app.extensions["snapshare_db"]
    config = current_app.extensions["snapshare_config"]
    supa_auth = get_supabase_auth()

    if supa_auth is not None:
        g.auth_forbidden = False
        access_token = _get_bearer_or_cookie_token()
        refresh_token = request.cookies.get(REFRESH_COOKIE, "").strip()
        claims = None

        if access_token:
            try:
                claims = supa_auth.get_claims(access_token)
                # Proactively refresh if token is within 60 seconds of expiry
                exp = claims.get("exp") if claims else None
                if claims and exp is not None and (float(exp) - time.time() < 60) and refresh_token:
                    refreshed = supa_auth.refresh_session(refresh_token)
                    if refreshed and refreshed.get("access_token"):
                        new_claims = supa_auth.get_claims(refreshed["access_token"])
                        if new_claims:
                            claims = new_claims
                            access_token = refreshed["access_token"]
                            queue_supabase_auth_cookies(
                                access_token,
                                refreshed.get("refresh_token", refresh_token),
                            )
            except TokenExpiredError:
                if refresh_token:
                    refreshed = supa_auth.refresh_session(refresh_token)
                    if refreshed and refreshed.get("access_token"):
                        try:
                            claims = supa_auth.get_claims(refreshed["access_token"])
                        except TokenExpiredError:
                            claims = None
                        if claims:
                            access_token = refreshed["access_token"]
                            queue_supabase_auth_cookies(
                                access_token,
                                refreshed.get("refresh_token", refresh_token),
                            )
                if claims is None:
                    queue_clear_auth_cookies()
        elif refresh_token:
            refreshed = supa_auth.refresh_session(refresh_token)
            if refreshed and refreshed.get("access_token"):
                try:
                    claims = supa_auth.get_claims(refreshed["access_token"])
                except TokenExpiredError:
                    claims = None
                if claims:
                    access_token = refreshed["access_token"]
                    queue_supabase_auth_cookies(
                        access_token,
                        refreshed.get("refresh_token", refresh_token),
                    )
            if claims is None:
                queue_clear_auth_cookies()

        if not claims:
            g.current_user = None
            return None

        g.supabase_access_token = access_token
        g.supabase_claims = claims
        user = resolve_authorized_studio_user(
            db=db,
            config=config,
            supabase_uid=str(claims.get("sub") or ""),
            email=str(claims.get("email") or ""),
            claims=claims,
        )
        if user is None:
            g.auth_forbidden = True
            g.current_user = None
            return None

        g.current_user = user
        return user

    # Local fallback session auth when Supabase Auth is not configured
    user_id = session.get("user_id")
    if not user_id:
        g.current_user = None
        return None
    user = db.query_one(
        "SELECT id, email, name, role, supabase_uid, created_at FROM users WHERE id = ?",
        (int(user_id),),
    )
    if user is None:
        session.clear()
    else:
        user["auth_provider"] = "local"
    g.current_user = user
    return user


def login_user(user_row: dict) -> None:
    session.clear()
    session["user_id"] = int(user_row["id"])
    session["user_email"] = user_row["email"]
    session["user_name"] = user_row["name"]
    session.permanent = True


def logout_user() -> None:
    supa_auth = get_supabase_auth()
    if supa_auth is not None:
        token = _get_bearer_or_cookie_token()
        if token:
            supa_auth.sign_out(token)
        queue_clear_auth_cookies()
    session.clear()
    if hasattr(g, "current_user"):
        g.current_user = None


def login_required(fn: Callable) -> Callable:
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if getattr(g, "auth_forbidden", False):
            msg = "Your Supabase account is not authorized for this Studio workspace."
            if request.path.startswith("/api/") or request.is_json:
                return jsonify({"error": msg}), 403
            return render_template("error.html", code=403, message=msg), 403
        if user is None:
            if request.path.startswith("/api/") or request.is_json:
                return jsonify({"error": "Authentication required."}), 401
            return redirect(url_for("studio.login", next=request.path))
        return fn(*args, **kwargs)

    return wrapper


def owner_required(fn: Callable) -> Callable:
    @wraps(fn)
    @login_required
    def wrapper(*args, **kwargs):
        user = get_current_user()
        if not user or user.get("role") != "owner":
            msg = "Studio owner permissions are required for this action."
            if request.path.startswith("/api/") or request.is_json:
                return jsonify({"error": msg}), 403
            return render_template("error.html", code=403, message=msg), 403
        return fn(*args, **kwargs)

    return wrapper
