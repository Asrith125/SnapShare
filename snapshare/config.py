"""Application configuration for SnapShare AI."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _normalize_database_url(raw_url: str, instance_dir: Path) -> str:
    cleaned = (raw_url or "").strip()
    if not cleaned:
        db_path = (instance_dir / "snapshare.db").resolve()
        return f"sqlite:///{db_path.as_posix()}"
    if cleaned.startswith("postgres://"):
        return "postgresql://" + cleaned[len("postgres://") :]
    return cleaned


def _resolve_secret_key(instance_dir: Path) -> str:
    env_key = os.environ.get("SECRET_KEY", "").strip()
    if env_key:
        return env_key
    instance_dir.mkdir(parents=True, exist_ok=True)
    key_file = instance_dir / ".secret_key"
    if key_file.exists():
        stored = key_file.read_text(encoding="utf-8").strip()
        if stored:
            return stored
    generated = secrets.token_hex(32)
    key_file.write_text(generated, encoding="utf-8")
    return generated


@dataclass(frozen=True)
class AppConfig:
    base_dir: Path
    instance_dir: Path
    media_dir: Path
    face_models_dir: Path
    database_url: str
    secret_key: str
    default_studio_email: str
    default_studio_password: str
    default_studio_name: str
    max_upload_mb: int
    preview_max_dim: int
    thumb_max_dim: int
    face_match_threshold: float
    yunet_model_filename: str
    sface_model_filename: str
    expose_demo_login_hint: bool
    supabase_url: str
    supabase_service_role_key: str
    supabase_storage_bucket: str
    supabase_publishable_key: str
    s3_endpoint: str
    s3_bucket: str
    s3_region: str
    s3_access_key_id: str
    s3_secret_access_key: str
    s3_key_prefix: str
    s3_presigned_redirects: bool
    async_face_indexing: bool
    studio_admin_emails: tuple[str, ...]

    @property
    def supabase_auth_enabled(self) -> bool:
        return bool(self.supabase_url and self.supabase_publishable_key)

    @property
    def s3_storage_enabled(self) -> bool:
        return bool(
            self.s3_endpoint
            and self.s3_bucket
            and self.s3_access_key_id
            and self.s3_secret_access_key
        )


def load_config(overrides: dict | None = None) -> AppConfig:
    overrides = overrides or {}
    instance_dir = Path(
        overrides.get(
            "INSTANCE_DIR",
            os.environ.get("SNAPSHARE_INSTANCE_DIR", BASE_DIR / "instance"),
        )
    ).resolve()
    media_dir = Path(
        overrides.get(
            "MEDIA_DIR",
            os.environ.get("MEDIA_DIR", BASE_DIR / "media"),
        )
    ).resolve()
    face_models_dir = Path(
        overrides.get(
            "FACE_MODELS_DIR",
            os.environ.get("FACE_MODELS_DIR", BASE_DIR / "models"),
        )
    ).resolve()

    instance_dir.mkdir(parents=True, exist_ok=True)
    media_dir.mkdir(parents=True, exist_ok=True)
    for sub in ("originals", "previews", "thumbs", "qr", "archives", "branding"):
        (media_dir / sub).mkdir(parents=True, exist_ok=True)

    raw_db = overrides.get("DATABASE_URL", os.environ.get("DATABASE_URL", ""))
    secret_key = overrides.get("SECRET_KEY") or _resolve_secret_key(instance_dir)
    is_hosted = bool(
        os.environ.get("RENDER", "").strip()
        or os.environ.get("RAILWAY_ENVIRONMENT", "").strip()
        or os.environ.get("RAILWAY_PUBLIC_DOMAIN", "").strip()
        or os.environ.get("SPACE_ID", "").strip()
    )

    return AppConfig(
        base_dir=BASE_DIR,
        instance_dir=instance_dir,
        media_dir=media_dir,
        face_models_dir=face_models_dir,
        database_url=_normalize_database_url(str(raw_db), instance_dir),
        secret_key=str(secret_key),
        default_studio_email=str(
            overrides.get(
                "STUDIO_EMAIL",
                os.environ.get("STUDIO_EMAIL", "studio@snapshare.local"),
            )
        ).strip().lower(),
        default_studio_password=str(
            overrides.get(
                "STUDIO_PASSWORD",
                os.environ.get("STUDIO_PASSWORD", "snapshare-studio"),
            )
        ),
        default_studio_name=str(
            overrides.get(
                "STUDIO_NAME",
                os.environ.get("STUDIO_NAME", "SnapShare Studio"),
            )
        ).strip(),
        max_upload_mb=int(os.environ.get("MAX_UPLOAD_MB", "40")),
        preview_max_dim=int(os.environ.get("PREVIEW_MAX_DIM", "1800")),
        thumb_max_dim=int(os.environ.get("THUMB_MAX_DIM", "520")),
        face_match_threshold=float(os.environ.get("FACE_MATCH_THRESHOLD", "0.363")),
        yunet_model_filename=os.environ.get(
            "YUNET_MODEL_FILENAME", "face_detection_yunet_2023mar.onnx"
        ),
        sface_model_filename=os.environ.get(
            "SFACE_MODEL_FILENAME", "face_recognition_sface_2021dec.onnx"
        ),
        expose_demo_login_hint=not is_hosted
        and os.environ.get("HIDE_DEMO_LOGIN_HINT", "0") != "1",
        supabase_url=str(
            overrides.get("SUPABASE_URL", os.environ.get("SUPABASE_URL", ""))
        ).strip(),
        supabase_service_role_key=str(
            overrides.get(
                "SUPABASE_SERVICE_ROLE_KEY",
                os.environ.get("SUPABASE_SERVICE_ROLE_KEY", ""),
            )
        ).strip(),
        supabase_storage_bucket=str(
            overrides.get(
                "SUPABASE_STORAGE_BUCKET",
                os.environ.get("SUPABASE_STORAGE_BUCKET", "snapshare-media"),
            )
        ).strip()
        or "snapshare-media",
        supabase_publishable_key=str(
            overrides.get(
                "SUPABASE_PUBLISHABLE_KEY",
                os.environ.get(
                    "SUPABASE_PUBLISHABLE_KEY",
                    os.environ.get("SUPABASE_ANON_KEY", ""),
                ),
            )
        ).strip(),
        s3_endpoint=str(
            overrides.get(
                "S3_ENDPOINT",
                os.environ.get("S3_ENDPOINT") or os.environ.get("AWS_ENDPOINT_URL", ""),
            )
        ).strip(),
        s3_bucket=str(
            overrides.get(
                "S3_BUCKET",
                os.environ.get("S3_BUCKET") or os.environ.get("AWS_S3_BUCKET_NAME", ""),
            )
        ).strip(),
        s3_region=str(
            overrides.get(
                "S3_REGION",
                os.environ.get("S3_REGION") or os.environ.get("AWS_DEFAULT_REGION", "auto"),
            )
        ).strip()
        or "auto",
        s3_access_key_id=str(
            overrides.get(
                "S3_ACCESS_KEY_ID",
                os.environ.get("S3_ACCESS_KEY_ID") or os.environ.get("AWS_ACCESS_KEY_ID", ""),
            )
        ).strip(),
        s3_secret_access_key=str(
            overrides.get(
                "S3_SECRET_ACCESS_KEY",
                os.environ.get("S3_SECRET_ACCESS_KEY") or os.environ.get("AWS_SECRET_ACCESS_KEY", ""),
            )
        ).strip(),
        s3_key_prefix=str(
            overrides.get("S3_KEY_PREFIX", os.environ.get("S3_KEY_PREFIX", ""))
        ).strip(),
        s3_presigned_redirects=str(
            overrides.get(
                "S3_PRESIGNED_REDIRECTS",
                os.environ.get("S3_PRESIGNED_REDIRECTS", "1"),
            )
        ).strip().lower()
        not in ("0", "false", "no"),
        async_face_indexing=str(
            overrides.get(
                "ASYNC_FACE_INDEXING",
                os.environ.get("ASYNC_FACE_INDEXING", "1" if is_hosted else "0"),
            )
        ).strip().lower()
        in ("1", "true", "yes"),
        studio_admin_emails=tuple(
            sorted(
                {
                    e.strip().lower()
                    for e in (
                        str(
                            overrides.get(
                                "STUDIO_ADMIN_EMAILS",
                                os.environ.get("STUDIO_ADMIN_EMAILS", ""),
                            )
                        ).split(",")
                        + [
                            str(
                                overrides.get(
                                    "STUDIO_EMAIL",
                                    os.environ.get("STUDIO_EMAIL", "studio@snapshare.local"),
                                )
                            ).strip().lower()
                        ]
                    )
                    if e.strip()
                }
            )
        ),
    )
