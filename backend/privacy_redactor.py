from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Optional

from PIL import ExifTags, Image

try:
    import cv2  # type: ignore
    import numpy as np  # type: ignore
except Exception:  # pragma: no cover
    cv2 = None
    np = None


def _load_cascade(filename: str):
    if cv2 is None:
        return None
    cascade_path = Path(cv2.data.haarcascades) / filename
    if not cascade_path.exists():
        return None
    clf = cv2.CascadeClassifier(str(cascade_path))
    return None if clf.empty() else clf


def _blur_regions(bgr_img, regions: list[tuple[int, int, int, int]]) -> int:
    count = 0
    h_img, w_img = bgr_img.shape[:2]
    for (x, y, w, h) in regions:
        x1 = max(0, int(x))
        y1 = max(0, int(y))
        x2 = min(w_img, int(x + w))
        y2 = min(h_img, int(y + h))
        if x2 <= x1 or y2 <= y1:
            continue
        roi = bgr_img[y1:y2, x1:x2]
        k = max(25, (min(w, h) // 2) | 1)
        bgr_img[y1:y2, x1:x2] = cv2.GaussianBlur(roi, (k, k), 0)
        count += 1
    return count


def redact_image_pii_and_strip_metadata(
    raw_bytes: bytes,
    verified_lat: Optional[float] = None,
    verified_lng: Optional[float] = None,
    extra_boxes: Optional[list[tuple[int, int, int, int]]] = None,
) -> tuple[bytes, dict]:
    """
    1. Detect & Gaussian-blur human faces and vehicle license plates via OpenCV Haar cascades
       (plus optional bounding boxes from Gemini).
    2. Strip all personal device/owner EXIF tags, retaining only verified hazard GPS coordinates
       when provided.
    Returns (redacted_jpeg_bytes, stats_dict).
    """
    redacted_faces = 0
    redacted_plates = 0

    if cv2 is not None and np is not None:
        arr = np.frombuffer(raw_bytes, dtype=np.uint8)
        bgr = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if bgr is not None:
            gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            face_clf = _load_cascade("haarcascade_frontalface_default.xml")
            plate_clf = _load_cascade("haarcascade_russian_plate_number.xml")

            if face_clf is not None:
                faces = face_clf.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=4, minSize=(24, 24))
                if len(faces) > 0:
                    redacted_faces = _blur_regions(bgr, [tuple(map(int, f)) for f in faces])

            if plate_clf is not None:
                plates = plate_clf.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=3, minSize=(30, 15))
                if len(plates) > 0:
                    redacted_plates = _blur_regions(bgr, [tuple(map(int, p)) for p in plates])

            if extra_boxes:
                _blur_regions(bgr, extra_boxes)

            rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
            pil_img = Image.fromarray(rgb)
        else:
            pil_img = Image.open(BytesIO(raw_bytes)).convert("RGB")
    else:
        pil_img = Image.open(BytesIO(raw_bytes)).convert("RGB")

    # Strip all device/owner EXIF tags; optionally embed ONLY verified hazard GPS
    clean_exif = Image.Exif()
    if verified_lat is not None and verified_lng is not None:
        def _to_dms(decimal: float):
            abs_val = abs(decimal)
            deg = int(abs_val)
            rem = (abs_val - deg) * 60.0
            mins = int(rem)
            secs = round((rem - mins) * 60.0 * 10000)
            return ((deg, 1), (mins, 1), (secs, 10000))

        clean_exif.get_ifd(ExifTags.IFD.GPSInfo).update(
            {
                ExifTags.GPS.GPSLatitudeRef: "N" if verified_lat >= 0 else "S",
                ExifTags.GPS.GPSLatitude: _to_dms(verified_lat),
                ExifTags.GPS.GPSLongitudeRef: "E" if verified_lng >= 0 else "W",
                ExifTags.GPS.GPSLongitude: _to_dms(verified_lng),
            }
        )

    out_buf = BytesIO()
    pil_img.save(out_buf, format="JPEG", quality=90, exif=clean_exif.tobytes())
    return out_buf.getvalue(), {
        "faces_blurred": redacted_faces,
        "plates_blurred": redacted_plates,
        "personal_metadata_stripped": True,
    }


def extract_and_redact_video_frame(video_path: Path) -> tuple[bytes, dict]:
    """Extract a key frame from a live video clip via OpenCV and apply PII face/plate redaction."""
    if cv2 is None:
        raise RuntimeError("OpenCV is required to process video frames.")

    cap = cv2.VideoCapture(str(video_path))
    try:
        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        target_idx = max(0, frame_count // 3)
        if target_idx > 0:
            cap.set(cv2.CAP_PROP_POS_FRAMES, target_idx)
        ok, frame = cap.read()
        if not ok or frame is None:
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, frame = cap.read()
        if not ok or frame is None:
            raise ValueError("Could not decode video frame from uploaded situation clip.")
        ok_enc, buf = cv2.imencode(".jpg", frame)
        if not ok_enc:
            raise ValueError("Failed to encode extracted video frame.")
        return redact_image_pii_and_strip_metadata(buf.tobytes())
    finally:
        cap.release()
