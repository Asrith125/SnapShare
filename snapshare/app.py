"""Flask application factory for SnapShare AI."""

from __future__ import annotations

from datetime import timedelta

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
from snapshare.storage import LocalStorage, SupabaseStorage
from snapshare.supabase_auth import SupabaseAuthClient


def create_app(config_overrides: dict | None = None) -> Flask:
    """Create and configure a SnapShare AI Flask application instance."""
    config: AppConfig = load_config(config_overrides)

    app = Flask(
        __name__,
        template_folder=str(config.base_dir / "templates"),
        static_folder=str(config.base_dir / "static"),
    )
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)  # type: ignore[method-assign]
    app.secret_key = config.secret_key
    app.config["MAX_CONTENT_LENGTH"] = config.max_upload_mb * 1024 * 1024
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

    db = Database(config.database_url)
    init_schema(db, config)

    face_engine = FaceEngine(
        models_dir=config.face_models_dir,
        yunet_filename=config.yunet_model_filename,
        sface_filename=config.sface_model_filename,
        match_threshold=config.face_match_threshold,
    )

    if config.supabase_url and config.supabase_service_role_key:
        storage = SupabaseStorage(
            supabase_url=config.supabase_url,
            service_role_key=config.supabase_service_role_key,
            bucket=config.supabase_storage_bucket,
        )
    else:
        storage = LocalStorage(config.media_dir)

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
    app.extensions["snapshare_face_engine"] = face_engine
    app.extensions["snapshare_storage"] = storage
    app.extensions["snapshare_supabase_auth"] = supabase_auth

    app.register_blueprint(studio_bp)
    app.register_blueprint(gallery_bp)
    app.register_blueprint(tools_bp)

    @app.after_request
    def _commit_auth_cookies(response):
        return apply_auth_cookies(response)

    @app.context_processor
    def inject_globals():
        return {
            "studio": get_studio_settings(db),
            "current_user": get_current_user(),
            "supabase_auth_enabled": config.supabase_auth_enabled,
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
