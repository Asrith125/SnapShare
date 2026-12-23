"""OpenCV YuNet + SFace face detection and selfie matching engine."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import cv2
import numpy as np


@dataclass(frozen=True)
class DetectedFace:
    bbox: list[int]
    confidence: float
    embedding: bytes


@dataclass(frozen=True)
class FaceMatch:
    photo_id: int
    score: float
    confidence_label: str


def _confidence_label(score: float) -> str:
    if score >= 0.50:
        return "Strong match"
    if score >= 0.40:
        return "Good match"
    return "Possible match"


class FaceEngine:
    """Thread-safe wrapper around OpenCV YuNet detector and SFace recognizer."""

    def __init__(
        self,
        models_dir: Path,
        yunet_filename: str = "face_detection_yunet_2023mar.onnx",
        sface_filename: str = "face_recognition_sface_2021dec.onnx",
        match_threshold: float = 0.363,
        max_detect_dim: int = 1600,
    ) -> None:
        self.models_dir = Path(models_dir)
        self.yunet_path = self.models_dir / yunet_filename
        self.sface_path = self.models_dir / sface_filename
        self.match_threshold = float(match_threshold)
        self.max_detect_dim = int(max_detect_dim)
        self._lock = threading.Lock()
        self._detector = None
        self._recognizer = None
        self._load_error: str | None = None
        self._models_checked = False

    def _ensure_loaded(self) -> bool:
        if self._detector is not None and self._recognizer is not None:
            return True
        if self._models_checked and self._load_error is not None:
            # Re-check files in case models were added after startup.
            if not (self.yunet_path.exists() and self.sface_path.exists()):
                return False

        with self._lock:
            self._models_checked = True
            if self._detector is not None and self._recognizer is not None:
                return True
            if not self.yunet_path.exists() or not self.sface_path.exists():
                self._load_error = (
                    "Face ONNX models missing. Run scripts/download_face_models.py to enable AI selfie search."
                )
                return False
            try:
                self._detector = cv2.FaceDetectorYN_create(
                    str(self.yunet_path),
                    "",
                    (320, 320),
                    score_threshold=0.72,
                    nms_threshold=0.3,
                    top_k=5000,
                    backend_id=cv2.dnn.DNN_BACKEND_OPENCV,
                    target_id=cv2.dnn.DNN_TARGET_CPU,
                )
                self._recognizer = cv2.FaceRecognizerSF_create(
                    str(self.sface_path),
                    "",
                    backend_id=cv2.dnn.DNN_BACKEND_OPENCV,
                    target_id=cv2.dnn.DNN_TARGET_CPU,
                )
                self._load_error = None
                return True
            except Exception as exc:
                self._detector = None
                self._recognizer = None
                self._load_error = f"Failed to load OpenCV face models: {exc}"
                return False

    def status(self) -> dict:
        yunet_exists = self.yunet_path.exists()
        sface_exists = self.sface_path.exists()
        available = self._ensure_loaded()
        return {
            "available": available,
            "engine": "opencv-yunet-sface" if available else "unavailable",
            "yunet_present": yunet_exists,
            "sface_present": sface_exists,
            "yunet_path": str(self.yunet_path),
            "sface_path": str(self.sface_path),
            "threshold": self.match_threshold,
            "error": self._load_error,
        }

    def _decode_and_resize(self, image_bytes: bytes) -> tuple[np.ndarray, float] | None:
        arr = np.frombuffer(image_bytes, dtype=np.uint8)
        bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if bgr is None or bgr.size == 0:
            return None
        h, w = bgr.shape[:2]
        longest = max(w, h)
        scale = 1.0
        if longest > self.max_detect_dim:
            scale = self.max_detect_dim / float(longest)
            new_w = max(1, int(round(w * scale)))
            new_h = max(1, int(round(h * scale)))
            bgr = cv2.resize(bgr, (new_w, new_h), interpolation=cv2.INTER_AREA)
        return bgr, scale

    def extract_faces(self, image_bytes: bytes, max_faces: int = 30) -> list[DetectedFace]:
        """Detect faces and compute 128-D SFace embeddings for an image."""
        if not self._ensure_loaded():
            return []
        decoded = self._decode_and_resize(image_bytes)
        if decoded is None:
            return []
        bgr, scale = decoded
        h, w = bgr.shape[:2]

        with self._lock:
            assert self._detector is not None and self._recognizer is not None
            self._detector.setInputSize((w, h))
            _, faces = self._detector.detect(bgr)
            if faces is None or len(faces) == 0:
                return []

            results: list[DetectedFace] = []
            inv_scale = 1.0 / scale if scale > 0 else 1.0
            for face_row in faces[:max_faces]:
                aligned = self._recognizer.alignCrop(bgr, face_row)
                feature = self._recognizer.feature(aligned)
                vec = np.asarray(feature, dtype=np.float32).reshape(-1)
                norm = float(np.linalg.norm(vec))
                if norm > 0:
                    vec = vec / norm
                bx, by, bw, bh = face_row[:4]
                orig_bbox = [
                    max(0, int(round(bx * inv_scale))),
                    max(0, int(round(by * inv_scale))),
                    max(1, int(round(bw * inv_scale))),
                    max(1, int(round(bh * inv_scale))),
                ]
                conf = float(face_row[-1])
                results.append(
                    DetectedFace(
                        bbox=orig_bbox,
                        confidence=conf,
                        embedding=vec.tobytes(),
                    )
                )
            return results

    def extract_primary_selfie_embedding(self, selfie_bytes: bytes) -> np.ndarray | None:
        """Detect faces in a selfie and return the largest/highest-confidence embedding."""
        faces = self.extract_faces(selfie_bytes, max_faces=10)
        if not faces:
            return None
        best = max(
            faces,
            key=lambda f: (f.bbox[2] * f.bbox[3]) * max(0.1, f.confidence),
        )
        return np.frombuffer(best.embedding, dtype=np.float32).copy()

    def match_selfie(
        self,
        query_embedding: np.ndarray,
        stored_faces: Iterable[dict],
        threshold: float | None = None,
    ) -> list[FaceMatch]:
        """Compare a selfie embedding against indexed event photo_faces rows."""
        if query_embedding is None or query_embedding.size == 0:
            return []
        cutoff = self.match_threshold if threshold is None else float(threshold)
        q = np.asarray(query_embedding, dtype=np.float32).reshape(-1)
        q_norm = float(np.linalg.norm(q))
        if q_norm <= 0:
            return []
        q = q / q_norm

        best_per_photo: dict[int, float] = {}
        for row in stored_faces:
            blob = row.get("embedding_blob")
            if not blob:
                continue
            cand = np.frombuffer(bytes(blob), dtype=np.float32).reshape(-1)
            if cand.size != q.size:
                continue
            c_norm = float(np.linalg.norm(cand))
            if c_norm <= 0:
                continue
            score = float(np.dot(q, cand / c_norm))
            photo_id = int(row["photo_id"])
            if photo_id not in best_per_photo or score > best_per_photo[photo_id]:
                best_per_photo[photo_id] = score

        matches = [
            FaceMatch(
                photo_id=pid,
                score=round(score, 4),
                confidence_label=_confidence_label(score),
            )
            for pid, score in best_per_photo.items()
            if score >= cutoff
        ]
        matches.sort(key=lambda m: m.score, reverse=True)
        return matches
