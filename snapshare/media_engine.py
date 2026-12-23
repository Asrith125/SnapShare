"""Media processing, QR code generation, and ZIP archive utilities."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import tempfile
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Iterable

import qrcode
from PIL import ExifTags, Image, ImageOps, UnidentifiedImageError


SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
EXIF_DATETIME_TAG = next(
    (tag for tag, name in ExifTags.TAGS.items() if name == "DateTimeOriginal"),
    36867,
)


class MediaValidationError(ValueError):
    """Raised when an uploaded file is not a valid supported JPEG image."""


@dataclass(frozen=True)
class ProcessedPhoto:
    file_hash: str
    file_size: int
    width: int
    height: int
    captured_at: str
    original_rel_path: str
    preview_rel_path: str
    thumb_rel_path: str
    safe_relative_path: str
    safe_filename: str


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sanitize_filename(name: str, default: str = "photo.jpg") -> str:
    base = Path(name.replace("\\", "/")).name.strip()
    if not base:
        return default
    cleaned = SAFE_FILENAME_RE.sub("_", base).strip("._")
    if not cleaned:
        return default
    lower = cleaned.lower()
    if not (lower.endswith(".jpg") or lower.endswith(".jpeg")):
        cleaned = f"{cleaned}.jpg"
    return cleaned


def sanitize_relative_path(rel_path: str, fallback_filename: str) -> str:
    normalized = (rel_path or "").replace("\\", "/").strip("/")
    if not normalized:
        return sanitize_filename(fallback_filename)
    parts: list[str] = []
    raw_parts = [p for p in PurePosixPath(normalized).parts if p not in ("", ".", "..")]
    for idx, part in enumerate(raw_parts):
        if idx == len(raw_parts) - 1:
            parts.append(sanitize_filename(part, fallback_filename))
        else:
            clean_dir = SAFE_FILENAME_RE.sub("_", part).strip("._")
            if clean_dir:
                parts.append(clean_dir)
    return "/".join(parts) if parts else sanitize_filename(fallback_filename)


def safe_media_path(media_dir: Path, rel_path: str) -> Path:
    """Resolve a stored relative media path strictly inside media_dir."""
    root = media_dir.resolve()
    target = (root / rel_path).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise PermissionError("Attempted path traversal outside media directory.") from exc
    return target


def _extract_captured_at(img: Image.Image) -> str:
    try:
        exif = img.getexif()
        if not exif:
            return ""
        raw_dt = exif.get(EXIF_DATETIME_TAG) or exif.get(306)
        if raw_dt:
            return str(raw_dt).strip()
    except Exception:
        return ""
    return ""


def _resize_to_jpeg_bytes(img: Image.Image, max_dim: int, quality: int) -> bytes:
    copy = img.copy()
    if copy.mode not in ("RGB", "L"):
        copy = copy.convert("RGB")
    elif copy.mode == "L":
        copy = copy.convert("RGB")
    copy.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    copy.save(buf, format="JPEG", quality=quality, optimize=True, progressive=True)
    return buf.getvalue()


def process_and_store_jpeg(
    raw_bytes: bytes,
    event_id: int,
    original_filename: str,
    relative_path: str,
    media_dir: Path,
    preview_max_dim: int = 1800,
    thumb_max_dim: int = 520,
) -> ProcessedPhoto:
    """Validate JPEG bytes, extract dimensions/EXIF, and write original/preview/thumb."""
    if not raw_bytes:
        raise MediaValidationError("Uploaded file is empty.")

    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            opened.verify()
        with Image.open(io.BytesIO(raw_bytes)) as img:
            fmt = (img.format or "").upper()
            if fmt not in ("JPEG", "MPO"):
                raise MediaValidationError(
                    f"Unsupported image format '{fmt or 'unknown'}'. Only JPEG photos are accepted."
                )
            captured_at = _extract_captured_at(img)
            oriented = ImageOps.exif_transpose(img)
            width, height = oriented.size
            preview_bytes = _resize_to_jpeg_bytes(oriented, preview_max_dim, quality=86)
            thumb_bytes = _resize_to_jpeg_bytes(oriented, thumb_max_dim, quality=80)
    except MediaValidationError:
        raise
    except (UnidentifiedImageError, OSError, SyntaxError) as exc:
        raise MediaValidationError(f"Invalid or corrupted JPEG image: {exc}") from exc

    file_hash = sha256_bytes(raw_bytes)
    safe_name = sanitize_filename(original_filename)
    safe_rel = sanitize_relative_path(relative_path, safe_name)
    stem_id = f"{file_hash[:12]}_{uuid.uuid4().hex[:8]}"

    orig_rel = f"originals/{event_id}/{stem_id}.jpg"
    prev_rel = f"previews/{event_id}/{stem_id}.jpg"
    thumb_rel = f"thumbs/{event_id}/{stem_id}.jpg"

    orig_abs = safe_media_path(media_dir, orig_rel)
    prev_abs = safe_media_path(media_dir, prev_rel)
    thumb_abs = safe_media_path(media_dir, thumb_rel)

    orig_abs.parent.mkdir(parents=True, exist_ok=True)
    prev_abs.parent.mkdir(parents=True, exist_ok=True)
    thumb_abs.parent.mkdir(parents=True, exist_ok=True)

    orig_abs.write_bytes(raw_bytes)
    prev_abs.write_bytes(preview_bytes)
    thumb_abs.write_bytes(thumb_bytes)

    return ProcessedPhoto(
        file_hash=file_hash,
        file_size=len(raw_bytes),
        width=width,
        height=height,
        captured_at=captured_at,
        original_rel_path=orig_rel,
        preview_rel_path=prev_rel,
        thumb_rel_path=thumb_rel,
        safe_relative_path=safe_rel,
        safe_filename=safe_name,
    )


def save_branding_logo(raw_bytes: bytes, media_dir: Path, filename: str) -> str:
    """Validate and save studio branding logo as PNG inside media_dir/branding."""
    if not raw_bytes:
        raise MediaValidationError("Uploaded logo is empty.")
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            oriented = ImageOps.exif_transpose(img).convert("RGBA")
            oriented.thumbnail((600, 300), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            oriented.save(out, format="PNG", optimize=True)
            png_bytes = out.getvalue()
    except Exception as exc:
        raise MediaValidationError(f"Invalid logo image: {exc}") from exc

    rel = f"branding/studio_logo_{uuid.uuid4().hex[:8]}.png"
    target = safe_media_path(media_dir, rel)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(png_bytes)
    return rel


def generate_qr_png(url: str, output_path: Path | None = None) -> bytes:
    """Render a high-contrast QR PNG image for an event guest URL."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=12,
        border=4,
    )
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#142C24", back_color="#FFFFFF").convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    data = buf.getvalue()
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(data)
    return data


def _unique_arcname(candidate: str, used: set[str]) -> str:
    if candidate not in used:
        used.add(candidate)
        return candidate
    p = PurePosixPath(candidate)
    stem = p.stem
    suffix = p.suffix or ".jpg"
    parent = str(p.parent)
    counter = 2
    while True:
        alt_name = f"{stem}_{counter}{suffix}"
        alt = f"{parent}/{alt_name}" if parent not in ("", ".") else alt_name
        if alt not in used:
            used.add(alt)
            return alt
        counter += 1


def write_photos_zip(
    photos: Iterable[dict],
    media_dir: Path,
    dest_path: Path | None = None,
    manifest_payload: dict | None = None,
) -> Path:
    """Write selected or event photos to a ZIP file and return its Path.

    If dest_path is None, writes a temporary file (caller should clean up or stream).
    """
    if dest_path is None:
        fd, tmp_name = tempfile.mkstemp(prefix="snapshare_", suffix=".zip")
        os.close(fd)
        target = Path(tmp_name)
    else:
        target = dest_path
        target.parent.mkdir(parents=True, exist_ok=True)

    used_names: set[str] = set()
    included_files = 0
    with zipfile.ZipFile(target, mode="w", compression=zipfile.ZIP_STORED) as zf:
        for photo in photos:
            rel_stored = photo.get("original_path") or ""
            if not rel_stored:
                continue
            try:
                abs_file = safe_media_path(media_dir, rel_stored)
            except PermissionError:
                continue
            if not abs_file.exists():
                continue
            arc_base = photo.get("relative_path") or photo.get("original_filename") or abs_file.name
            arcname = _unique_arcname(arc_base.lstrip("/"), used_names)
            zf.write(abs_file, arcname=arcname)
            included_files += 1

        if manifest_payload is not None:
            payload = dict(manifest_payload)
            payload["included_photo_files"] = included_files
            zf.writestr(
                "event-manifest.json",
                json.dumps(payload, indent=2, ensure_ascii=False),
            )

    return target


def delete_photo_files(photo_row: dict, media_dir: Path) -> None:
    for key in ("original_path", "preview_path", "thumb_path"):
        rel = photo_row.get(key) or ""
        if not rel:
            continue
        try:
            abs_path = safe_media_path(media_dir, rel)
            if abs_path.exists():
                abs_path.unlink()
        except Exception:
            pass
