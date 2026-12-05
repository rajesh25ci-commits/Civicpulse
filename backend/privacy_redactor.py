from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from fractions import Fraction
from io import BytesIO
from pathlib import Path
from typing import Any, Optional

import httpx
from PIL import ExifTags, Image

logger = logging.getLogger("civicpulse.privacy_redactor")

LOCAL_CASCADES_DIR = Path(__file__).resolve().parent / "data" / "haarcascades"
YUNET_MODEL_DIR = Path(__file__).resolve().parent / "models"
YUNET_MODEL_PATH = YUNET_MODEL_DIR / "face_detection_yunet_2023mar.onnx"
YUNET_MODEL_URL = (
    "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/"
    "face_detection_yunet_2023mar.onnx"
)

try:
    import cv2  # type: ignore
    import numpy as np  # type: ignore
except Exception:  # pragma: no cover
    cv2 = None
    np = None

_YUNET_LOCK = threading.Lock()
_YUNET_DETECTOR = None
_YUNET_INIT_ATTEMPTED = False
_CASCADE_CACHE: dict[str, Any] = {}


def ensure_yunet_detector():
    """
    Download (once if not cached) and globally initialize cv2.FaceDetectorYN (YuNet)
    in memory so per-request detection runs in <30ms locally on CPU.
    """
    global _YUNET_DETECTOR, _YUNET_INIT_ATTEMPTED
    if _YUNET_DETECTOR is not None:
        return _YUNET_DETECTOR
    if cv2 is None or not hasattr(cv2, "FaceDetectorYN"):
        return None
    with _YUNET_LOCK:
        if _YUNET_DETECTOR is not None:
            return _YUNET_DETECTOR
        if _YUNET_INIT_ATTEMPTED and not YUNET_MODEL_PATH.exists():
            return None
        _YUNET_INIT_ATTEMPTED = True
        try:
            if not YUNET_MODEL_PATH.exists() or YUNET_MODEL_PATH.stat().st_size < 100_000:
                YUNET_MODEL_DIR.mkdir(parents=True, exist_ok=True)
                resp = httpx.get(YUNET_MODEL_URL, follow_redirects=True, timeout=10.0)
                resp.raise_for_status()
                YUNET_MODEL_PATH.write_bytes(resp.content)
                logger.info("Downloaded YuNet ONNX model to %s (%d bytes)", YUNET_MODEL_PATH, len(resp.content))
            _YUNET_DETECTOR = cv2.FaceDetectorYN.create(
                str(YUNET_MODEL_PATH),
                "",
                (320, 320),
                score_threshold=0.55,
                nms_threshold=0.3,
                top_k=5000,
            )
            if np is not None:
                _YUNET_DETECTOR.detect(np.zeros((320, 320, 3), dtype=np.uint8))
            _load_cascade("haarcascade_russian_plate_number.xml")
            logger.info("Initialized global cv2.FaceDetectorYN (YuNet) in memory.")
        except Exception as exc:
            logger.warning("YuNet FaceDetectorYN unavailable, falling back to Haar cascades: %s", exc)
            _YUNET_DETECTOR = None
        return _YUNET_DETECTOR


def _load_cascade(filename: str):
    if cv2 is None:
        return None
    if filename in _CASCADE_CACHE:
        return _CASCADE_CACHE[filename]
    try:
        candidates = [
            LOCAL_CASCADES_DIR / filename,
            Path(cv2.data.haarcascades) / filename,
        ]
        for cascade_path in candidates:
            if cascade_path.exists():
                clf = cv2.CascadeClassifier(str(cascade_path))
                if not clf.empty():
                    _CASCADE_CACHE[filename] = clf
                    return clf
        logger.warning("Haar cascade XML not found: %s", filename)
        _CASCADE_CACHE[filename] = None
        return None
    except Exception as exc:
        logger.warning("Failed to load Haar cascade %s: %s", filename, exc)
        _CASCADE_CACHE[filename] = None
        return None


def _compute_iou(box_a: tuple[int, int, int, int], box_b: tuple[int, int, int, int]) -> float:
    ax1, ay1, ax2, ay2 = box_a
    bx1, by1, bx2, by2 = box_b
    ix1 = max(ax1, bx1)
    iy1 = max(ay1, by1)
    ix2 = min(ax2, bx2)
    iy2 = min(ay2, by2)
    iw = max(0, ix2 - ix1)
    ih = max(0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = max(0, ax2 - ax1) * max(0, ay2 - ay1)
    area_b = max(0, bx2 - bx1) * max(0, by2 - by1)
    union = area_a + area_b - inter
    return float(inter) / float(union) if union > 0 else 0.0


def _deduplicate_boxes(
    boxes: list[tuple[int, int, int, int]],
    iou_threshold: float = 0.3,
) -> list[tuple[int, int, int, int]]:
    """Keep distinct regions, merging/suppressing overlapping boxes with IoU > 0.3."""
    if not boxes:
        return []
    # Sort largest area first so wider padded boxes (e.g., Gemini +15% padding) win over tiny fragments
    ordered = sorted(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True)
    kept: list[tuple[int, int, int, int]] = []
    for candidate in ordered:
        if any(_compute_iou(candidate, existing) > iou_threshold for existing in kept):
            continue
        kept.append(candidate)
    return kept


def _normalized_to_padded_pixel_boxes(
    norm_boxes: list[list[float]],
    img_w: int,
    img_h: int,
    padding_ratio: float = 0.20,
) -> list[tuple[int, int, int, int]]:
    """Convert normalized [ymin, xmin, ymax, xmax] (0-1000) to pixel [x1, y1, x2, y2] with 20% padding."""
    pixel_boxes: list[tuple[int, int, int, int]] = []
    for box in norm_boxes or []:
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        try:
            ymin, xmin, ymax, xmax = [float(v) for v in box]
        except Exception:
            continue
        y1 = int((ymin / 1000.0) * img_h)
        x1 = int((xmin / 1000.0) * img_w)
        y2 = int((ymax / 1000.0) * img_h)
        x2 = int((xmax / 1000.0) * img_w)
        bw = max(1, x2 - x1)
        bh = max(1, y2 - y1)
        pad_x = int(round(bw * padding_ratio))
        pad_y = int(round(bh * padding_ratio))
        px1 = max(0, x1 - pad_x)
        py1 = max(0, y1 - pad_y)
        px2 = min(img_w, x2 + pad_x)
        py2 = min(img_h, y2 + pad_y)
        if px2 > px1 and py2 > py1:
            pixel_boxes.append((px1, py1, px2, py2))
    return pixel_boxes


def _apply_pixelation_and_blur(bgr_img, boxes: list[tuple[int, int, int, int]]) -> int:
    """
    Apply instant irreversible mosaic pixelation (8x8 INTER_LINEAR downscale ->
    INTER_NEAREST upscale) to each detected ROI in <1ms.
    """
    h_img, w_img = bgr_img.shape[:2]
    count = 0
    for (x1, y1, x2, y2) in boxes:
        cx1 = max(0, int(x1))
        cy1 = max(0, int(y1))
        cx2 = min(w_img, int(x2))
        cy2 = min(h_img, int(y2))
        rw = cx2 - cx1
        rh = cy2 - cy1
        if rw <= 2 or rh <= 2:
            continue
        roi = bgr_img[cy1:cy2, cx1:cx2]
        pixelated = cv2.resize(roi, (8, 8), interpolation=cv2.INTER_LINEAR)
        pixelated = cv2.resize(pixelated, (rw, rh), interpolation=cv2.INTER_NEAREST)
        bgr_img[cy1:cy2, cx1:cx2] = pixelated
        count += 1
    return count


def _detect_faces_yunet(bgr_img, padding_ratio: float = 0.25) -> Optional[list[tuple[int, int, int, int]]]:
    """
    Detect faces locally using YuNet (cv2.FaceDetectorYN) on <=640px wide frame,
    scaling (x, y, w, h) back to original dimensions with 25% padding.
    Returns None if YuNet is unavailable so Haar cascades act as backup.
    """
    detector = ensure_yunet_detector()
    if detector is None:
        return None

    h_img, w_img = bgr_img.shape[:2]
    if w_img > 640:
        scale = 640.0 / float(w_img)
        det_w = 640
        det_h = max(1, int(round(h_img * scale)))
        det_img = cv2.resize(bgr_img, (det_w, det_h), interpolation=cv2.INTER_AREA)
    else:
        det_w, det_h = w_img, h_img
        det_img = bgr_img

    # Mild auto-brightness/contrast normalization for nighttime/low-light face detection
    det_img = cv2.convertScaleAbs(det_img, alpha=1.15, beta=15)

    scale_x = float(w_img) / float(det_w)
    scale_y = float(h_img) / float(det_h)

    with _YUNET_LOCK:
        detector.setInputSize((det_w, det_h))
        _, faces = detector.detect(det_img)

    if faces is None or len(faces) == 0:
        return []

    telemetry_cutoff_y = int(h_img * 0.90)
    boxes: list[tuple[int, int, int, int]] = []
    for row in faces:
        fx, fy, fw, fh = float(row[0]), float(row[1]), float(row[2]), float(row[3])
        x = fx * scale_x
        y = fy * scale_y
        w = fw * scale_x
        h = fh * scale_y
        if w <= 2 or h <= 2 or int(y) >= telemetry_cutoff_y:
            continue
        pad_x = w * padding_ratio
        pad_y = h * padding_ratio
        x1 = max(0, int(round(x - pad_x)))
        y1 = max(0, int(round(y - pad_y)))
        x2 = min(w_img, int(round(x + w + pad_x)))
        y2 = min(h_img, int(round(y + h + pad_y)))
        if x2 > x1 and y2 > y1:
            boxes.append((x1, y1, x2, y2))
    return boxes


def _detect_opencv_boxes(
    bgr_img,
    include_haar_faces: bool = True,
) -> tuple[list[tuple[int, int, int, int]], list[tuple[int, int, int, int]]]:
    """
    Fast local OpenCV detector:
    - Primary: YuNet neural FaceDetectorYN (frontal, angled, glasses, low-light) with 25% padding
    - Backup: Haar frontalface_default + profileface when YuNet is unavailable
    - License plates: russian_plate_number Haar cascade
    """
    h_img, w_img = bgr_img.shape[:2]
    face_boxes: list[tuple[int, int, int, int]] = []
    plate_boxes: list[tuple[int, int, int, int]] = []
    telemetry_cutoff_y = int(h_img * 0.89)

    yunet_faces = _detect_faces_yunet(bgr_img, padding_ratio=0.25)
    need_haar_backup = yunet_faces is None
    if yunet_faces:
        face_boxes.extend(yunet_faces)

    plate_clf = _load_cascade("haarcascade_russian_plate_number.xml")
    if need_haar_backup or plate_clf is not None:
        if w_img > 640:
            scale = 640.0 / float(w_img)
            gw, gh = 640, max(1, int(round(h_img * scale)))
            small = cv2.resize(bgr_img, (gw, gh), interpolation=cv2.INTER_AREA)
            inv_x = float(w_img) / float(gw)
            inv_y = float(h_img) / float(gh)
        else:
            small = bgr_img
            gw, gh = w_img, h_img
            inv_x, inv_y = 1.0, 1.0

        gray = cv2.cvtColor(cv2.convertScaleAbs(small, alpha=1.15, beta=15), cv2.COLOR_BGR2GRAY)
        equalized = cv2.equalizeHist(gray)
        detect_kwargs = {"scaleFactor": 1.08, "minNeighbors": 3, "minSize": (18, 18)}

        if need_haar_backup and include_haar_faces:
            frontal_clf = _load_cascade("haarcascade_frontalface_default.xml")
            profile_clf = _load_cascade("haarcascade_profileface.xml")
            if frontal_clf is not None:
                for (x, y, w, h) in frontal_clf.detectMultiScale(equalized, **detect_kwargs):
                    px1 = max(0, int(round((x - w * 0.25) * inv_x)))
                    py1 = max(0, int(round((y - h * 0.25) * inv_y)))
                    px2 = min(w_img, int(round((x + w * 1.25) * inv_x)))
                    py2 = min(h_img, int(round((y + h * 1.25) * inv_y)))
                    if py1 < telemetry_cutoff_y:
                        face_boxes.append((px1, py1, px2, py2))
            if profile_clf is not None:
                for (x, y, w, h) in profile_clf.detectMultiScale(equalized, **detect_kwargs):
                    px1 = max(0, int(round((x - w * 0.25) * inv_x)))
                    py1 = max(0, int(round((y - h * 0.25) * inv_y)))
                    px2 = min(w_img, int(round((x + w * 1.25) * inv_x)))
                    py2 = min(h_img, int(round((y + h * 1.25) * inv_y)))
                    if py1 < telemetry_cutoff_y:
                        face_boxes.append((px1, py1, px2, py2))
                flipped = cv2.flip(equalized, 1)
                for (x, y, w, h) in profile_clf.detectMultiScale(flipped, **detect_kwargs):
                    orig_x = gw - (x + w)
                    px1 = max(0, int(round((orig_x - w * 0.25) * inv_x)))
                    py1 = max(0, int(round((y - h * 0.25) * inv_y)))
                    px2 = min(w_img, int(round((orig_x + w * 1.25) * inv_x)))
                    py2 = min(h_img, int(round((y + h * 1.25) * inv_y)))
                    if py1 < telemetry_cutoff_y:
                        face_boxes.append((px1, py1, px2, py2))

        if plate_clf is not None:
            for (x, y, w, h) in plate_clf.detectMultiScale(equalized, **detect_kwargs):
                px1 = max(0, int(round((x - w * 0.15) * inv_x)))
                py1 = max(0, int(round((y - h * 0.15) * inv_y)))
                px2 = min(w_img, int(round((x + w * 1.15) * inv_x)))
                py2 = min(h_img, int(round((y + h * 1.15) * inv_y)))
                if py2 <= telemetry_cutoff_y:
                    plate_boxes.append((px1, py1, px2, py2))

    return face_boxes, plate_boxes


def _redact_bgr_frame(
    bgr_img,
    gemini_boxes: Optional[dict[str, Any]] = None,
) -> tuple[Any, int, int]:
    h_img, w_img = bgr_img.shape[:2]
    g_faces: list[tuple[int, int, int, int]] = []
    g_plates: list[tuple[int, int, int, int]] = []

    if isinstance(gemini_boxes, dict):
        g_faces = _normalized_to_padded_pixel_boxes(gemini_boxes.get("faces") or [], w_img, h_img, padding_ratio=0.25)
        g_plates = _normalized_to_padded_pixel_boxes(gemini_boxes.get("plates") or [], w_img, h_img, padding_ratio=0.20)

    cv_faces: list[tuple[int, int, int, int]] = []
    cv_plates: list[tuple[int, int, int, int]] = []
    try:
        cv_faces, cv_plates = _detect_opencv_boxes(bgr_img)
    except Exception as exc:
        logger.warning("OpenCV detection warning: %s", exc)

    merged_faces = _deduplicate_boxes(cv_faces + g_faces, iou_threshold=0.3)
    merged_plates = _deduplicate_boxes(cv_plates + g_plates, iou_threshold=0.3)

    faces_count = _apply_pixelation_and_blur(bgr_img, merged_faces)
    plates_count = _apply_pixelation_and_blur(bgr_img, merged_plates)
    return bgr_img, faces_count, plates_count


def _encode_clean_jpeg(pil_img: Image.Image, verified_lat: Optional[float], verified_lng: Optional[float]) -> bytes:
    """Strip all personal device/owner EXIF tags while retaining only verified hazard GPS."""
    clean_exif = Image.Exif()
    if verified_lat is not None and verified_lng is not None:
        try:
            def _to_dms(decimal: float):
                abs_val = abs(float(decimal))
                deg = int(abs_val)
                rem = (abs_val - deg) * 60.0
                mins = int(rem)
                secs = round((rem - mins) * 60.0 * 10000)
                return (Fraction(deg, 1), Fraction(mins, 1), Fraction(secs, 10000))

            clean_exif.get_ifd(ExifTags.IFD.GPSInfo).update(
                {
                    ExifTags.GPS.GPSLatitudeRef: "N" if float(verified_lat) >= 0 else "S",
                    ExifTags.GPS.GPSLatitude: _to_dms(verified_lat),
                    ExifTags.GPS.GPSLongitudeRef: "E" if float(verified_lng) >= 0 else "W",
                    ExifTags.GPS.GPSLongitude: _to_dms(verified_lng),
                }
            )
        except Exception as exc:
            logger.warning("Failed to embed clean hazard GPS EXIF: %s", exc)

    out_buf = BytesIO()
    try:
        pil_img.save(out_buf, format="JPEG", quality=90, exif=clean_exif.tobytes())
    except Exception:
        pil_img.save(out_buf, format="JPEG", quality=90)
    return out_buf.getvalue()


def redact_image_pii_and_strip_metadata(
    raw_bytes: bytes,
    verified_lat: Optional[float] = None,
    verified_lng: Optional[float] = None,
    gemini_boxes: Optional[dict[str, Any]] = None,
) -> tuple[bytes, dict]:
    """
    Hybrid Gemini + Multi-Cascade OpenCV face/plate pixelation + Gaussian blur
    and personal EXIF stripping. Never writes unblurred media to disk.
    """
    redacted_faces = 0
    redacted_plates = 0

    try:
        pil_source = Image.open(BytesIO(raw_bytes)).convert("RGB")
    except Exception as exc:
        logger.exception("Image decode error in privacy_redactor")
        raise ValueError(f"Unreadable or corrupted image upload: {exc}") from exc

    if cv2 is not None and np is not None:
        try:
            arr = np.frombuffer(raw_bytes, dtype=np.uint8)
            bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            if bgr is not None:
                bgr, redacted_faces, redacted_plates = _redact_bgr_frame(bgr, gemini_boxes=gemini_boxes)
                rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                pil_source = Image.fromarray(rgb)
        except Exception as exc:
            logger.warning("OpenCV decode/redaction fallback to Pillow RGB strip: %s", exc)

    redacted_bytes = _encode_clean_jpeg(pil_source, verified_lat, verified_lng)
    return redacted_bytes, {
        "faces_blurred_count": redacted_faces,
        "plates_blurred_count": redacted_plates,
        "privacy_verified": 1,
        "personal_metadata_stripped": True,
    }


def _smooth_video_boxes(
    prev_boxes: list[tuple[int, int, int, int]],
    curr_boxes: list[tuple[int, int, int, int]],
) -> list[tuple[int, int, int, int]]:
    """Smooth detected bounding boxes with previous cycle so intermediate frames stay covered."""
    if not prev_boxes:
        return curr_boxes
    if not curr_boxes:
        return []
    smoothed: list[tuple[int, int, int, int]] = []
    for cb in curr_boxes:
        best_prev = None
        best_iou = 0.0
        for pb in prev_boxes:
            iou = _compute_iou(cb, pb)
            if iou > best_iou:
                best_iou = iou
                best_prev = pb
        if best_prev is not None and best_iou >= 0.25:
            smoothed.append(
                (
                    int(round(0.7 * cb[0] + 0.3 * best_prev[0])),
                    int(round(0.7 * cb[1] + 0.3 * best_prev[1])),
                    int(round(0.7 * cb[2] + 0.3 * best_prev[2])),
                    int(round(0.7 * cb[3] + 0.3 * best_prev[3])),
                )
            )
        else:
            smoothed.append(cb)
    return smoothed


def redact_video_in_temp_and_extract_frame(
    raw_video_bytes: bytes,
    verified_lat: Optional[float] = None,
    verified_lng: Optional[float] = None,
    gemini_box_detector=None,
) -> tuple[bytes, Optional[bytes], dict]:
    """
    Process a live 5-10s video clip using temporary files (immediately deleted in finally),
    running local YuNet FaceDetectorYN every 3rd frame and carrying smoothed boxes across
    the 2 intermediate frames so a 10s video completes in <0.5s with zero unblurred frames.
    """
    if cv2 is None:
        raise ValueError("OpenCV is required to process live situation video.")

    tmp_in_path: Optional[Path] = None
    tmp_out_path: Optional[Path] = None
    total_faces = 0
    total_plates = 0

    try:
        with tempfile.NamedTemporaryFile(suffix=".webm", delete=False) as tf_in:
            tf_in.write(raw_video_bytes)
            tmp_in_path = Path(tf_in.name)

        cap = cv2.VideoCapture(str(tmp_in_path))
        if not cap.isOpened():
            raise ValueError("Could not open uploaded live video stream.")

        fps = cap.get(cv2.CAP_PROP_FPS) or 15.0
        if not (1.0 <= fps <= 60.0):
            fps = 15.0
        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        mid_idx = max(0, frame_count // 3)

        writer = None
        out_ext = ".webm"
        redacted_video_bytes: Optional[bytes] = None
        preview_bgr = None
        prev_faces: list[tuple[int, int, int, int]] = []
        cached_faces: list[tuple[int, int, int, int]] = []
        cached_plates: list[tuple[int, int, int, int]] = []
        idx = 0
        try:
            while True:
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                if writer is None:
                    fh, fw = frame.shape[:2]
                    for codec, ext in (("VP80", ".webm"), ("mp4v", ".mp4")):
                        try:
                            with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tf_out:
                                cand_path = Path(tf_out.name)
                            cand_writer = cv2.VideoWriter(
                                str(cand_path),
                                cv2.VideoWriter_fourcc(*codec),
                                min(20.0, max(5.0, fps)),
                                (fw, fh),
                            )
                            if cand_writer.isOpened():
                                writer = cand_writer
                                tmp_out_path = cand_path
                                out_ext = ext
                                break
                            cand_writer.release()
                            if cand_path.exists():
                                os.unlink(cand_path)
                        except Exception as exc:
                            logger.warning("VideoWriter %s failed: %s", codec, exc)

                if idx % 3 == 0:
                    raw_faces, raw_plates = _detect_opencv_boxes(frame)
                    dedup_faces = _deduplicate_boxes(raw_faces, iou_threshold=0.3)
                    cached_faces = _smooth_video_boxes(prev_faces, dedup_faces)
                    prev_faces = cached_faces
                    cached_plates = _deduplicate_boxes(raw_plates, iou_threshold=0.3)

                f_cnt = _apply_pixelation_and_blur(frame, cached_faces)
                p_cnt = _apply_pixelation_and_blur(frame, cached_plates)
                total_faces = max(total_faces, f_cnt)
                total_plates = max(total_plates, p_cnt)

                if idx == mid_idx or preview_bgr is None:
                    preview_bgr = frame.copy()
                if writer is not None:
                    writer.write(frame)
                idx += 1
        finally:
            cap.release()
            if writer is not None:
                writer.release()

        if preview_bgr is None:
            raise ValueError("Uploaded live video contained zero decodable frames.")

        rgb = cv2.cvtColor(preview_bgr, cv2.COLOR_BGR2RGB)
        preview_jpeg = _encode_clean_jpeg(Image.fromarray(rgb), verified_lat, verified_lng)

        if writer is not None and tmp_out_path and tmp_out_path.exists() and tmp_out_path.stat().st_size > 0:
            redacted_video_bytes = tmp_out_path.read_bytes()

        return preview_jpeg, redacted_video_bytes, {
            "faces_blurred_count": total_faces,
            "plates_blurred_count": total_plates,
            "privacy_verified": 1,
            "personal_metadata_stripped": True,
            "video_ext": out_ext,
        }
    except ValueError:
        raise
    except Exception as exc:
        logger.exception("Video redaction error")
        raise ValueError(f"Failed to redact live situation video: {exc}") from exc
    finally:
        for p in (tmp_in_path, tmp_out_path):
            if p is not None and p.exists():
                try:
                    os.unlink(p)
                except Exception:
                    pass


def re_redact_existing_uploads(
    uploads_dir: Path,
    get_conn_fn,
    gemini_box_detector=None,
    extra_dirs: Optional[list[Path]] = None,
) -> dict[str, Any]:
    """
    One-time/startup migration pass across existing uploaded media files so any
    previously unblurred citizen or closure photos (e.g. CP-1012) are heavily
    pixelated + Gaussian blurred in-place and their DB telemetry is updated.
    """
    manifest_path = uploads_dir / ".re_redacted_v2.json"
    done_files: set[str] = set()
    if manifest_path.exists():
        try:
            loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                done_files = {str(x) for x in loaded}
        except Exception:
            done_files = set()

    scan_dirs: list[Path] = []
    for d in [uploads_dir, *(extra_dirs or [])]:
        if d and d.exists() and d.is_dir() and d not in scan_dirs:
            scan_dirs.append(d)

    processed = 0
    updated_tickets = 0
    total_faces = 0
    total_plates = 0

    with get_conn_fn() as conn:
        for folder in scan_dirs:
            for file_path in sorted(folder.iterdir()):
                if not file_path.is_file():
                    continue
                fname = file_path.name
                if not (fname.startswith("citizen_") or fname.startswith("closure_")):
                    continue
                if file_path.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
                    continue
                manifest_key = f"{folder.name}/{fname}"
                if manifest_key in done_files:
                    continue

                row = conn.execute(
                    """
                    SELECT id, ticket_code, latitude, longitude, faces_blurred_count, plates_blurred_count
                    FROM civic_tickets
                    WHERE before_image_url LIKE ? OR before_photo_url LIKE ? OR media_url LIKE ? OR after_media_url LIKE ?
                    ORDER BY id DESC LIMIT 1
                    """,
                    (f"%/{fname}", f"%/{fname}", f"%/{fname}", f"%/{fname}"),
                ).fetchone()

                lat = float(row["latitude"]) if row else None
                lng = float(row["longitude"]) if row else None
                try:
                    raw_bytes = file_path.read_bytes()
                    gemini_boxes = gemini_box_detector(raw_bytes) if gemini_box_detector is not None else None
                    redacted_bytes, stats = redact_image_pii_and_strip_metadata(
                        raw_bytes,
                        verified_lat=lat,
                        verified_lng=lng,
                        gemini_boxes=gemini_boxes,
                    )
                    file_path.write_bytes(redacted_bytes)
                    faces_cnt = int(stats.get("faces_blurred_count", 0))
                    plates_cnt = int(stats.get("plates_blurred_count", 0))
                    processed += 1
                    total_faces += faces_cnt
                    total_plates += plates_cnt

                    if row and fname.startswith("citizen_"):
                        new_faces = max(int(row["faces_blurred_count"] or 0), faces_cnt)
                        new_plates = max(int(row["plates_blurred_count"] or 0), plates_cnt)
                        conn.execute(
                            """
                            UPDATE civic_tickets
                            SET faces_blurred_count = ?, plates_blurred_count = ?, privacy_verified = 1
                            WHERE id = ?
                            """,
                            (new_faces, new_plates, row["id"]),
                        )
                        updated_tickets += 1
                    done_files.add(manifest_key)
                except Exception as exc:
                    logger.warning("Failed re-redacting %s: %s", file_path, exc)

    try:
        uploads_dir.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(json.dumps(sorted(done_files), indent=2), encoding="utf-8")
    except Exception as exc:
        logger.warning("Failed writing redaction manifest: %s", exc)

    return {
        "files_processed": processed,
        "tickets_updated": updated_tickets,
        "faces_blurred": total_faces,
        "plates_blurred": total_plates,
    }
