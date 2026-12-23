"""Pluggable media storage backends (Local filesystem and Supabase Storage)."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import io
import os
import shutil
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote, urlparse

import requests
from flask import Response, redirect, send_file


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


def _sigv4_sign_key(secret_key: str, date_stamp: str, region: str, service: str) -> bytes:
    def _hmac(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    k_date = _hmac(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _hmac(k_date, region)
    k_service = _hmac(k_region, service)
    return _hmac(k_service, "aws4_request")


class S3Storage:
    """Persist media files in an S3-compatible bucket via AWS SigV4 REST (no heavy SDK needed)."""

    backend_name = "s3"

    def __init__(
        self,
        endpoint_url: str,
        bucket: str,
        access_key_id: str,
        secret_access_key: str,
        *,
        region: str = "auto",
        key_prefix: str = "",
        presigned_redirects: bool = True,
        fallback_local: LocalStorage | None = None,
        http_session: Any = None,
        timeout: int = 45,
    ) -> None:
        self.endpoint_url = endpoint_url.strip().rstrip("/")
        self.bucket = bucket.strip()
        self.access_key_id = access_key_id.strip()
        self.secret_access_key = secret_access_key.strip()
        self.region = (region or "auto").strip()
        self.key_prefix = key_prefix.strip().strip("/")
        self.presigned_redirects = bool(presigned_redirects)
        self.fallback_local = fallback_local
        self._http = http_session or requests.Session()
        self.timeout = int(timeout)

        parsed = urlparse(self.endpoint_url)
        self._scheme = parsed.scheme or "https"
        self._host = f"{self.bucket}.{parsed.netloc}" if parsed.netloc else self.bucket
        self._base_url = f"{self._scheme}://{self._host}"

    def _object_key(self, rel_path: str) -> str:
        safe_rel = validate_rel_path(rel_path)
        return f"{self.key_prefix}/{safe_rel}" if self.key_prefix else safe_rel

    def _signed_headers(self, method: str, uri_path: str, query_params: dict[str, str] | None = None, body: bytes = b"") -> dict[str, str]:
        now = datetime.now(timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")
        payload_hash = hashlib.sha256(body).hexdigest()

        canonical_query = "&".join(
            f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}"
            for k, v in sorted((query_params or {}).items())
        )
        canonical_headers = (
            f"host:{self._host}\n"
            f"x-amz-content-sha256:{payload_hash}\n"
            f"x-amz-date:{amz_date}\n"
        )
        signed_headers = "host;x-amz-content-sha256;x-amz-date"
        canonical_request = (
            f"{method.upper()}\n{uri_path}\n{canonical_query}\n"
            f"{canonical_headers}\n{signed_headers}\n{payload_hash}"
        )
        scope = f"{date_stamp}/{self.region}/s3/aws4_request"
        string_to_sign = (
            f"AWS4-HMAC-SHA256\n{amz_date}\n{scope}\n"
            f"{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}"
        )
        signing_key = _sigv4_sign_key(self.secret_access_key, date_stamp, self.region, "s3")
        signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

        return {
            "Host": self._host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
            "Authorization": (
                f"AWS4-HMAC-SHA256 Credential={self.access_key_id}/{scope}, "
                f"SignedHeaders={signed_headers}, Signature={signature}"
            ),
        }

    def generate_presigned_get_url(
        self,
        rel_path: str,
        *,
        expires: int = 3600,
        content_type: str | None = None,
        download_name: str | None = None,
    ) -> str:
        key = self._object_key(rel_path)
        uri_path = "/" + quote(key, safe="/-_.~")
        now = datetime.now(timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date_stamp = now.strftime("%Y%m%d")
        scope = f"{date_stamp}/{self.region}/s3/aws4_request"

        params: dict[str, str] = {
            "X-Amz-Algorithm": "AWS4-HMAC-SHA256",
            "X-Amz-Credential": f"{self.access_key_id}/{scope}",
            "X-Amz-Date": amz_date,
            "X-Amz-Expires": str(max(60, int(expires))),
            "X-Amz-SignedHeaders": "host",
        }
        if content_type:
            params["response-content-type"] = content_type
        if download_name:
            params["response-content-disposition"] = f'attachment; filename="{download_name}"'

        canonical_query = "&".join(
            f"{quote(k, safe='-_.~')}={quote(v, safe='-_.~')}"
            for k, v in sorted(params.items())
        )
        canonical_request = (
            f"GET\n{uri_path}\n{canonical_query}\n"
            f"host:{self._host}\n\nhost\nUNSIGNED-PAYLOAD"
        )
        string_to_sign = (
            f"AWS4-HMAC-SHA256\n{amz_date}\n{scope}\n"
            f"{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}"
        )
        signing_key = _sigv4_sign_key(self.secret_access_key, date_stamp, self.region, "s3")
        signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{self._base_url}{uri_path}?{canonical_query}&X-Amz-Signature={signature}"

    def _request(
        self,
        method: str,
        rel_path: str | None,
        *,
        body: bytes = b"",
        extra_headers: dict[str, str] | None = None,
    ) -> Any:
        uri_path = "/" if rel_path is None else "/" + quote(self._object_key(rel_path), safe="/-_.~")
        headers = self._signed_headers(method, uri_path, body=body)
        if extra_headers:
            headers.update(extra_headers)
        url = f"{self._base_url}{uri_path}"
        return self._http.request(
            method,
            url,
            headers=headers,
            data=body if method in ("PUT", "POST") else None,
            timeout=self.timeout,
        )

    def put_bytes(self, rel_path: str, data: bytes, content_type: str = "application/octet-stream") -> None:
        resp = self._request(
            "PUT",
            rel_path,
            body=data,
            extra_headers={"Content-Type": content_type},
        )
        if resp.status_code not in (200, 201, 204):
            raise RuntimeError(f"S3 upload failed for {rel_path}: {resp.status_code} {resp.text}")

    def get_bytes(self, rel_path: str) -> bytes | None:
        resp = self._request("GET", rel_path)
        if resp.status_code in (400, 404):
            if self.fallback_local is not None:
                return self.fallback_local.get_bytes(rel_path)
            return None
        if resp.status_code != 200:
            raise RuntimeError(f"S3 download failed for {rel_path}: {resp.status_code} {resp.text}")
        return resp.content

    def exists(self, rel_path: str) -> bool:
        resp = self._request("HEAD", rel_path)
        if resp.status_code == 200:
            return True
        if resp.status_code in (400, 404):
            if self.fallback_local is not None:
                return self.fallback_local.exists(rel_path)
            return False
        raise RuntimeError(f"S3 head check failed for {rel_path}: {resp.status_code} {resp.text}")

    def delete(self, rel_path: str) -> None:
        try:
            self._request("DELETE", rel_path)
        except Exception:
            pass
        if self.fallback_local is not None:
            self.fallback_local.delete(rel_path)

    def send_media(
        self,
        rel_path: str,
        mimetype: str,
        *,
        download: bool = False,
        download_name: str | None = None,
        max_age: int = 3600,
    ) -> Response | None:
        head = self._request("HEAD", rel_path)
        if head.status_code in (400, 404):
            if self.fallback_local is not None:
                return self.fallback_local.send_media(
                    rel_path,
                    mimetype,
                    download=download,
                    download_name=download_name,
                    max_age=max_age,
                )
            return None
        if head.status_code != 200:
            raise RuntimeError(f"S3 media lookup failed for {rel_path}: {head.status_code}")

        if self.presigned_redirects:
            fname = download_name or Path(rel_path).name
            url = self.generate_presigned_get_url(
                rel_path,
                expires=max(300, int(max_age or 3600)),
                content_type=mimetype,
                download_name=fname if download else None,
            )
            resp = redirect(url, code=302)
            resp.headers["Cache-Control"] = "private, max-age=300"
            return resp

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
            resp = self._request("HEAD", None)
            if resp.status_code not in (200, 204):
                return {
                    "ok": False,
                    "backend": self.backend_name,
                    "bucket": self.bucket,
                    "endpoint": self.endpoint_url,
                    "region": self.region,
                    "error": f"Bucket HEAD returned HTTP {resp.status_code}",
                }
            return {
                "ok": True,
                "backend": self.backend_name,
                "bucket": self.bucket,
                "endpoint": self.endpoint_url,
                "region": self.region,
                "error": None,
            }
        except Exception as exc:
            return {
                "ok": False,
                "backend": self.backend_name,
                "bucket": self.bucket,
                "endpoint": self.endpoint_url,
                "region": self.region,
                "error": str(exc),
            }
