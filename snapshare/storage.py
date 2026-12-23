"""Pluggable media storage backends (Local filesystem and Supabase Storage)."""

from __future__ import annotations

import io
import os
import shutil
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

import requests
from flask import Response, send_file


class StorageBackend(Protocol):
    backend_name: str

    def put_bytes(self, rel_path: str, data: bytes, content_type: str = "application/octet-stream") -> None: ...

    def get_bytes(self, rel_path: str) -> bytes | None: ...

    def exists(self, rel_path: str) -> bool: ...

    def delete(self, rel_path: str) -> None: ...

    def send_media(
        self,
        rel_path: str,
        mimetype: str,
        *,
        download: bool = False,
        download_name: str | None = None,
        max_age: int = 3600,
    ) -> Response | None: ...

    def status(self) -> dict: ...


def validate_rel_path(rel_path: str) -> str:
    cleaned = (rel_path or "").replace("\\", "/").lstrip("/")
    parts = [p for p in cleaned.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        raise PermissionError("Invalid relative media path.")
    return "/".join(parts)


class LocalStorage:
    """Store media files inside a configured local directory."""

    backend_name = "local"

    def __init__(self, media_dir: Path) -> None:
        self.media_dir = Path(media_dir).resolve()
        self.media_dir.mkdir(parents=True, exist_ok=True)
        for sub in ("originals", "previews", "thumbs", "qr", "archives", "branding"):
            (self.media_dir / sub).mkdir(parents=True, exist_ok=True)

    def resolve_path(self, rel_path: str) -> Path:
        safe_rel = validate_rel_path(rel_path)
        target = (self.media_dir / safe_rel).resolve()
        try:
            target.relative_to(self.media_dir)
        except ValueError as exc:
            raise PermissionError("Attempted path traversal outside media directory.") from exc
        return target

    def put_bytes(self, rel_path: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        target = self.resolve_path(rel_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def get_bytes(self, rel_path: str) -> bytes | None:
        target = self.resolve_path(rel_path)
        if not target.exists():
            return None
        return target.read_bytes()

    def exists(self, rel_path: str) -> bool:
        return self.resolve_path(rel_path).exists()

    def delete(self, rel_path: str) -> None:
        try:
            target = self.resolve_path(rel_path)
            if target.exists():
                target.unlink()
        except Exception:
            pass

    def send_media(
        self,
        rel_path: str,
        mimetype: str,
        *,
        download: bool = False,
        download_name: str | None = None,
        max_age: int = 3600,
    ) -> Response | None:
        target = self.resolve_path(rel_path)
        if not target.exists():
            return None
        return send_file(
            target,
            mimetype=mimetype,
            as_attachment=download,
            download_name=download_name,
            max_age=max_age,
        )

    def status(self) -> dict:
        writable = False
        err = None
        free_mb = 0.0
        try:
            self.media_dir.mkdir(parents=True, exist_ok=True)
            probe = self.media_dir / ".health_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            writable = True
            usage = shutil.disk_usage(self.media_dir)
            free_mb = round(usage.free / (1024 * 1024), 1)
        except Exception as exc:
            err = str(exc)
        return {
            "ok": writable,
            "backend": self.backend_name,
            "path": str(self.media_dir),
            "free_mb": free_mb,
            "error": err,
        }


class SupabaseStorage:
    """Persist media files in a private Supabase Storage bucket via REST API."""

    backend_name = "supabase"

    def __init__(
        self,
        supabase_url: str,
        service_role_key: str,
        bucket: str = "snapshare-media",
        timeout: int = 45,
    ) -> None:
        self.base_url = supabase_url.rstrip("/")
        self.service_role_key = service_role_key.strip()
        self.bucket = bucket.strip() or "snapshare-media"
        self.timeout = timeout
        self._bucket_ensured = False

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.service_role_key}",
            "apikey": self.service_role_key,
        }
        if extra:
            headers.update(extra)
        return headers

    def _object_url(self, rel_path: str) -> str:
        safe_rel = validate_rel_path(rel_path)
        encoded = quote(safe_rel, safe="/")
        return f"{self.base_url}/storage/v1/object/{quote(self.bucket)}/{encoded}"

    def ensure_bucket(self) -> None:
        if self._bucket_ensured:
            return
        bucket_url = f"{self.base_url}/storage/v1/bucket/{quote(self.bucket)}"
        resp = requests.get(bucket_url, headers=self._headers(), timeout=self.timeout)
        if resp.status_code == 200:
            self._bucket_ensured = True
            return
        if resp.status_code in (400, 404):
            create_url = f"{self.base_url}/storage/v1/bucket"
            create_resp = requests.post(
                create_url,
                headers=self._headers({"Content-Type": "application/json"}),
                json={"id": self.bucket, "name": self.bucket, "public": False},
                timeout=self.timeout,
            )
            if create_resp.status_code in (200, 201, 409):
                self._bucket_ensured = True
                return
            raise RuntimeError(
                f"Could not create Supabase storage bucket '{self.bucket}': "
                f"{create_resp.status_code} {create_resp.text}"
            )
        raise RuntimeError(
            f"Supabase storage bucket check failed: {resp.status_code} {resp.text}"
        )

    def put_bytes(self, rel_path: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        self.ensure_bucket()
        resp = requests.post(
            self._object_url(rel_path),
            headers=self._headers(
                {
                    "Content-Type": content_type,
                    "x-upsert": "true",
                }
            ),
            data=data,
            timeout=self.timeout,
        )
        if resp.status_code not in (200, 201):
            raise RuntimeError(
                f"Supabase upload failed for {rel_path}: {resp.status_code} {resp.text}"
            )

    def get_bytes(self, rel_path: str) -> bytes | None:
        resp = requests.get(
            self._object_url(rel_path),
            headers=self._headers(),
            timeout=self.timeout,
        )
        if resp.status_code in (400, 404):
            return None
        if resp.status_code != 200:
            raise RuntimeError(
                f"Supabase download failed for {rel_path}: {resp.status_code} {resp.text}"
            )
        return resp.content

    def exists(self, rel_path: str) -> bool:
        resp = requests.head(
            self._object_url(rel_path),
            headers=self._headers(),
            timeout=self.timeout,
        )
        if resp.status_code == 200:
            return True
        if resp.status_code in (400, 404):
            return False
        return self.get_bytes(rel_path) is not None

    def delete(self, rel_path: str) -> None:
        try:
            safe_rel = validate_rel_path(rel_path)
            url = f"{self.base_url}/storage/v1/object/{quote(self.bucket)}"
            requests.delete(
                url,
                headers=self._headers({"Content-Type": "application/json"}),
                json={"prefixes": [safe_rel]},
                timeout=self.timeout,
            )
        except Exception:
            pass

    def send_media(
        self,
        rel_path: str,
        mimetype: str,
        *,
        download: bool = False,
        download_name: str | None = None,
        max_age: int = 3600,
    ) -> Response | None:
        data = self.get_bytes(rel_path)
        if data is None:
            return None
        return send_file(
            io.BytesIO(data),
            mimetype=mimetype,
            as_attachment=download,
            download_name=download_name or Path(rel_path).name,
            max_age=max_age,
        )

    def status(self) -> dict:
        try:
            self.ensure_bucket()
            return {
                "ok": True,
                "backend": self.backend_name,
                "bucket": self.bucket,
                "url": self.base_url,
                "error": None,
            }
        except Exception as exc:
            return {
                "ok": False,
                "backend": self.backend_name,
                "bucket": self.bucket,
                "url": self.base_url,
                "error": str(exc),
            }
