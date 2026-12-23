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
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Iterable

import qrcode
from PIL import ExifTags, Image, ImageOps, UnidentifiedImageError

from snapshare.storage import LocalStorage, StorageBackend

# Support high-resolution modern camera / 200MP phone JPEGs while capping extreme bombs
Image.MAX_IMAGE_PIXELS = 350_000_000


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
    preview_bytes: bytes = field(default=b"", repr=False)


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
    return LocalStorage(media_dir).resolve_path(rel_path)


def _as_storage(storage_or_dir: StorageBackend | Path) -> StorageBackend:
    if isinstance(storage_or_dir, Path):
        return LocalStorage(storage_or_dir)
    return storage_or_dir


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
    media_dir: StorageBackend | Path,
    preview_max_dim: int = 1800,
    thumb_max_dim: int = 520,
) -> ProcessedPhoto:
    """Validate JPEG bytes, extract dimensions/EXIF, and store original/preview/thumb."""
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
            raw_w, raw_h = img.size
            # Use libjpeg DCT downscaling on ultra-high-MP images to keep RAM low on small hosts
            if raw_w * raw_h > 40_000_000:
                img.draft("RGB", (preview_max_dim, preview_max_dim))
            oriented = ImageOps.exif_transpose(img)
            exif_orient = img.getexif().get(274)
            if raw_w * raw_h > 40_000_000:
                # Preserve true full dimensions in metadata when drafted for preview generation
                width, height = (raw_h, raw_w) if exif_orient in (5, 6, 7, 8) else (raw_w, raw_h)
            else:
                width, height = oriented.size
            preview_bytes = _resize_to_jpeg_bytes(oriented, preview_max_dim, quality=86)
            thumb_bytes = _resize_to_jpeg_bytes(oriented, thumb_max_dim, quality=80)
    except MediaValidationError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError) as exc:
        raise MediaValidationError(f"Invalid or unsupported JPEG image: {exc}") from exc

    storage = _as_storage(media_dir)
    file_hash = sha256_bytes(raw_bytes)
    safe_name = sanitize_filename(original_filename)
    safe_rel = sanitize_relative_path(relative_path, safe_name)
    stem_id = f"{file_hash[:12]}_{uuid.uuid4().hex[:8]}"

    orig_rel = f"originals/{event_id}/{stem_id}.jpg"
    prev_rel = f"previews/{event_id}/{stem_id}.jpg"
    thumb_rel = f"thumbs/{event_id}/{stem_id}.jpg"

    storage.put_bytes(orig_rel, raw_bytes, "image/jpeg")
    storage.put_bytes(prev_rel, preview_bytes, "image/jpeg")
    storage.put_bytes(thumb_rel, thumb_bytes, "image/jpeg")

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
        preview_bytes=preview_bytes,
    )


def save_branding_logo(raw_bytes: bytes, storage_or_dir: StorageBackend | Path, filename: str) -> str:
    """Validate and save studio branding logo as PNG."""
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

    storage = _as_storage(storage_or_dir)
    rel = f"branding/studio_logo_{uuid.uuid4().hex[:8]}.png"
    storage.put_bytes(rel, png_bytes, "image/png")
    return rel


def generate_qr_png(
    url: str,
    storage_or_path: StorageBackend | Path | None = None,
    rel_path: str | None = None,
) -> bytes:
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
    if isinstance(storage_or_path, Path):
        storage_or_path.parent.mkdir(parents=True, exist_ok=True)
        storage_or_path.write_bytes(data)
    elif storage_or_path is not None and rel_path:
        storage_or_path.put_bytes(rel_path, data, "image/png")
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
    storage_or_dir: StorageBackend | Path,
    dest_rel_path: str | None = None,
    manifest_payload: dict | None = None,
) -> Path:
    """Write selected or event photos to a temporary ZIP file (and optionally upload to storage).

    Returns the local temporary ZIP Path; caller is responsible for unlinking when done.
    """
    storage = _as_storage(storage_or_dir)
    fd, tmp_name = tempfile.mkstemp(prefix="snapshare_", suffix=".zip")
    os.close(fd)
    target = Path(tmp_name)

    used_names: set[str] = set()
    included_files = 0
    with zipfile.ZipFile(target, mode="w", compression=zipfile.ZIP_STORED) as zf:
        for photo in photos:
            rel_stored = photo.get("original_path") or ""
            if not rel_stored:
                continue
            try:
                data = storage.get_bytes(rel_stored)
            except PermissionError:
                continue
            if data is None:
                continue
            arc_base = photo.get("relative_path") or photo.get("original_filename") or Path(rel_stored).name
            arcname = _unique_arcname(arc_base.lstrip("/"), used_names)
            zf.writestr(arcname, data)
            included_files += 1

        if manifest_payload is not None:
            payload = dict(manifest_payload)
            payload["included_photo_files"] = included_files
            zf.writestr(
                "event-manifest.json",
                json.dumps(payload, indent=2, ensure_ascii=False),
            )

    if dest_rel_path:
        storage.put_bytes(dest_rel_path, target.read_bytes(), "application/zip")

    return target


def delete_photo_files(photo_row: dict, storage_or_dir: StorageBackend | Path) -> None:
    storage = _as_storage(storage_or_dir)
    for key in ("original_path", "preview_path", "thumb_path"):
        rel = photo_row.get(key) or ""
        if rel:
            storage.delete(rel)
