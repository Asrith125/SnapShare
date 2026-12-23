"""Download OpenCV YuNet and SFace ONNX face models for SnapShare AI."""

from __future__ import annotations

import os
import sys
import urllib.request
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent
MODELS_DIR = Path(os.environ.get("FACE_MODELS_DIR", BASE_DIR / "models")).resolve()

MODELS = {
    "face_detection_yunet_2023mar.onnx": (
        "https://github.com/opencv/opencv_zoo/raw/main/models/"
        "face_detection_yunet/face_detection_yunet_2023mar.onnx"
    ),
    "face_recognition_sface_2021dec.onnx": (
        "https://github.com/opencv/opencv_zoo/raw/main/models/"
        "face_recognition_sface/face_recognition_sface_2021dec.onnx"
    ),
}


def download_models(target_dir: Path = MODELS_DIR) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    for filename, url in MODELS.items():
        dest = target_dir / filename
        if dest.exists() and dest.stat().st_size > 10_000:
            print(f"[ok] {filename} already present ({dest.stat().st_size} bytes)")
            continue
        tmp = dest.with_suffix(".onnx.part")
        print(f"[downloading] {filename} -> {dest}")
        req = urllib.request.Request(url, headers={"User-Agent": "SnapShare-AI/1.0"})
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = resp.read()
        if len(data) < 10_000:
            raise RuntimeError(f"Downloaded model {filename} looks unexpectedly small ({len(data)} bytes).")
        tmp.write_bytes(data)
        tmp.replace(dest)
        print(f"[done] {filename} ({len(data)} bytes)")


if __name__ == "__main__":
    try:
        download_models()
    except Exception as exc:
        print(f"[error] Failed to download face models: {exc}", file=sys.stderr)
        sys.exit(1)
