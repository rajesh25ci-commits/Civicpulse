from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Optional

from backend.privacy_shield import (  # noqa: F401
    ensure_nanodet_detector,
    ensure_privacy_models,
    ensure_yunet_detector,
    extract_video_keyframe_jpeg,
    redact_image_pii_and_strip_metadata,
    redact_video_in_temp_and_extract_frame,
)

logger = logging.getLogger("civicpulse.privacy_redactor")


def re_redact_existing_uploads(
    uploads_dir: Path,
    get_conn_fn,
    gemini_box_detector=None,
    extra_dirs: Optional[list[Path]] = None,
) -> dict[str, Any]:
    """One-time/startup migration pass across existing uploaded media files."""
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
