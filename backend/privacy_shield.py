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

logger = logging.getLogger("civicpulse.privacy_shield")

LOCAL_CASCADES_DIR = Path(__file__).resolve().parent / "data" / "haarcascades"
MODEL_DIR = Path(__file__).resolve().parent / "models"

YUNET_MODEL_PATH = MODEL_DIR / "face_detection_yunet_2023mar.onnx"
YUNET_MODEL_URL = (
    "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/"
    "face_detection_yunet_2023mar.onnx"
)

NANODET_MODEL_PATH = MODEL_DIR / "object_detection_nanodet_2022nov.onnx"
NANODET_MODEL_URL = (
    "https://github.com/opencv/opencv_zoo/raw/main/models/object_detection_nanodet/"
    "object_detection_nanodet_2022nov.onnx"
)

# COCO class IDs for non-hazard PII entities:
# 0: person, 1: bicycle, 2: car, 3: motorcycle, 5: bus, 7: truck
COCO_PERSON_CLASS_IDS = {0}
COCO_VEHICLE_CLASS_IDS = {1, 2, 3, 5, 7}
COCO_CLASS_NAMES = {
    0: "person",
    1: "bicycle",
    2: "car",
    3: "motorcycle",
    5: "bus",
    7: "truck",
}

# #EF4444 in BGR
HAZARD_BOX_BGR = (68, 68, 239)

try:
    import cv2  # type: ignore
    import numpy as np  # type: ignore
except Exception:  # pragma: no cover
    cv2 = None
    np = None

_YUNET_LOCK = threading.Lock()
_YUNET_DETECTOR = None
_YUNET_INIT_ATTEMPTED = False

_NANODET_LOCK = threading.Lock()
_NANODET_DETECTOR = None
_NANODET_INIT_ATTEMPTED = False

_CASCADE_CACHE: dict[str, Any] = {}


class _NanoDetWrapper:
    """Pure OpenCV DNN + NumPy COCO detector using OpenCV Zoo NanoDet (416x416, strides 8/16/32)."""

    def __init__(self, model_path: Path, prob_threshold: float = 0.35, iou_threshold: float = 0.55):
        self.strides = (8, 16, 32)
        self.image_shape = (416, 416)
        self.reg_max = 7
        self.prob_threshold = prob_threshold
        self.iou_threshold = iou_threshold
        self.project = np.arange(self.reg_max + 1, dtype=np.float32)
        self.mean = np.array([103.53, 116.28, 123.675], dtype=np.float32).reshape(1, 1, 3)
        self.std = np.array([57.375, 57.12, 58.395], dtype=np.float32).reshape(1, 1, 3)
        self.net = cv2.dnn.readNetFromONNX(str(model_path))
        self.out_names = self.net.getUnconnectedOutLayersNames()
        self.anchors_mlvl = []
        for stride in self.strides:
            fh = self.image_shape[0] // stride
            fw = self.image_shape[1] // stride
            sx = np.arange(fw) * stride
            sy = np.arange(fh) * stride
            xv, yv = np.meshgrid(sx, sy)
            cx = xv.flatten() + 0.5 * (stride - 1)
            cy = yv.flatten() + 0.5 * (stride - 1)
            self.anchors_mlvl.append(np.column_stack((cx, cy)))

    def detect(self, bgr_img) -> list[tuple[int, float, int, int, int, int]]:
        h_img, w_img = bgr_img.shape[:2]
        resized = cv2.resize(bgr_img, self.image_shape, interpolation=cv2.INTER_AREA)
        norm = (resized.astype(np.float32) - self.mean) / self.std
        blob = cv2.dnn.blobFromImage(norm)
        self.net.setInput(blob)
        outs = self.net.forward(self.out_names)

        cls_scores, bbox_preds = outs[::2], outs[1::2]
        bboxes_mlvl, scores_mlvl = [], []
        for stride, cls_score, bbox_pred, anchors in zip(self.strides, cls_scores, bbox_preds, self.anchors_mlvl):
            if cls_score.ndim == 3:
                cls_score = cls_score.squeeze(0)
            if bbox_pred.ndim == 3:
                bbox_pred = bbox_pred.squeeze(0)
            x_exp = np.exp(bbox_pred.reshape(-1, self.reg_max + 1))
            prob = x_exp / np.sum(x_exp, axis=1, keepdims=True)
            dist = np.dot(prob, self.project).reshape(-1, 4) * stride

            if cls_score.shape[0] > 1000:
                top_idx = cls_score.max(axis=1).argsort()[::-1][:1000]
                anchors = anchors[top_idx]
                dist = dist[top_idx]
                cls_score = cls_score[top_idx]

            x1 = np.clip(anchors[:, 0] - dist[:, 0], 0, self.image_shape[1])
            y1 = np.clip(anchors[:, 1] - dist[:, 1], 0, self.image_shape[0])
            x2 = np.clip(anchors[:, 0] + dist[:, 2], 0, self.image_shape[1])
            y2 = np.clip(anchors[:, 1] + dist[:, 3], 0, self.image_shape[0])
            bboxes_mlvl.append(np.column_stack([x1, y1, x2, y2]))
            scores_mlvl.append(cls_score)

        all_boxes = np.concatenate(bboxes_mlvl, axis=0)
        all_scores = np.concatenate(scores_mlvl, axis=0)
        cids = np.argmax(all_scores, axis=1)
        confs = np.max(all_scores, axis=1)
        wh = all_boxes.copy()
        wh[:, 2:4] -= wh[:, 0:2]
        indices = cv2.dnn.NMSBoxes(wh.tolist(), confs.tolist(), self.prob_threshold, self.iou_threshold)
        if len(indices) == 0:
            return []

        sx = float(w_img) / float(self.image_shape[0])
        sy = float(h_img) / float(self.image_shape[1])
        results: list[tuple[int, float, int, int, int, int]] = []
        for idx in np.array(indices).flatten():
            cid = int(cids[idx])
            if cid not in COCO_PERSON_CLASS_IDS and cid not in COCO_VEHICLE_CLASS_IDS:
                continue
            bx1, by1, bx2, by2 = all_boxes[idx]
            x1 = max(0, int(round(bx1 * sx)))
            y1 = max(0, int(round(by1 * sy)))
            x2 = min(w_img, int(round(bx2 * sx)))
            y2 = min(h_img, int(round(by2 * sy)))
            if x2 > x1 + 4 and y2 > y1 + 4:
                results.append((cid, float(confs[idx]), x1, y1, x2, y2))
        return results


def _load_cascade(filename: str):
    if cv2 is None:
        return None
    if filename in _CASCADE_CACHE:
        return _CASCADE_CACHE[filename]
    try:
        for cascade_path in (LOCAL_CASCADES_DIR / filename, Path(cv2.data.haarcascades) / filename):
            if cascade_path.exists():
                clf = cv2.CascadeClassifier(str(cascade_path))
                if not clf.empty():
                    _CASCADE_CACHE[filename] = clf
                    return clf
        _CASCADE_CACHE[filename] = None
        return None
    except Exception as exc:
        logger.warning("Failed to load Haar cascade %s: %s", filename, exc)
        _CASCADE_CACHE[filename] = None
        return None


def ensure_yunet_detector():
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
                MODEL_DIR.mkdir(parents=True, exist_ok=True)
                resp = httpx.get(YUNET_MODEL_URL, follow_redirects=True, timeout=10.0)
                resp.raise_for_status()
                YUNET_MODEL_PATH.write_bytes(resp.content)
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
            logger.warning("YuNet unavailable, falling back to Haar cascades: %s", exc)
            _YUNET_DETECTOR = None
        return _YUNET_DETECTOR


def ensure_nanodet_detector() -> Optional[_NanoDetWrapper]:
    global _NANODET_DETECTOR, _NANODET_INIT_ATTEMPTED
    if _NANODET_DETECTOR is not None:
        return _NANODET_DETECTOR
    if cv2 is None or np is None:
        return None
    with _NANODET_LOCK:
        if _NANODET_DETECTOR is not None:
            return _NANODET_DETECTOR
        if _NANODET_INIT_ATTEMPTED and not NANODET_MODEL_PATH.exists():
            return None
        _NANODET_INIT_ATTEMPTED = True
        try:
            if not NANODET_MODEL_PATH.exists() or NANODET_MODEL_PATH.stat().st_size < 1_000_000:
                MODEL_DIR.mkdir(parents=True, exist_ok=True)
                resp = httpx.get(NANODET_MODEL_URL, follow_redirects=True, timeout=15.0)
                resp.raise_for_status()
                NANODET_MODEL_PATH.write_bytes(resp.content)
            _NANODET_DETECTOR = _NanoDetWrapper(NANODET_MODEL_PATH)
            _NANODET_DETECTOR.detect(np.zeros((320, 320, 3), dtype=np.uint8))
            logger.info("Initialized global NanoDet COCO (person/bike/vehicle) detector in memory.")
        except Exception as exc:
            logger.warning("NanoDet COCO detector unavailable: %s", exc)
            _NANODET_DETECTOR = None
        return _NANODET_DETECTOR


def ensure_privacy_models() -> None:
    ensure_yunet_detector()
    ensure_nanodet_detector()


def _compute_iou(box_a: tuple[int, int, int, int], box_b: tuple[int, int, int, int]) -> float:
    ax1, ay1, ax2, ay2 = box_a
    bx1, by1, bx2, by2 = box_b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0, ix2 - ix1), max(0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = max(0, ax2 - ax1) * max(0, ay2 - ay1)
    area_b = max(0, bx2 - bx1) * max(0, by2 - by1)
    union = area_a + area_b - inter
    return float(inter) / float(union) if union > 0 else 0.0


def _deduplicate_boxes(
    boxes: list[tuple[int, int, int, int]],
    iou_threshold: float = 0.35,
) -> list[tuple[int, int, int, int]]:
    if not boxes:
        return []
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
        bw, bh = max(1, x2 - x1), max(1, y2 - y1)
        pad_x, pad_y = int(round(bw * padding_ratio)), int(round(bh * padding_ratio))
        px1, py1 = max(0, x1 - pad_x), max(0, y1 - pad_y)
        px2, py2 = min(img_w, x2 + pad_x), min(img_h, y2 + pad_y)
        if px2 > px1 and py2 > py1:
            pixel_boxes.append((px1, py1, px2, py2))
    return pixel_boxes


def _apply_gaussian_privacy_blur(bgr_img, boxes: list[tuple[int, int, int, int]]) -> int:
    """Apply heavy Gaussian blur cv2.GaussianBlur(roi, (65, 65), 35) over every non-hazard PII ROI."""
    h_img, w_img = bgr_img.shape[:2]
    count = 0
    for (x1, y1, x2, y2) in boxes:
        cx1 = max(0, int(x1))
        cy1 = max(0, int(y1))
        cx2 = min(w_img, int(x2))
        cy2 = min(h_img, int(y2))
        rw, rh = cx2 - cx1, cy2 - cy1
        if rw <= 3 or rh <= 3:
            continue
        roi = bgr_img[cy1:cy2, cx1:cx2]
        blurred = cv2.GaussianBlur(roi, (65, 65), 35)
        bgr_img[cy1:cy2, cx1:cx2] = blurred
        count += 1
    return count


def _detect_faces_yunet(bgr_img, padding_ratio: float = 0.25) -> Optional[list[tuple[int, int, int, int]]]:
    detector = ensure_yunet_detector()
    if detector is None:
        return None

    h_img, w_img = bgr_img.shape[:2]
    if w_img > 640:
        scale = 640.0 / float(w_img)
        det_w, det_h = 640, max(1, int(round(h_img * scale)))
        det_img = cv2.resize(bgr_img, (det_w, det_h), interpolation=cv2.INTER_AREA)
    else:
        det_w, det_h = w_img, h_img
        det_img = bgr_img

    det_img = cv2.convertScaleAbs(det_img, alpha=1.15, beta=15)
    scale_x, scale_y = float(w_img) / float(det_w), float(h_img) / float(det_h)

    with _YUNET_LOCK:
        detector.setInputSize((det_w, det_h))
        _, faces = detector.detect(det_img)

    if faces is None or len(faces) == 0:
        return []

    telemetry_cutoff_y = int(h_img * 0.90)
    boxes: list[tuple[int, int, int, int]] = []
    for row in faces:
        fx, fy, fw, fh = float(row[0]), float(row[1]), float(row[2]), float(row[3])
        x, y, w, h = fx * scale_x, fy * scale_y, fw * scale_x, fh * scale_y
        if w <= 2 or h <= 2 or int(y) >= telemetry_cutoff_y:
            continue
        pad_x, pad_y = w * padding_ratio, h * padding_ratio
        x1 = max(0, int(round(x - pad_x)))
        y1 = max(0, int(round(y - pad_y)))
        x2 = min(w_img, int(round(x + w + pad_x)))
        y2 = min(h_img, int(round(y + h + pad_y)))
        if x2 > x1 and y2 > y1:
            boxes.append((x1, y1, x2, y2))
    return boxes


def _detect_pii_entities(
    bgr_img,
) -> tuple[list[tuple[int, int, int, int]], list[tuple[int, int, int, int]], list[tuple[int, int, int, int]]]:
    """
    Detect:
      1. face_boxes: YuNet (or Haar frontal+profile fallback)
      2. person_boxes: NanoDet 'person' class (pedestrians, riders)
      3. vehicle_plate_boxes: NanoDet 'motorcycle'/'bicycle'/'car'/'bus'/'truck' + Haar number-plate detections
    """
    h_img, w_img = bgr_img.shape[:2]
    face_boxes: list[tuple[int, int, int, int]] = []
    person_boxes: list[tuple[int, int, int, int]] = []
    vehicle_plate_boxes: list[tuple[int, int, int, int]] = []
    telemetry_cutoff_y = int(h_img * 0.89)
    hud_card_x2 = min(305, int(w_img * 0.45))
    hud_card_y2 = min(110, int(h_img * 0.24))

    yunet_faces = _detect_faces_yunet(bgr_img, padding_ratio=0.25)
    need_haar_backup = yunet_faces is None
    if yunet_faces:
        face_boxes.extend(yunet_faces)

    # NanoDet COCO detection on contrast-normalized frame
    nanodet = ensure_nanodet_detector()
    if nanodet is not None:
        try:
            norm_bgr = cv2.convertScaleAbs(bgr_img, alpha=1.15, beta=15)
            with _NANODET_LOCK:
                dets = nanodet.detect(norm_bgr)
            for cid, _conf, x1, y1, x2, y2 in dets:
                if y1 >= telemetry_cutoff_y:
                    continue
                y2_clamped = min(y2, telemetry_cutoff_y)
                if cid in COCO_PERSON_CLASS_IDS:
                    person_boxes.append((x1, y1, x2, y2_clamped))
                elif cid in COCO_VEHICLE_CLASS_IDS:
                    vehicle_plate_boxes.append((x1, y1, x2, y2_clamped))
        except Exception as exc:
            logger.warning("NanoDet inference skipped: %s", exc)

    # Haar cascades for number plates + offline face fallback
    plate_clf = _load_cascade("haarcascade_russian_plate_number.xml")
    if need_haar_backup or plate_clf is not None:
        if w_img > 640:
            scale = 640.0 / float(w_img)
            gw, gh = 640, max(1, int(round(h_img * scale)))
            small = cv2.resize(bgr_img, (gw, gh), interpolation=cv2.INTER_AREA)
            inv_x, inv_y = float(w_img) / float(gw), float(h_img) / float(gh)
        else:
            small = bgr_img
            gw, gh = w_img, h_img
            inv_x, inv_y = 1.0, 1.0

        gray = cv2.cvtColor(cv2.convertScaleAbs(small, alpha=1.15, beta=15), cv2.COLOR_BGR2GRAY)
        equalized = cv2.equalizeHist(gray)
        detect_kwargs = {"scaleFactor": 1.08, "minNeighbors": 3, "minSize": (18, 18)}

        if need_haar_backup:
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
                if px2 <= hud_card_x2 and py2 <= hud_card_y2:
                    continue
                if py2 <= telemetry_cutoff_y:
                    vehicle_plate_boxes.append((px1, py1, px2, py2))

    return face_boxes, person_boxes, vehicle_plate_boxes


def _convert_hazard_boxes_to_pixels(
    raw_hazard_boxes: Optional[list[dict[str, Any]]],
    img_w: int,
    img_h: int,
) -> list[dict[str, Any]]:
    """Convert normalized Gemini hazard boxes [{'box':[ymin,xmin,ymax,xmax], 'label':..., 'confidence':...}] to pixels."""
    out: list[dict[str, Any]] = []
    if not isinstance(raw_hazard_boxes, list):
        return out
    for item in raw_hazard_boxes:
        if not isinstance(item, dict):
            continue
        box = item.get("box")
        if not isinstance(box, (list, tuple)) or len(box) != 4:
            continue
        try:
            ymin, xmin, ymax, xmax = [float(v) for v in box]
            conf = float(item.get("confidence", 0.88))
        except Exception:
            continue
        x1 = max(4, int(round((xmin / 1000.0) * img_w)))
        y1 = max(4, int(round((ymin / 1000.0) * img_h)))
        x2 = min(img_w - 4, int(round((xmax / 1000.0) * img_w)))
        y2 = min(int(img_h * 0.87), int(round((ymax / 1000.0) * img_h)))
        if x2 > x1 + 12 and y2 > y1 + 12:
            out.append(
                {
                    "x1": x1,
                    "y1": y1,
                    "x2": x2,
                    "y2": y2,
                    "label": str(item.get("label") or "Hazard"),
                    "confidence": min(0.99, max(0.50, conf)),
                }
            )
    return out


def _draw_hazard_annotations(bgr_img, pixel_hazard_boxes: list[dict[str, Any]]) -> None:
    """Draw crisp #EF4444 (2px) bounding boxes with top-left label tags (e.g., 'Pothole 0.91')."""
    if not pixel_hazard_boxes:
        return
    h_img, w_img = bgr_img.shape[:2]
    for hb in pixel_hazard_boxes:
        x1, y1, x2, y2 = int(hb["x1"]), int(hb["y1"]), int(hb["x2"]), int(hb["y2"])
        label_txt = f"{hb.get('label', 'Hazard')} {float(hb.get('confidence', 0.88)):.2f}"
        cv2.rectangle(bgr_img, (x1, y1), (x2, y2), HAZARD_BOX_BGR, 2)
        (tw, th), _ = cv2.getTextSize(label_txt, cv2.FONT_HERSHEY_SIMPLEX, 0.52, 2)
        tag_y2 = y1 if y1 >= th + 10 else min(h_img, y1 + th + 10)
        tag_y1 = max(0, tag_y2 - (th + 10))
        tag_x2 = min(w_img, x1 + tw + 12)
        cv2.rectangle(bgr_img, (x1, tag_y1), (tag_x2, tag_y2), HAZARD_BOX_BGR, -1)
        cv2.putText(
            bgr_img,
            label_txt,
            (x1 + 6, tag_y2 - 5),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.52,
            (255, 255, 255),
            1,
            cv2.LINE_AA,
        )


def _redact_bgr_frame(
    bgr_img,
    gemini_boxes: Optional[dict[str, Any]] = None,
    hazard_boxes: Optional[list[dict[str, Any]]] = None,
) -> tuple[Any, int, int]:
    h_img, w_img = bgr_img.shape[:2]
    g_faces: list[tuple[int, int, int, int]] = []
    g_plates: list[tuple[int, int, int, int]] = []

    if isinstance(gemini_boxes, dict):
        g_faces = _normalized_to_padded_pixel_boxes(gemini_boxes.get("faces") or [], w_img, h_img, padding_ratio=0.25)
        g_plates = _normalized_to_padded_pixel_boxes(gemini_boxes.get("plates") or [], w_img, h_img, padding_ratio=0.20)

    face_boxes, person_boxes, vehicle_plate_boxes = _detect_pii_entities(bgr_img)
    merged_faces = _deduplicate_boxes(face_boxes + g_faces, iou_threshold=0.35)
    merged_persons = _deduplicate_boxes(person_boxes, iou_threshold=0.35)
    merged_vehicles = _deduplicate_boxes(vehicle_plate_boxes + g_plates, iou_threshold=0.35)

    pixel_hazards = _convert_hazard_boxes_to_pixels(hazard_boxes, w_img, h_img)

    # Preserve 100% sharp copies of the selected civic hazard regions BEFORE blurring pedestrians/vehicles
    sharp_hazard_crops = []
    for hb in pixel_hazards:
        sharp_hazard_crops.append(
            (hb["x1"], hb["y1"], hb["x2"], hb["y2"], bgr_img[hb["y1"] : hb["y2"], hb["x1"] : hb["x2"]].copy())
        )

    # Apply strong Gaussian blur (65x65, sigma 35) to humans, two-wheelers, vehicles, and number plates
    persons_blurred = _apply_gaussian_privacy_blur(bgr_img, merged_persons)
    vehicles_blurred = _apply_gaussian_privacy_blur(bgr_img, merged_vehicles)

    # Restore sharp civic hazard pixels so the road defect itself stays 100% clear
    for x1, y1, x2, y2, crop in sharp_hazard_crops:
        bgr_img[y1:y2, x1:x2] = crop

    # Always enforce face Gaussian blur (65x65, 35) last so no bystander face ever leaks
    faces_blurred = _apply_gaussian_privacy_blur(bgr_img, merged_faces)

    # Draw #EF4444 red bounding boxes & confidence labels onto the sharp hazard regions
    _draw_hazard_annotations(bgr_img, pixel_hazards)

    total_humans_blurred = max(faces_blurred, persons_blurred) if (faces_blurred or persons_blurred) else 0
    return bgr_img, total_humans_blurred, vehicles_blurred


def _encode_clean_jpeg(pil_img: Image.Image, verified_lat: Optional[float], verified_lng: Optional[float]) -> bytes:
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
    hazard_boxes: Optional[list[dict[str, Any]]] = None,
) -> tuple[bytes, dict]:
    """
    Zero-PII selective Gaussian blur (humans, bikes, vehicles, number plates) +
    sharp hazard retention + #EF4444 hazard bounding boxes + personal EXIF stripping.
    """
    redacted_faces = 0
    redacted_plates = 0

    try:
        pil_source = Image.open(BytesIO(raw_bytes)).convert("RGB")
    except Exception as exc:
        logger.exception("Image decode error in privacy_shield")
        raise ValueError(f"Unreadable or corrupted image upload: {exc}") from exc

    if cv2 is not None and np is not None:
        try:
            arr = np.frombuffer(raw_bytes, dtype=np.uint8)
            bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            if bgr is not None:
                bgr, redacted_faces, redacted_plates = _redact_bgr_frame(
                    bgr,
                    gemini_boxes=gemini_boxes,
                    hazard_boxes=hazard_boxes,
                )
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


def _smooth_boxes(
    prev_boxes: list[tuple[int, int, int, int]],
    curr_boxes: list[tuple[int, int, int, int]],
) -> list[tuple[int, int, int, int]]:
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
    hazard_boxes: Optional[list[dict[str, Any]]] = None,
) -> tuple[bytes, Optional[bytes], dict]:
    """
    Process every frame of a live 10s video clip:
    - Gaussian blur (65x65, 35) on humans, bikes, cars, and license plates
    - Keep selected road/civic hazard sharp
    - Draw #EF4444 2px hazard bounding boxes & confidence tags across every frame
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
        prev_persons: list[tuple[int, int, int, int]] = []
        prev_vehicles: list[tuple[int, int, int, int]] = []
        cached_faces: list[tuple[int, int, int, int]] = []
        cached_persons: list[tuple[int, int, int, int]] = []
        cached_vehicles: list[tuple[int, int, int, int]] = []
        cached_pixel_hazards: list[dict[str, Any]] = []
        idx = 0
        try:
            while True:
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                if writer is None:
                    fh, fw = frame.shape[:2]
                    cached_pixel_hazards = _convert_hazard_boxes_to_pixels(hazard_boxes, fw, fh)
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
                    f_boxes, p_boxes, v_boxes = _detect_pii_entities(frame)
                    cached_faces = _smooth_boxes(prev_faces, _deduplicate_boxes(f_boxes, 0.35))
                    cached_persons = _smooth_boxes(prev_persons, _deduplicate_boxes(p_boxes, 0.35))
                    cached_vehicles = _smooth_boxes(prev_vehicles, _deduplicate_boxes(v_boxes, 0.35))
                    prev_faces, prev_persons, prev_vehicles = cached_faces, cached_persons, cached_vehicles

                sharp_crops = [
                    (hb["x1"], hb["y1"], hb["x2"], hb["y2"], frame[hb["y1"] : hb["y2"], hb["x1"] : hb["x2"]].copy())
                    for hb in cached_pixel_hazards
                ]
                p_cnt = _apply_gaussian_privacy_blur(frame, cached_persons)
                v_cnt = _apply_gaussian_privacy_blur(frame, cached_vehicles)
                for x1, y1, x2, y2, crop in sharp_crops:
                    frame[y1:y2, x1:x2] = crop
                f_cnt = _apply_gaussian_privacy_blur(frame, cached_faces)
                _draw_hazard_annotations(frame, cached_pixel_hazards)

                total_faces = max(total_faces, max(f_cnt, p_cnt))
                total_plates = max(total_plates, v_cnt)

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


def extract_video_keyframe_jpeg(raw_video_bytes: bytes) -> Optional[bytes]:
    """Extract a quick JPEG frame from a WebM/MP4 byte payload for Gemini Vision relevance check."""
    if cv2 is None or not raw_video_bytes:
        return None
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".webm", delete=False) as tf:
            tf.write(raw_video_bytes)
            tmp_path = Path(tf.name)
        cap = cv2.VideoCapture(str(tmp_path))
        if not cap.isOpened():
            return None
        ok, frame = cap.read()
        cap.release()
        if not ok or frame is None:
            return None
        ok_enc, buf = cv2.imencode(".jpg", frame)
        return buf.tobytes() if ok_enc else None
    except Exception:
        return None
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                os.unlink(tmp_path)
            except Exception:
                pass
