"""Public Guest Gallery, AI Selfie Search, and Health diagnostics routes."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from flask import (
    Blueprint,
    after_this_request,
    current_app,
    jsonify,
    render_template,
    request,
    send_file,
)

from snapshare.db import utc_now_iso
from snapshare.media_engine import safe_media_path, write_photos_zip
from snapshare.services import get_studio_settings, serialize_photo


gallery_bp = Blueprint("gallery", __name__)


def _get_deps():
    db = current_app.extensions["snapshare_db"]
    config = current_app.extensions["snapshare_config"]
    face_engine = current_app.extensions["snapshare_face_engine"]
    return db, config, face_engine


def _load_open_event_or_error(guest_token: str):
    db, _, _ = _get_deps()
    event = db.query_one("SELECT * FROM events WHERE guest_token = ?", (guest_token,))
    if not event:
        return None, (jsonify({"error": "Event gallery not found."}), 404)
    if event["status"] != "open":
        return event, (
            jsonify(
                {
                    "error": "Guest access has expired because this event is closed.",
                    "status": "closed",
                }
            ),
            410,
        )
    return event, None


@gallery_bp.get("/api/health")
def api_health():
    db, config, face_engine = _get_deps()
    db_ok, db_err = db.ping()

    media_writable = False
    media_err = None
    disk_free_mb = 0.0
    try:
        config.media_dir.mkdir(parents=True, exist_ok=True)
        probe = config.media_dir / ".health_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        media_writable = True
        usage = shutil.disk_usage(config.media_dir)
        disk_free_mb = round(usage.free / (1024 * 1024), 1)
    except Exception as exc:
        media_err = str(exc)

    face_status = face_engine.status()
    overall_ok = db_ok and media_writable
    status_code = 200 if overall_ok else 503

    return (
        jsonify(
            {
                "ok": overall_ok,
                "database": {
                    "ok": db_ok,
                    "backend": db.backend,
                    "error": db_err,
                },
                "media_storage": {
                    "ok": media_writable,
                    "path": str(config.media_dir),
                    "free_mb": disk_free_mb,
                    "error": media_err,
                },
                "face_models": face_status,
            }
        ),
        status_code,
    )


@gallery_bp.get("/api/branding/logo")
def api_branding_logo():
    db, config, _ = _get_deps()
    settings = get_studio_settings(db)
    rel = settings.get("logo_path") or ""
    if not rel:
        return jsonify({"error": "No studio logo configured."}), 404
    try:
        abs_path = safe_media_path(config.media_dir, rel)
    except PermissionError:
        return jsonify({"error": "Invalid logo path."}), 403
    if not abs_path.exists():
        return jsonify({"error": "Studio logo file missing."}), 404
    return send_file(abs_path, mimetype="image/png", max_age=3600)


@gallery_bp.get("/g/<guest_token>")
def guest_gallery_page(guest_token: str):
    db, _, face_engine = _get_deps()
    settings = get_studio_settings(db)
    event = db.query_one("SELECT * FROM events WHERE guest_token = ?", (guest_token,))
    if not event:
        return render_template("gallery_closed.html", event=None, studio=settings, not_found=True), 404
    if event["status"] != "open":
        return render_template("gallery_closed.html", event=event, studio=settings, not_found=False)

    face_status = face_engine.status()
    face_available = bool(event["face_search_enabled"]) and bool(face_status["available"])
    return render_template(
        "gallery.html",
        event=event,
        studio=settings,
        face_search_available=face_available,
        face_models_loaded=bool(face_status["available"]),
    )


@gallery_bp.get("/api/gallery/<guest_token>/photos")
def api_gallery_photos(guest_token: str):
    db, _, face_engine = _get_deps()
    event, err = _load_open_event_or_error(guest_token)
    if err:
        return err
    assert event is not None

    after_id = request.args.get("after_id", default=0, type=int)
    event_id = int(event["id"])

    if after_id > 0:
        rows = db.query_all(
            """
            SELECT * FROM photos
            WHERE event_id = ? AND status = 'published' AND id > ?
            ORDER BY id DESC
            """,
            (event_id, after_id),
        )
    else:
        rows = db.query_all(
            """
            SELECT * FROM photos
            WHERE event_id = ? AND status = 'published'
            ORDER BY id DESC
            """,
            (event_id,),
        )

    count_row = db.query_one(
        "SELECT COUNT(*) AS cnt FROM photos WHERE event_id = ? AND status = 'published'",
        (event_id,),
    )
    total_count = int(count_row["cnt"]) if count_row else 0
    face_status = face_engine.status()

    return jsonify(
        {
            "event": {
                "id": event_id,
                "title": event["title"],
                "event_type": event["event_type"],
                "event_date": event["event_date"],
                "venue": event["venue"],
                "status": event["status"],
                "allow_bulk_download": bool(event["allow_bulk_download"]),
                "face_search_enabled": bool(event["face_search_enabled"]),
            },
            "face_search_available": bool(event["face_search_enabled"])
            and bool(face_status["available"]),
            "total_count": total_count,
            "photos": [serialize_photo(r, guest_token=guest_token) for r in rows],
        }
    )


@gallery_bp.get("/api/gallery/<guest_token>/media/<int:photo_id>/<variant>")
def api_gallery_media(guest_token: str, photo_id: int, variant: str):
    if variant not in ("thumb", "preview", "original"):
        return jsonify({"error": "Invalid media variant."}), 400
    db, config, _ = _get_deps()
    event, err = _load_open_event_or_error(guest_token)
    if err:
        return err
    assert event is not None

    photo = db.query_one(
        "SELECT * FROM photos WHERE id = ? AND event_id = ? AND status = 'published'",
        (photo_id, int(event["id"])),
    )
    if not photo:
        return jsonify({"error": "Photo not found."}), 404

    col = {"thumb": "thumb_path", "preview": "preview_path", "original": "original_path"}[variant]
    try:
        abs_path = safe_media_path(config.media_dir, photo[col])
    except PermissionError:
        return jsonify({"error": "Invalid media path."}), 403
    if not abs_path.exists():
        return jsonify({"error": "Photo file missing from media directory."}), 404

    download = request.args.get("download") == "1"
    return send_file(
        abs_path,
        mimetype="image/jpeg",
        as_attachment=download,
        download_name=photo["original_filename"],
        max_age=3600,
    )


@gallery_bp.post("/api/gallery/<guest_token>/selfie-search")
def api_gallery_selfie_search(guest_token: str):
    db, config, face_engine = _get_deps()
    event, err = _load_open_event_or_error(guest_token)
    if err:
        return err
    assert event is not None

    if not event["face_search_enabled"]:
        return jsonify({"error": "AI selfie search is disabled for this event."}), 403
    if not face_engine.status()["available"]:
        return jsonify({"error": "AI face models are currently unavailable on this server."}), 503

    uploaded = request.files.get("selfie") or request.files.get("file")
    if uploaded is None:
        return jsonify({"error": "Please capture or upload a selfie image."}), 400

    selfie_bytes = uploaded.read()
    if not selfie_bytes:
        return jsonify({"error": "Uploaded selfie is empty."}), 400

    query_embedding = face_engine.extract_primary_selfie_embedding(selfie_bytes)
    if query_embedding is None:
        return (
            jsonify(
                {
                    "error": (
                        "No clear face detected in the selfie. Try brighter lighting "
                        "and face the camera directly."
                    )
                }
            ),
            400,
        )

    event_id = int(event["id"])
    stored_faces = db.query_all(
        """
        SELECT pf.photo_id, pf.embedding_blob
        FROM photo_faces pf
        JOIN photos p ON p.id = pf.photo_id
        WHERE pf.event_id = ? AND p.status = 'published'
        """,
        (event_id,),
    )
    matches = face_engine.match_selfie(query_embedding, stored_faces)
    if not matches:
        return jsonify({"matches": [], "count": 0, "indexed_faces": len(stored_faces)})

    match_map = {m.photo_id: m for m in matches}
    placeholders = ",".join("?" for _ in matches)
    photo_rows = db.query_all(
        f"SELECT * FROM photos WHERE event_id = ? AND id IN ({placeholders})",
        [event_id, *[m.photo_id for m in matches]],
    )
    row_by_id = {int(r["id"]): r for r in photo_rows}
    ordered = []
    for m in matches:
        row = row_by_id.get(m.photo_id)
        if row:
            ordered.append(
                serialize_photo(
                    row,
                    guest_token=guest_token,
                    match_score=m.score,
                    confidence_label=m.confidence_label,
                )
            )

    return jsonify(
        {
            "matches": ordered,
            "count": len(ordered),
            "indexed_faces": len(stored_faces),
            "threshold": config.face_match_threshold,
        }
    )


def _stream_temp_zip(tmp_zip: Path, download_name: str):
    @after_this_request
    def _cleanup(response):
        try:
            if tmp_zip.exists():
                os.remove(tmp_zip)
        except OSError:
            pass
        return response

    return send_file(
        tmp_zip,
        mimetype="application/zip",
        as_attachment=True,
        download_name=download_name,
    )


@gallery_bp.post("/api/gallery/<guest_token>/download-zip")
def api_gallery_download_selected(guest_token: str):
    db, config, _ = _get_deps()
    event, err = _load_open_event_or_error(guest_token)
    if err:
        return err
    assert event is not None

    payload = request.get_json(silent=True) or {}
    raw_ids = payload.get("photo_ids")
    if raw_ids is None and request.form.get("photo_ids"):
        try:
            raw_ids = json.loads(request.form.get("photo_ids", "[]"))
        except Exception:
            raw_ids = []

    if not isinstance(raw_ids, list) or not raw_ids:
        return jsonify({"error": "Select at least one photo to download."}), 400

    clean_ids = sorted({int(pid) for pid in raw_ids if str(pid).isdigit()})
    if not clean_ids:
        return jsonify({"error": "No valid photo IDs provided."}), 400

    placeholders = ",".join("?" for _ in clean_ids)
    photos = db.query_all(
        f"""
        SELECT * FROM photos
        WHERE event_id = ? AND status = 'published' AND id IN ({placeholders})
        ORDER BY id ASC
        """,
        [int(event["id"]), *clean_ids],
    )
    if not photos:
        return jsonify({"error": "No matching published photos found."}), 404

    tmp_zip = write_photos_zip(photos, config.media_dir)
    return _stream_temp_zip(tmp_zip, f"{event['slug']}-selected.zip")


@gallery_bp.get("/api/gallery/<guest_token>/download-all")
def api_gallery_download_all(guest_token: str):
    db, config, _ = _get_deps()
    event, err = _load_open_event_or_error(guest_token)
    if err:
        return err
    assert event is not None

    if not event["allow_bulk_download"]:
        return jsonify({"error": "Bulk download is disabled for this event."}), 403

    photos = db.query_all(
        "SELECT * FROM photos WHERE event_id = ? AND status = 'published' ORDER BY id ASC",
        (int(event["id"]),),
    )
    if not photos:
        return jsonify({"error": "No photos available yet to download."}), 404

    tmp_zip = write_photos_zip(photos, config.media_dir)
    return _stream_temp_zip(tmp_zip, f"{event['slug']}-collection.zip")


@gallery_bp.post("/api/gallery/<guest_token>/album-selection")
def api_gallery_album_selection(guest_token: str):
    db, _, _ = _get_deps()
    event, err = _load_open_event_or_error(guest_token)
    if err:
        return err
    assert event is not None

    payload = request.get_json(silent=True) or {}
    client_name = str(payload.get("client_name") or "").strip()
    if not client_name:
        return jsonify({"error": "Your name is required for an album selection."}), 400

    photo_ids = payload.get("photo_ids") or []
    clean_ids = [int(pid) for pid in photo_ids if str(pid).isdigit()]
    if not clean_ids:
        return jsonify({"error": "Select at least one photo for the album."}), 400

    title = str(payload.get("title") or f"{event['title']} Favorites").strip()
    now = utc_now_iso()
    sel_id = db.insert(
        """
        INSERT INTO album_selections (
            event_id, client_name, client_email, title, photo_ids_json,
            notes, status, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, 'submitted', ?, ?)
        """,
        (
            int(event["id"]),
            client_name,
            str(payload.get("client_email") or "").strip(),
            title,
            json.dumps(clean_ids),
            str(payload.get("notes") or "").strip(),
            now,
            now,
        ),
    )
    return jsonify({"id": sel_id, "status": "submitted", "photo_count": len(clean_ids)}), 201


@gallery_bp.post("/api/gallery/<guest_token>/review")
def api_gallery_submit_review(guest_token: str):
    db, _, _ = _get_deps()
    event, err = _load_open_event_or_error(guest_token)
    if err:
        return err
    assert event is not None

    payload = request.get_json(silent=True) or {}
    reviewer = str(payload.get("reviewer_name") or "").strip()
    comment = str(payload.get("comment") or "").strip()
    rating = int(payload.get("rating") or 5)
    rating = max(1, min(5, rating))

    if not reviewer or not comment:
        return jsonify({"error": "Name and review comment are required."}), 400

    rev_id = db.insert(
        """
        INSERT INTO reviews (event_id, reviewer_name, rating, comment, featured, approved, created_at)
        VALUES (?, ?, ?, ?, 0, 0, ?)
        """,
        (int(event["id"]), reviewer, rating, comment, utc_now_iso()),
    )
    return jsonify({"id": rev_id, "status": "submitted"}), 201
