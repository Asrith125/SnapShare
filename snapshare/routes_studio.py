"""Studio workspace, authentication, folder sync, QR, and archive routes."""

from __future__ import annotations

import io
import os
from urllib.parse import urlparse

from hmac import compare_digest

from flask import (
    Blueprint,
    current_app,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from werkzeug.security import check_password_hash

from snapshare.auth import (
    get_current_user,
    get_supabase_auth,
    login_required,
    login_user,
    logout_user,
    queue_supabase_auth_cookies,
    resolve_authorized_studio_user,
)
from snapshare.db import utc_now_iso
from snapshare.supabase_auth import SupabaseAuthError
from snapshare.media_engine import (
    MediaValidationError,
    delete_photo_files,
    generate_qr_png,
)
from snapshare.services import (
    build_event_archive,
    close_event_and_archive,
    create_event_record,
    get_studio_settings,
    index_photo_faces,
    ingest_event_photo,
    reopen_event_record,
    serialize_event,
    serialize_photo,
)


studio_bp = Blueprint("studio", __name__)


def _get_deps():
    db = current_app.extensions["snapshare_db"]
    config = current_app.extensions["snapshare_config"]
    face_engine = current_app.extensions["snapshare_face_engine"]
    storage = current_app.extensions["snapshare_storage"]
    return db, config, face_engine, storage


def _public_base_url() -> str:
    configured = os.environ.get("PUBLIC_BASE_URL", "").strip()
    if configured:
        return configured.rstrip("/")
    return request.host_url.rstrip("/")


def _is_safe_next_url(target: str) -> bool:
    if not target:
        return False
    parsed = urlparse(target)
    return not parsed.scheme and not parsed.netloc and target.startswith("/")


@studio_bp.get("/")
def index():
    db, _, face_engine, _ = _get_deps()
    settings = get_studio_settings(db)
    user = get_current_user()
    portfolio_photos = db.query_all(
        """
        SELECT p.*, e.title AS event_title
        FROM photos p
        JOIN events e ON e.id = p.event_id
        WHERE p.in_portfolio = 1 AND p.status = 'published'
        ORDER BY p.id DESC
        LIMIT 6
        """
    )
    stats_row = db.query_one(
        """
        SELECT
            (SELECT COUNT(*) FROM events WHERE status = 'open') AS live_events,
            (SELECT COUNT(*) FROM photos WHERE status = 'published') AS total_photos,
            (SELECT COALESCE(SUM(face_count), 0) FROM photos WHERE status = 'published') AS total_faces
        """
    ) or {"live_events": 0, "total_photos": 0, "total_faces": 0}
    return render_template(
        "index.html",
        studio=settings,
        user=user,
        portfolio_photos=portfolio_photos,
        studio_stats={
            "live_events": int(stats_row["live_events"] or 0),
            "total_photos": int(stats_row["total_photos"] or 0),
            "total_faces": int(stats_row["total_faces"] or 0),
        },
        face_status=face_engine.status(),
    )


@studio_bp.route("/login", methods=["GET", "POST"])
def login():
    db, config, _, _ = _get_deps()
    settings = get_studio_settings(db)
    supa_auth = get_supabase_auth()
    if get_current_user() is not None:
        return redirect(url_for("studio.studio_dashboard"))

    error = None
    notice = request.args.get("notice", "").strip()
    next_url = request.args.get("next") or request.form.get("next") or ""
    if request.method == "POST":
        email = str(request.form.get("email") or "").strip().lower()
        password = str(request.form.get("password") or "")
        if supa_auth is not None:
            try:
                auth_data = supa_auth.sign_in_with_password(email, password)
                access_token = str(auth_data.get("access_token") or "")
                refresh_token = str(auth_data.get("refresh_token") or "")
                claims = supa_auth.get_claims(access_token)
                if not claims:
                    error = "Could not verify Supabase Auth token."
                else:
                    user = resolve_authorized_studio_user(
                        db=db,
                        config=config,
                        supabase_uid=str(claims.get("sub") or ""),
                        email=str(claims.get("email") or email),
                        claims=claims,
                    )
                    if user is None:
                        error = "Signed in with Supabase, but this email is not authorized for Studio access."
                        return (
                            render_template(
                                "login.html",
                                studio=settings,
                                error=error,
                                notice=notice,
                                next_url=next_url,
                                show_demo_hint=False,
                                demo_email="",
                                demo_password="",
                            ),
                            403,
                        )
                    queue_supabase_auth_cookies(access_token, refresh_token)
                    if _is_safe_next_url(next_url):
                        return redirect(next_url)
                    return redirect(url_for("studio.studio_dashboard"))
            except SupabaseAuthError as exc:
                error = exc.message
        else:
            user = db.query_one("SELECT * FROM users WHERE LOWER(email) = ?", (email,))
            if user and user.get("password_hash") and check_password_hash(user["password_hash"], password):
                login_user(user)
                if _is_safe_next_url(next_url):
                    return redirect(next_url)
                return redirect(url_for("studio.studio_dashboard"))
            error = "Invalid studio email or password."

    return render_template(
        "login.html",
        studio=settings,
        error=error,
        notice=notice,
        next_url=next_url,
        show_demo_hint=config.expose_demo_login_hint and supa_auth is None,
        demo_email=config.default_studio_email,
        demo_password=config.default_studio_password,
    )


@studio_bp.route("/signup", methods=["GET", "POST"])
def signup():
    db, config, _, _ = _get_deps()
    settings = get_studio_settings(db)
    supa_auth = get_supabase_auth()
    if supa_auth is None:
        return redirect(url_for("studio.login"))
    if get_current_user() is not None:
        return redirect(url_for("studio.studio_dashboard"))

    error = None
    notice = None
    if request.method == "POST":
        name = str(request.form.get("name") or "").strip() or "Studio Photographer"
        email = str(request.form.get("email") or "").strip().lower()
        password = str(request.form.get("password") or "")
        setup_passcode = str(request.form.get("setup_passcode") or "")

        if not email or len(password) < 8:
            error = "Enter a valid email and a password of at least 8 characters."
        else:
            is_preauthorized_admin = email in set(config.studio_admin_emails)
            is_invited_member = bool(
                db.query_one(
                    "SELECT id FROM team_members WHERE LOWER(email) = ? AND active = 1",
                    (email,),
                )
            )
            is_existing_user = bool(
                db.query_one("SELECT id FROM users WHERE LOWER(email) = ?", (email,))
            )
            has_valid_passcode = bool(
                setup_passcode and compare_digest(setup_passcode, config.default_studio_password)
            )

            if not (is_preauthorized_admin or is_invited_member or is_existing_user or has_valid_passcode):
                return (
                    render_template(
                        "signup.html",
                        studio=settings,
                        error="Valid Studio Setup Password (STUDIO_PASSWORD) or invited email is required.",
                        notice=None,
                    ),
                    403,
                )

            role_for_user = "owner" if (is_preauthorized_admin or has_valid_passcode) else "member"
            try:
                if config.supabase_service_role_key:
                    created = supa_auth.admin_create_user(email, password, name=name)
                    uid = str(created.get("id") or "")
                    session_data = supa_auth.sign_in_with_password(email, password)
                else:
                    redirect_url = f"{_public_base_url()}/auth/callback"
                    signup_resp = supa_auth.sign_up(
                        email,
                        password,
                        name=name,
                        email_redirect_to=redirect_url,
                    )
                    uid = str((signup_resp.get("user") or {}).get("id") or "")
                    session_data = signup_resp if signup_resp.get("access_token") else {}

                existing = db.query_one("SELECT id FROM users WHERE LOWER(email) = ?", (email,))
                if existing:
                    db.execute(
                        "UPDATE users SET name = ?, role = ?, supabase_uid = COALESCE(NULLIF(?, ''), supabase_uid) WHERE id = ?",
                        (name, role_for_user, uid, int(existing["id"])),
                    )
                else:
                    db.insert(
                        """
                        INSERT INTO users (email, name, password_hash, role, supabase_uid, created_at)
                        VALUES (?, ?, '', ?, ?, ?)
                        """,
                        (email, name, role_for_user, uid or None, utc_now_iso()),
                    )

                access_token = str(session_data.get("access_token") or "")
                refresh_token = str(session_data.get("refresh_token") or "")
                if access_token:
                    queue_supabase_auth_cookies(access_token, refresh_token)
                    return redirect(url_for("studio.studio_dashboard"))

                notice = "Account created in Supabase Auth. Check your email to confirm, then sign in."
            except SupabaseAuthError as exc:
                error = exc.message

    return render_template("signup.html", studio=settings, error=error, notice=notice)


@studio_bp.route("/auth/forgot-password", methods=["GET", "POST"])
def forgot_password():
    db, _, _, _ = _get_deps()
    settings = get_studio_settings(db)
    supa_auth = get_supabase_auth()
    if supa_auth is None:
        return redirect(url_for("studio.login"))

    error = None
    notice = None
    if request.method == "POST":
        email = str(request.form.get("email") or "").strip().lower()
        if not email:
            error = "Enter your Studio email address."
        else:
            try:
                supa_auth.send_password_recovery(
                    email,
                    redirect_to=f"{_public_base_url()}/auth/callback",
                )
                notice = "If that account exists in Supabase Auth, a password recovery email was sent."
            except SupabaseAuthError as exc:
                error = exc.message
    return render_template("forgot_password.html", studio=settings, error=error, notice=notice)


@studio_bp.get("/auth/callback")
def auth_callback():
    db, config, _, _ = _get_deps()
    settings = get_studio_settings(db)
    supa_auth = get_supabase_auth()
    if supa_auth is None:
        return redirect(url_for("studio.login"))

    code = request.args.get("code", "").strip()
    flow_type = request.args.get("type", "").strip()
    if code:
        try:
            session_data = supa_auth.exchange_pkce_code(code)
            access_token = str(session_data.get("access_token") or "")
            refresh_token = str(session_data.get("refresh_token") or "")
            claims = supa_auth.get_claims(access_token)
            if claims:
                user = resolve_authorized_studio_user(
                    db=db,
                    config=config,
                    supabase_uid=str(claims.get("sub") or ""),
                    email=str(claims.get("email") or ""),
                    claims=claims,
                )
                if user:
                    queue_supabase_auth_cookies(access_token, refresh_token)
                    if flow_type == "recovery":
                        return redirect(url_for("studio.reset_password_page"))
                    return redirect(url_for("studio.studio_dashboard"))
            return redirect(url_for("studio.login", notice="Email verified. Sign in if authorized."))
        except SupabaseAuthError:
            return redirect(url_for("studio.login", notice="Verification link expired or invalid."))

    return render_template("auth_callback.html", studio=settings)


@studio_bp.post("/api/auth/session")
def api_exchange_session():
    db, config, _, _ = _get_deps()
    supa_auth = get_supabase_auth()
    if supa_auth is None:
        return jsonify({"error": "Supabase Auth is not enabled."}), 400

    payload = request.get_json(silent=True) or {}
    access_token = str(payload.get("access_token") or "").strip()
    refresh_token = str(payload.get("refresh_token") or "").strip()
    if not access_token:
        return jsonify({"error": "Missing access_token."}), 400

    try:
        claims = supa_auth.get_claims(access_token)
    except Exception:
        claims = None
    if not claims:
        return jsonify({"error": "Invalid or expired Supabase token."}), 401

    user = resolve_authorized_studio_user(
        db=db,
        config=config,
        supabase_uid=str(claims.get("sub") or ""),
        email=str(claims.get("email") or ""),
        claims=claims,
    )
    if user is None:
        return jsonify({"error": "Your Supabase account is not authorized for this Studio workspace."}), 403

    queue_supabase_auth_cookies(access_token, refresh_token)
    return jsonify({"authenticated": True, "user": user})


@studio_bp.get("/api/auth/session")
@login_required
def api_get_session():
    return jsonify({"authenticated": True, "user": get_current_user()})


@studio_bp.route("/auth/reset-password", methods=["GET", "POST"])
@login_required
def reset_password_page():
    db, _, _, _ = _get_deps()
    settings = get_studio_settings(db)
    supa_auth = get_supabase_auth()
    if supa_auth is None:
        return redirect(url_for("studio.studio_tools"))

    error = None
    if request.method == "POST":
        new_pw = str(request.form.get("new_password") or "")
        if len(new_pw) < 8:
            error = "Password must be at least 8 characters."
        else:
            token = getattr(g, "supabase_access_token", "")
            try:
                supa_auth.update_password(token, new_pw)
                return redirect(url_for("studio.studio_dashboard"))
            except SupabaseAuthError as exc:
                error = exc.message

    return render_template("reset_password.html", studio=settings, error=error)


@studio_bp.post("/logout")
def logout():
    logout_user()
    return redirect(url_for("studio.login"))


@studio_bp.get("/studio")
@login_required
def studio_dashboard():
    db, _, face_engine, _ = _get_deps()
    settings = get_studio_settings(db)
    user = get_current_user()
    base_url = _public_base_url()
    rows = db.query_all("SELECT * FROM events ORDER BY id DESC")
    events = [serialize_event(db, r, base_url=base_url) for r in rows]
    requested_event_id = request.args.get("event", type=int)
    valid_ids = {int(ev["id"]) for ev in events}
    if requested_event_id in valid_ids:
        active_event_id = requested_event_id
    else:
        active_event_id = events[0]["id"] if events else None

    return render_template(
        "studio.html",
        studio=settings,
        user=user,
        events=events,
        active_event_id=active_event_id,
        face_status=face_engine.status(),
    )


@studio_bp.get("/studio/tools")
@login_required
def studio_tools():
    db, _, _, _ = _get_deps()
    settings = get_studio_settings(db)
    user = get_current_user()
    events = db.query_all("SELECT id, title, event_date, status FROM events ORDER BY id DESC")
    return render_template(
        "studio_tools.html",
        studio=settings,
        user=user,
        events=events,
    )


@studio_bp.get("/portfolio")
def public_portfolio():
    db, _, _, _ = _get_deps()
    settings = get_studio_settings(db)
    photos = db.query_all(
        """
        SELECT p.*, e.title AS event_title, e.event_type
        FROM photos p
        JOIN events e ON e.id = p.event_id
        WHERE p.in_portfolio = 1 AND p.status = 'published'
        ORDER BY p.id DESC
        LIMIT 36
        """
    )
    reviews = db.query_all(
        """
        SELECT r.*, e.title AS event_title
        FROM reviews r
        LEFT JOIN events e ON e.id = r.event_id
        WHERE r.approved = 1
        ORDER BY r.featured DESC, r.id DESC
        LIMIT 12
        """
    )
    return render_template(
        "portfolio.html",
        studio=settings,
        photos=photos,
        reviews=reviews,
    )


@studio_bp.get("/api/media/public-portfolio/<int:photo_id>/<variant>")
def api_portfolio_media(photo_id: int, variant: str):
    if variant not in ("thumb", "preview"):
        return jsonify({"error": "Invalid variant."}), 400
    db, _, _, storage = _get_deps()
    photo = db.query_one(
        "SELECT * FROM photos WHERE id = ? AND in_portfolio = 1 AND status = 'published'",
        (photo_id,),
    )
    if not photo:
        return jsonify({"error": "Portfolio photo not found."}), 404
    col = "thumb_path" if variant == "thumb" else "preview_path"
    try:
        resp = storage.send_media(photo[col], "image/jpeg", max_age=3600)
    except PermissionError:
        return jsonify({"error": "Invalid media path."}), 403
    if resp is None:
        return jsonify({"error": "Photo file missing."}), 404
    return resp


@studio_bp.get("/archive/<archive_token>")
def public_archive_page(archive_token: str):
    db, _, _, storage = _get_deps()
    settings = get_studio_settings(db)
    event = db.query_one("SELECT * FROM events WHERE archive_token = ?", (archive_token,))
    if not event:
        return render_template("archive.html", studio=settings, event=None), 404
    serialized = serialize_event(db, event, base_url=_public_base_url())
    archive_size_mb = 0.0
    if event["archive_path"] and hasattr(storage, "resolve_path"):
        try:
            arc_abs = storage.resolve_path(event["archive_path"])
            if arc_abs.exists():
                archive_size_mb = round(arc_abs.stat().st_size / (1024 * 1024), 2)
        except PermissionError:
            pass
    return render_template(
        "archive.html",
        studio=settings,
        event=serialized,
        archive_size_mb=archive_size_mb,
    )


@studio_bp.get("/archive/<archive_token>/download")
def public_archive_download(archive_token: str):
    db, config, _, storage = _get_deps()
    event = db.query_one("SELECT * FROM events WHERE archive_token = ?", (archive_token,))
    if not event:
        return jsonify({"error": "Archive not found."}), 404
    if event["status"] != "closed":
        return jsonify({"error": "Archive becomes downloadable once the event is closed."}), 409

    archive_rel = event["archive_path"] or ""
    if not archive_rel or not storage.exists(archive_rel):
        archive_rel = build_event_archive(db, config, event, storage=storage)

    resp = storage.send_media(
        archive_rel,
        "application/zip",
        download=True,
        download_name=f"{event['slug']}-owner-archive.zip",
        max_age=0,
    )
    if resp is None:
        return jsonify({"error": "Archive file missing."}), 404
    return resp


# --- Studio Event APIs ---


@studio_bp.get("/api/events")
@login_required
def api_list_events():
    db, _, _, _ = _get_deps()
    base_url = _public_base_url()
    rows = db.query_all("SELECT * FROM events ORDER BY id DESC")
    return jsonify({"events": [serialize_event(db, r, base_url=base_url) for r in rows]})


@studio_bp.post("/api/events")
@login_required
def api_create_event():
    db, _, _, _ = _get_deps()
    user = get_current_user()
    payload = request.get_json(silent=True) or request.form.to_dict() or {}
    try:
        event = create_event_record(db, int(user["id"]) if user else None, payload)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"event": serialize_event(db, event, base_url=_public_base_url())}), 201


@studio_bp.get("/api/events/<int:event_id>")
@login_required
def api_get_event(event_id: int):
    db, _, face_engine, _ = _get_deps()
    event = db.query_one("SELECT * FROM events WHERE id = ?", (event_id,))
    if not event:
        return jsonify({"error": "Event not found."}), 404
    photos = db.query_all(
        "SELECT * FROM photos WHERE event_id = ? ORDER BY id DESC",
        (event_id,),
    )
    return jsonify(
        {
            "event": serialize_event(db, event, base_url=_public_base_url()),
            "photos": [serialize_photo(p, studio_mode=True) for p in photos],
            "face_status": face_engine.status(),
        }
    )


@studio_bp.patch("/api/events/<int:event_id>")
@login_required
def api_update_event(event_id: int):
    db, _, _, _ = _get_deps()
    event = db.query_one("SELECT * FROM events WHERE id = ?", (event_id,))
    if not event:
        return jsonify({"error": "Event not found."}), 404

    payload = request.get_json(silent=True) or {}
    allowed_str = ("title", "event_type", "event_date", "venue", "client_name", "client_email", "notes", "folder_hint")
    updates: list[str] = []
    params: list = []

    for field in allowed_str:
        if field in payload:
            val = str(payload[field] or "").strip()
            if field == "title" and not val:
                return jsonify({"error": "Event title cannot be empty."}), 400
            updates.append(f"{field} = ?")
            params.append(val)

    for bool_field in ("face_search_enabled", "allow_bulk_download"):
        if bool_field in payload:
            updates.append(f"{bool_field} = ?")
            params.append(1 if bool(payload[bool_field]) else 0)

    if updates:
        params.append(event_id)
        db.execute(f"UPDATE events SET {', '.join(updates)} WHERE id = ?", params)

    updated = db.query_one("SELECT * FROM events WHERE id = ?", (event_id,))
    assert updated is not None
    return jsonify({"event": serialize_event(db, updated, base_url=_public_base_url())})


@studio_bp.post("/api/events/<int:event_id>/close")
@login_required
def api_close_event(event_id: int):
    db, config, _, storage = _get_deps()
    event = db.query_one("SELECT * FROM events WHERE id = ?", (event_id,))
    if not event:
        return jsonify({"error": "Event not found."}), 404
    updated = close_event_and_archive(db, config, event, storage=storage)
    return jsonify({"event": serialize_event(db, updated, base_url=_public_base_url())})


@studio_bp.post("/api/events/<int:event_id>/reopen")
@login_required
def api_reopen_event(event_id: int):
    db, _, _, _ = _get_deps()
    event = db.query_one("SELECT * FROM events WHERE id = ?", (event_id,))
    if not event:
        return jsonify({"error": "Event not found."}), 404
    updated = reopen_event_record(db, event_id)
    return jsonify({"event": serialize_event(db, updated, base_url=_public_base_url())})


@studio_bp.delete("/api/events/<int:event_id>")
@login_required
def api_delete_event(event_id: int):
    db, _, _, storage = _get_deps()
    event = db.query_one("SELECT * FROM events WHERE id = ?", (event_id,))
    if not event:
        return jsonify({"error": "Event not found."}), 404

    photos = db.query_all("SELECT * FROM photos WHERE event_id = ?", (event_id,))
    for p in photos:
        delete_photo_files(p, storage)
    if event["archive_path"]:
        storage.delete(event["archive_path"])
    storage.delete(f"qr/{event_id}.png")

    db.execute("DELETE FROM events WHERE id = ?", (event_id,))
    return jsonify({"deleted": True, "event_id": event_id})


@studio_bp.get("/api/events/<int:event_id>/sync-manifest")
@login_required
def api_sync_manifest(event_id: int):
    db, _, _, _ = _get_deps()
    event = db.query_one("SELECT * FROM events WHERE id = ?", (event_id,))
    if not event:
        return jsonify({"error": "Event not found."}), 404

    published = db.query_all(
        """
        SELECT id, original_filename, relative_path, file_hash, file_size, uploaded_at, status
        FROM photos
        WHERE event_id = ? AND status = 'published'
        ORDER BY id ASC
        """,
        (event_id,),
    )
    return jsonify(
        {
            "event_id": event_id,
            "status": event["status"],
            "folder_hint": event["folder_hint"],
            "published_count": len(published),
            "published": published,
        }
    )


@studio_bp.post("/api/events/<int:event_id>/photos")
@login_required
def api_upload_event_photos(event_id: int):
    db, config, face_engine, media_storage = _get_deps()
    event = db.query_one("SELECT * FROM events WHERE id = ?", (event_id,))
    if not event:
        return jsonify({"error": "Event not found."}), 404

    files = request.files.getlist("files")
    if not files and "file" in request.files:
        files = [request.files["file"]]
    if not files:
        return jsonify({"error": "No JPEG photo files uploaded."}), 400

    rel_paths = request.form.getlist("relative_paths")
    single_rel = request.form.get("relative_path", "")
    source = str(request.form.get("source") or "manual_import").strip()
    if source not in ("folder_sync", "manual_import"):
        source = "manual_import"

    folder_hint = str(request.form.get("folder_hint") or "").strip()
    if folder_hint and folder_hint != event["folder_hint"]:
        db.execute("UPDATE events SET folder_hint = ? WHERE id = ?", (folder_hint, event_id))

    face_executor = current_app.extensions.get("snapshare_face_executor")
    uploaded_results = []
    errors = []

    for idx, storage in enumerate(files):
        filename = storage.filename or f"photo_{idx + 1}.jpg"
        rel_path = (
            rel_paths[idx]
            if idx < len(rel_paths) and rel_paths[idx]
            else (single_rel if len(files) == 1 and single_rel else filename)
        )
        raw_bytes = storage.read()
        try:
            photo_row, is_dup = ingest_event_photo(
                db=db,
                config=config,
                face_engine=face_engine,
                event_row=event,
                raw_bytes=raw_bytes,
                filename=filename,
                relative_path=rel_path,
                source=source,
                storage=media_storage,
                face_executor=face_executor,
            )
            uploaded_results.append(
                {
                    "status": photo_row["status"],
                    "verified": True,
                    "duplicate": is_dup,
                    "photo": serialize_photo(photo_row, studio_mode=True),
                }
            )
        except MediaValidationError as exc:
            errors.append({"filename": filename, "error": str(exc)})

    if not uploaded_results and errors:
        return jsonify({"error": errors[0]["error"], "errors": errors}), 400

    first = uploaded_results[0]
    return (
        jsonify(
            {
                "status": "published",
                "verified": True,
                "duplicate": first["duplicate"] if len(uploaded_results) == 1 else False,
                "photo": first["photo"] if len(uploaded_results) == 1 else None,
                "results": uploaded_results,
                "errors": errors,
                "uploaded_count": len(uploaded_results),
            }
        ),
        201 if not all(r["duplicate"] for r in uploaded_results) else 200,
    )


@studio_bp.post("/api/events/<int:event_id>/reindex-faces")
@login_required
def api_reindex_event_faces(event_id: int):
    db, _, face_engine, storage = _get_deps()
    event = db.query_one("SELECT * FROM events WHERE id = ?", (event_id,))
    if not event:
        return jsonify({"error": "Event not found."}), 404
    if not face_engine.status()["available"]:
        return jsonify({"error": "Face models are not available on this server."}), 503

    photos = db.query_all(
        "SELECT * FROM photos WHERE event_id = ? AND status = 'published'",
        (event_id,),
    )
    total_faces = 0
    for photo in photos:
        try:
            raw_bytes = (
                storage.get_bytes(photo["preview_path"])
                if photo.get("preview_path")
                else None
            ) or storage.get_bytes(photo["original_path"])
            if raw_bytes:
                total_faces += index_photo_faces(db, face_engine, photo, raw_bytes)
        except Exception:
            continue

    return jsonify({"indexed_photos": len(photos), "total_faces": total_faces})


@studio_bp.get("/api/events/<int:event_id>/qr.png")
@login_required
def api_event_qr(event_id: int):
    db, _, _, storage = _get_deps()
    event = db.query_one("SELECT * FROM events WHERE id = ?", (event_id,))
    if not event:
        return jsonify({"error": "Event not found."}), 404

    guest_url = f"{_public_base_url()}/g/{event['guest_token']}"
    qr_rel = f"qr/{event_id}.png"
    qr_bytes = generate_qr_png(guest_url, storage, qr_rel)
    download = request.args.get("download") == "1"

    return send_file(
        io.BytesIO(qr_bytes),
        mimetype="image/png",
        as_attachment=download,
        download_name=f"{event['slug']}-guest-qr.png",
        max_age=0,
    )


@studio_bp.get("/api/events/<int:event_id>/archive/download")
@login_required
def api_studio_archive_download(event_id: int):
    db, config, _, storage = _get_deps()
    event = db.query_one("SELECT * FROM events WHERE id = ?", (event_id,))
    if not event:
        return jsonify({"error": "Event not found."}), 404

    archive_rel = build_event_archive(db, config, event, storage=storage)
    resp = storage.send_media(
        archive_rel,
        "application/zip",
        download=True,
        download_name=f"{event['slug']}-owner-archive.zip",
        max_age=0,
    )
    if resp is None:
        return jsonify({"error": "Archive file missing."}), 404
    return resp


@studio_bp.patch("/api/photos/<int:photo_id>")
@login_required
def api_update_photo(photo_id: int):
    db, _, _, _ = _get_deps()
    photo = db.query_one("SELECT * FROM photos WHERE id = ?", (photo_id,))
    if not photo:
        return jsonify({"error": "Photo not found."}), 404

    payload = request.get_json(silent=True) or {}
    if "in_portfolio" in payload:
        db.execute(
            "UPDATE photos SET in_portfolio = ? WHERE id = ?",
            (1 if bool(payload["in_portfolio"]) else 0, photo_id),
        )
    updated = db.query_one("SELECT * FROM photos WHERE id = ?", (photo_id,))
    assert updated is not None
    return jsonify({"photo": serialize_photo(updated, studio_mode=True)})


@studio_bp.post("/api/events/<int:event_id>/photos/bulk")
@login_required
def api_bulk_event_photos(event_id: int):
    db, _, _, storage = _get_deps()
    event = db.query_one("SELECT * FROM events WHERE id = ?", (event_id,))
    if not event:
        return jsonify({"error": "Event not found."}), 404

    payload = request.get_json(silent=True) or {}
    action = str(payload.get("action") or "").strip().lower()
    raw_ids = payload.get("photo_ids") or []
    clean_ids = sorted({int(pid) for pid in raw_ids if str(pid).isdigit()})
    if not clean_ids:
        return jsonify({"error": "Select at least one photo."}), 400

    placeholders = ",".join("?" for _ in clean_ids)
    params: list = [event_id, *clean_ids]

    if action in ("portfolio_add", "portfolio_remove"):
        val = 1 if action == "portfolio_add" else 0
        db.execute(
            f"UPDATE photos SET in_portfolio = ? WHERE event_id = ? AND id IN ({placeholders})",
            [val, *params],
        )
        return jsonify({"updated": len(clean_ids), "action": action})

    if action == "delete":
        photos = db.query_all(
            f"SELECT * FROM photos WHERE event_id = ? AND id IN ({placeholders})",
            params,
        )
        for p in photos:
            delete_photo_files(p, storage)
        db.execute(
            f"DELETE FROM photos WHERE event_id = ? AND id IN ({placeholders})",
            params,
        )
        return jsonify({"deleted": len(photos), "action": action})

    return jsonify({"error": "Unsupported bulk photo action."}), 400


@studio_bp.delete("/api/photos/<int:photo_id>")
@login_required
def api_delete_photo(photo_id: int):
    db, _, _, storage = _get_deps()
    photo = db.query_one("SELECT * FROM photos WHERE id = ?", (photo_id,))
    if not photo:
        return jsonify({"error": "Photo not found."}), 404
    delete_photo_files(photo, storage)
    db.execute("DELETE FROM photos WHERE id = ?", (photo_id,))
    return jsonify({"deleted": True, "photo_id": photo_id})


@studio_bp.get("/api/media/studio/<int:photo_id>/<variant>")
@login_required
def api_studio_media(photo_id: int, variant: str):
    if variant not in ("thumb", "preview", "original"):
        return jsonify({"error": "Invalid variant."}), 400
    db, _, _, storage = _get_deps()
    photo = db.query_one("SELECT * FROM photos WHERE id = ?", (photo_id,))
    if not photo:
        return jsonify({"error": "Photo not found."}), 404
    col = {"thumb": "thumb_path", "preview": "preview_path", "original": "original_path"}[variant]
    try:
        resp = storage.send_media(photo[col], "image/jpeg", max_age=3600)
    except PermissionError:
        return jsonify({"error": "Invalid path."}), 403
    if resp is None:
        return jsonify({"error": "Photo file missing."}), 404
    return resp
