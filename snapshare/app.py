"""Flask application factory for SnapShare AI."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
from datetime import timedelta
from pathlib import Path

from flask import Flask, jsonify, render_template, request
from werkzeug.middleware.proxy_fix import ProxyFix

from snapshare.auth import apply_auth_cookies, get_current_user
from snapshare.config import AppConfig, load_config
from snapshare.db import Database
from snapshare.face_engine import FaceEngine
from snapshare.routes_gallery import gallery_bp
from snapshare.routes_studio import studio_bp
from snapshare.routes_tools import tools_bp
from snapshare.schema import init_schema
from snapshare.services import get_studio_settings
from snapshare.storage import LocalStorage, S3Storage, SupabaseStorage
from snapshare.supabase_auth import SupabaseAuthClient


def _compute_static_version(static_dir: Path) -> str:
    """Build a short fingerprint from CSS/JS assets for cache-busting."""
    h = hashlib.sha256()
    for folder in ("css", "js"):
        target = static_dir / folder
        if target.exists():
            for p in sorted(target.iterdir()):
                if p.is_file():
                    stat = p.stat()
                    h.update(f"{p.name}:{stat.st_mtime_ns}:{stat.st_size};".encode())
    return h.hexdigest()[:10]


def create_app(config_overrides: dict | None = None) -> Flask:
    """Create and configure a SnapShare AI Flask application instance."""
    config: AppConfig = load_config(config_overrides)

    static_dir = config.base_dir / "static"
    asset_version = _compute_static_version(static_dir)

    app = Flask(
        __name__,
        template_folder=str(config.base_dir / "templates"),
        static_folder=str(static_dir),
    )
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)  # type: ignore[method-assign]
    app.secret_key = config.secret_key
    app.config["MAX_CONTENT_LENGTH"] = config.max_upload_mb * 1024 * 1024
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

    db = Database(config.database_url)
    db_init_error: str | None = None
    try:
        init_schema(db, config)
    except Exception as exc:
        app.logger.exception("Database initialization failed during startup")
        db_init_error = str(exc)

    face_engine = FaceEngine(
        models_dir=config.face_models_dir,
        yunet_filename=config.yunet_model_filename,
        sface_filename=config.sface_model_filename,
        match_threshold=config.face_match_threshold,
    )

    if config.s3_storage_enabled:
        storage = S3Storage(
            endpoint_url=config.s3_endpoint,
            bucket=config.s3_bucket,
            access_key_id=config.s3_access_key_id,
            secret_access_key=config.s3_secret_access_key,
            region=config.s3_region,
            key_prefix=config.s3_key_prefix,
            presigned_redirects=config.s3_presigned_redirects,
            fallback_local=LocalStorage(config.media_dir),
        )
    elif config.supabase_url and config.supabase_service_role_key:
        storage = SupabaseStorage(
            supabase_url=config.supabase_url,
            service_role_key=config.supabase_service_role_key,
            bucket=config.supabase_storage_bucket,
        )
    else:
        storage = LocalStorage(config.media_dir)

    face_executor = (
        ThreadPoolExecutor(max_workers=1, thread_name_prefix="snapshare-faces")
        if config.async_face_indexing
        else None
    )

    if config.supabase_auth_enabled:
        supabase_auth = SupabaseAuthClient(
            supabase_url=config.supabase_url,
            publishable_key=config.supabase_publishable_key,
            service_role_key=config.supabase_service_role_key,
        )
    else:
        supabase_auth = None

    app.extensions["snapshare_config"] = config
    app.extensions["snapshare_db"] = db
    app.extensions["snapshare_db_init_error"] = db_init_error
    app.extensions["snapshare_face_engine"] = face_engine
    app.extensions["snapshare_face_executor"] = face_executor
    app.extensions["snapshare_storage"] = storage
    app.extensions["snapshare_supabase_auth"] = supabase_auth

    app.register_blueprint(studio_bp)
    app.register_blueprint(gallery_bp)
    app.register_blueprint(tools_bp)

    @app.before_request
    def _ensure_db_initialized():
        if request.path.startswith("/static/"):
            return None
        pending_err = app.extensions.get("snapshare_db_init_error")
        if not pending_err:
            return None
        try:
            init_schema(db, config)
            app.extensions["snapshare_db_init_error"] = None
            return None
        except Exception as exc:
            app.extensions["snapshare_db_init_error"] = str(exc)
            if request.path == "/api/health":
                return None
            if request.path.startswith("/api/"):
                return (
                    jsonify(
                        {
                            "error": "Database connection unavailable.",
                            "detail": str(exc),
                        }
                    ),
                    503,
                )
            return (
                render_template(
                    "error.html",
                    code=503,
                    message=f"Database connection unavailable: {exc}",
                ),
                503,
            )

    @app.after_request
    def _commit_auth_cookies(response):
        return apply_auth_cookies(response)

    @app.context_processor
    def inject_globals():
        if app.extensions.get("snapshare_db_init_error"):
            return {
                "studio": {
                    "studio_name": config.default_studio_name,
                    "tagline": "",
                    "primary_color": "#18312A",
                    "accent_color": "#1E5B4B",
                    "logo_path": "",
                    "contact_email": "",
                    "instagram_handle": "",
                },
                "current_user": None,
                "supabase_auth_enabled": config.supabase_auth_enabled,
                "asset_version": asset_version,
            }
        try:
            studio = get_studio_settings(db)
            user = get_current_user()
        except Exception:
            studio = {
                "studio_name": config.default_studio_name,
                "tagline": "",
                "primary_color": "#18312A",
                "accent_color": "#1E5B4B",
                "logo_path": "",
                "contact_email": "",
                "instagram_handle": "",
            }
            user = None
        return {
            "studio": studio,
            "current_user": user,
            "supabase_auth_enabled": config.supabase_auth_enabled,
            "asset_version": asset_version,
        }

    @app.errorhandler(404)
    def handle_404(_err):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Endpoint or resource not found."}), 404
        return render_template("error.html", code=404, message="Page not found."), 404

    @app.errorhandler(413)
    def handle_413(_err):
        return (
            jsonify({"error": f"Upload exceeds max size limit ({config.max_upload_mb} MB)."}),
            413,
        )

    return app
