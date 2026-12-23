"""Domain services shared across Studio, Gallery, and Management Tools."""

from __future__ import annotations

from concurrent.futures import Executor
import json
import logging
import re
import secrets
import sqlite3
from pathlib import Path
from typing import Any

from snapshare.config import AppConfig
from snapshare.db import Database, utc_now_iso
from snapshare.face_engine import FaceEngine
from snapshare.media_engine import (
    delete_photo_files,
    process_and_store_jpeg,
    sha256_bytes,
    write_photos_zip,
)
from snapshare.storage import LocalStorage, StorageBackend


try:
    import psycopg
except ImportError:  # pragma: no cover
    psycopg = None


SLUG_RE = re.compile(r"[^a-z0-9]+")


def slugify(value: str, fallback: str = "event") -> str:
    cleaned = SLUG_RE.sub("-", (value or "").lower()).strip("-")
    return cleaned[:48] or fallback


def generate_unique_slug(db: Database, title: str) -> str:
    base = slugify(title)
    candidate = base
    suffix = 2
    while db.query_one("SELECT id FROM events WHERE slug = ?", (candidate,)):
        candidate = f"{base}-{suffix}"
        suffix += 1
    return candidate


def get_studio_settings(db: Database) -> dict[str, Any]:
    row = db.query_one("SELECT * FROM studio_settings ORDER BY id ASC LIMIT 1")
    if row:
        return row
    return {
        "id": 1,
        "studio_name": "SnapShare Studio",
        "tagline": "Live event galleries, automatic folder sync, and AI selfie discovery.",
        "primary_color": "#18312A",
        "accent_color": "#1E5B4B",
        "logo_path": "",
        "website_url": "",
        "contact_email": "",
        "contact_phone": "",
        "instagram_handle": "",
    }


def serialize_photo(
    row: dict[str, Any],
    *,
    guest_token: str = "",
    studio_mode: bool = False,
    match_score: float | None = None,
    confidence_label: str | None = None,
) -> dict[str, Any]:
    photo_id = int(row["id"])
    if studio_mode:
        thumb_url = f"/api/media/studio/{photo_id}/thumb"
        preview_url = f"/api/media/studio/{photo_id}/preview"
        original_url = f"/api/media/studio/{photo_id}/original"
    else:
        thumb_url = f"/api/gallery/{guest_token}/media/{photo_id}/thumb"
        preview_url = f"/api/gallery/{guest_token}/media/{photo_id}/preview"
        original_url = f"/api/gallery/{guest_token}/media/{photo_id}/original"

    payload: dict[str, Any] = {
        "id": photo_id,
        "event_id": int(row["event_id"]),
        "original_filename": row["original_filename"],
        "relative_path": row["relative_path"],
        "file_hash": row["file_hash"],
        "file_size": int(row["file_size"]),
        "width": int(row["width"]),
        "height": int(row["height"]),
        "captured_at": row["captured_at"],
        "uploaded_at": row["uploaded_at"],
        "source": row["source"],
        "status": row["status"],
        "in_portfolio": bool(row["in_portfolio"]),
        "face_indexed": bool(row["face_indexed"]),
        "face_count": int(row["face_count"]),
        "thumb_url": thumb_url,
        "preview_url": preview_url,
        "original_url": original_url,
    }
    if match_score is not None:
        payload["match_score"] = match_score
    if confidence_label is not None:
        payload["confidence_label"] = confidence_label
    return payload


def serialize_event(
    db: Database,
    row: dict[str, Any],
    base_url: str = "",
) -> dict[str, Any]:
    event_id = int(row["id"])
    stats = db.query_one(
        """
        SELECT
            COUNT(*) AS photo_count,
            COALESCE(SUM(CASE WHEN face_indexed = 1 THEN 1 ELSE 0 END), 0) AS indexed_count,
            COALESCE(SUM(face_count), 0) AS total_faces
        FROM photos
        WHERE event_id = ? AND status = 'published'
        """,
        (event_id,),
    ) or {"photo_count": 0, "indexed_count": 0, "total_faces": 0}

    guest_path = f"/g/{row['guest_token']}"
    archive_path_url = f"/archive/{row['archive_token']}"
    prefix = base_url.rstrip("/")

    return {
        "id": event_id,
        "slug": row["slug"],
        "guest_token": row["guest_token"],
        "archive_token": row["archive_token"],
        "title": row["title"],
        "event_type": row["event_type"],
        "event_date": row["event_date"],
        "venue": row["venue"],
        "client_name": row["client_name"],
        "client_email": row["client_email"],
        "status": row["status"],
        "face_search_enabled": bool(row["face_search_enabled"]),
        "allow_bulk_download": bool(row["allow_bulk_download"]),
        "notes": row["notes"],
        "folder_hint": row["folder_hint"],
        "archive_ready": bool(row["archive_ready"]),
        "created_at": row["created_at"],
        "closed_at": row["closed_at"],
        "photo_count": int(stats["photo_count"] or 0),
        "indexed_count": int(stats["indexed_count"] or 0),
        "total_faces": int(stats["total_faces"] or 0),
        "guest_path": guest_path,
        "guest_url": f"{prefix}{guest_path}" if prefix else guest_path,
        "qr_url": f"/api/events/{event_id}/qr.png",
        "archive_url": f"{prefix}{archive_path_url}" if prefix else archive_path_url,
        "archive_download_url": f"/api/events/{event_id}/archive/download",
    }


def create_event_record(db: Database, owner_id: int | None, data: dict[str, Any]) -> dict[str, Any]:
    title = str(data.get("title") or "").strip()
    if not title:
        raise ValueError("Event title is required.")
    slug = generate_unique_slug(db, title)
    guest_token = secrets.token_urlsafe(12)
    archive_token = secrets.token_urlsafe(16)
    now = utc_now_iso()

    event_id = db.insert(
        """
        INSERT INTO events (
            slug, guest_token, archive_token, title, event_type, event_date,
            venue, client_name, client_email, status, face_search_enabled,
            allow_bulk_download, notes, owner_id, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, ?)
        """,
        (
            slug,
            guest_token,
            archive_token,
            title,
            str(data.get("event_type") or "Wedding").strip() or "Wedding",
            str(data.get("event_date") or "").strip(),
            str(data.get("venue") or "").strip(),
            str(data.get("client_name") or "").strip(),
            str(data.get("client_email") or "").strip(),
            1 if data.get("face_search_enabled", True) else 0,
            1 if data.get("allow_bulk_download", True) else 0,
            str(data.get("notes") or "").strip(),
            owner_id,
            now,
        ),
    )
    row = db.query_one("SELECT * FROM events WHERE id = ?", (event_id,))
    assert row is not None
    return row


def _is_unique_violation(exc: Exception) -> bool:
    if isinstance(exc, sqlite3.IntegrityError):
        return True
    if psycopg is not None and isinstance(exc, psycopg.errors.UniqueViolation):
        return True
    return "unique" in str(exc).lower()


def index_photo_faces(
    db: Database,
    face_engine: FaceEngine,
    photo_row: dict[str, Any],
    image_bytes: bytes,
) -> int:
    """Extract and store face embeddings for a photo if face models are loaded."""
    if not face_engine.status()["available"]:
        return 0
    photo_id = int(photo_row["id"])
    event_id = int(photo_row["event_id"])
    detected = face_engine.extract_faces(image_bytes)
    db.execute("DELETE FROM photo_faces WHERE photo_id = ?", (photo_id,))
    now = utc_now_iso()
    for face in detected:
        db.insert(
            """
            INSERT INTO photo_faces (
                photo_id, event_id, bbox_json, confidence, embedding_blob, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                photo_id,
                event_id,
                json.dumps(face.bbox),
                face.confidence,
                face.embedding,
                now,
            ),
        )
    db.execute(
        "UPDATE photos SET face_indexed = 1, face_count = ? WHERE id = ?",
        (len(detected), photo_id),
    )
    return len(detected)


def _run_face_index_safe(
    db: Database,
    face_engine: FaceEngine,
    photo_row: dict[str, Any],
    image_bytes: bytes,
) -> None:
    try:
        index_photo_faces(db, face_engine, photo_row, image_bytes)
    except Exception:  # pragma: no cover - background worker guard
        logging.getLogger(__name__).exception(
            "Background face indexing failed for photo %s", photo_row.get("id")
        )


def ingest_event_photo(
    db: Database,
    config: AppConfig,
    face_engine: FaceEngine,
    event_row: dict[str, Any],
    raw_bytes: bytes,
    filename: str,
    relative_path: str,
    source: str = "manual_import",
    storage: StorageBackend | None = None,
    face_executor: Executor | None = None,
) -> tuple[dict[str, Any], bool]:
    """Validate, store, publish, and face-index an event JPEG photo.

    Returns (photo_row, is_duplicate).
    """
    active_storage = storage or LocalStorage(config.media_dir)
    event_id = int(event_row["id"])
    file_hash = sha256_bytes(raw_bytes)
    existing = db.query_one(
        "SELECT * FROM photos WHERE event_id = ? AND file_hash = ?",
        (event_id, file_hash),
    )
    if existing:
        return existing, True

    processed = process_and_store_jpeg(
        raw_bytes=raw_bytes,
        event_id=event_id,
        original_filename=filename,
        relative_path=relative_path,
        media_dir=active_storage,
        preview_max_dim=config.preview_max_dim,
        thumb_max_dim=config.thumb_max_dim,
    )
    now = utc_now_iso()

    try:
        photo_id = db.insert(
            """
            INSERT INTO photos (
                event_id, original_filename, relative_path, file_hash, file_size,
                width, height, original_path, preview_path, thumb_path,
                captured_at, uploaded_at, source, status, in_portfolio,
                face_indexed, face_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'published', 0, 0, 0)
            """,
            (
                event_id,
                processed.safe_filename,
                processed.safe_relative_path,
                processed.file_hash,
                processed.file_size,
                processed.width,
                processed.height,
                processed.original_rel_path,
                processed.preview_rel_path,
                processed.thumb_rel_path,
                processed.captured_at,
                now,
                source,
            ),
        )
    except Exception as exc:
        if _is_unique_violation(exc):
            delete_photo_files(
                {
                    "original_path": processed.original_rel_path,
                    "preview_path": processed.preview_rel_path,
                    "thumb_path": processed.thumb_rel_path,
                },
                active_storage,
            )
            winner = db.query_one(
                "SELECT * FROM photos WHERE event_id = ? AND file_hash = ?",
                (event_id, file_hash),
            )
            if winner:
                return winner, True
        raise

    photo_row = db.query_one("SELECT * FROM photos WHERE id = ?", (photo_id,))
    assert photo_row is not None
    face_input = processed.preview_bytes or raw_bytes
    if face_executor is not None and face_engine.status()["available"]:
        snapshot = dict(photo_row)
        face_executor.submit(_run_face_index_safe, db, face_engine, snapshot, face_input)
        return snapshot, False
    index_photo_faces(db, face_engine, photo_row, face_input)
    refreshed = db.query_one("SELECT * FROM photos WHERE id = ?", (photo_id,))
    assert refreshed is not None
    return refreshed, False


def build_event_archive(
    db: Database,
    config: AppConfig,
    event_row: dict[str, Any],
    storage: StorageBackend | None = None,
) -> str:
    """Create or refresh the owner ZIP archive for an event and return its relative path."""
    active_storage = storage or LocalStorage(config.media_dir)
    event_id = int(event_row["id"])
    photos = db.query_all(
        "SELECT * FROM photos WHERE event_id = ? AND status = 'published' ORDER BY id ASC",
        (event_id,),
    )
    archive_rel = f"archives/event_{event_id}_{event_row['slug']}.zip"
    manifest = {
        "event_id": event_id,
        "title": event_row["title"],
        "event_type": event_row["event_type"],
        "event_date": event_row["event_date"],
        "venue": event_row["venue"],
        "client_name": event_row["client_name"],
        "closed_at": event_row["closed_at"] or utc_now_iso(),
        "total_photos": len(photos),
        "photos": [
            {
                "id": int(p["id"]),
                "filename": p["original_filename"],
                "relative_path": p["relative_path"],
                "captured_at": p["captured_at"],
                "uploaded_at": p["uploaded_at"],
                "width": int(p["width"]),
                "height": int(p["height"]),
                "sha256": p["file_hash"],
            }
            for p in photos
        ],
    }
    tmp_zip = write_photos_zip(
        photos,
        active_storage,
        dest_rel_path=archive_rel,
        manifest_payload=manifest,
    )
    try:
        tmp_zip.unlink(missing_ok=True)
    except OSError:
        pass
    db.execute(
        "UPDATE events SET archive_path = ?, archive_ready = 1 WHERE id = ?",
        (archive_rel, event_id),
    )
    return archive_rel


def close_event_and_archive(
    db: Database,
    config: AppConfig,
    event_row: dict[str, Any],
    storage: StorageBackend | None = None,
) -> dict[str, Any]:
    event_id = int(event_row["id"])
    closed_at = utc_now_iso()
    db.execute(
        "UPDATE events SET status = 'closed', closed_at = ? WHERE id = ?",
        (closed_at, event_id),
    )
    updated = db.query_one("SELECT * FROM events WHERE id = ?", (event_id,))
    assert updated is not None
    build_event_archive(db, config, updated, storage=storage)
    refreshed = db.query_one("SELECT * FROM events WHERE id = ?", (event_id,))
    assert refreshed is not None
    return refreshed


def reopen_event_record(db: Database, event_id: int) -> dict[str, Any]:
    db.execute(
        "UPDATE events SET status = 'open', closed_at = '' WHERE id = ?",
        (event_id,),
    )
    updated = db.query_one("SELECT * FROM events WHERE id = ?", (event_id,))
    assert updated is not None
    return updated
