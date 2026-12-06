from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from io import BytesIO
from math import asin, cos, radians, sin, sqrt
from pathlib import Path
from typing import Any, Literal, Optional

import httpx
from dotenv import load_dotenv
from fastapi import Body, Depends, FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from PIL import ExifTags, Image
from pydantic import BaseModel, Field

# Load backend/.env explicitly
load_dotenv(Path(__file__).resolve().parent / ".env")

from backend.ai_engine import (
    analyze_corridor_1km,
    analyze_hazard_media,
    detect_pii_boxes_with_gemini,
    draft_statutory_notices,
    fetch_live_weather,
    fetch_nominatim_context,
    verify_closure_landmarks,
    verify_hazard_relevance_and_boxes,
)
from backend.database import (
    append_audit_log,
    generate_citizen_alias,
    get_connection,
    get_uploads_dir,
    hash_password,
    init_db,
    rechain_audit_logs,
    verify_audit_chain,
    verify_password,
)
from backend.geo_router import CORPS_GEOJSON_PATH, WARDS_GEOJSON_PATH, resolve_area_name, resolve_jurisdiction
from backend.privacy_shield import (
    ensure_privacy_models,
    extract_video_keyframe_jpeg,
    redact_image_pii_and_strip_metadata,
    redact_video_in_temp_and_extract_frame,
)
from backend.privacy_redactor import re_redact_existing_uploads

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("civicpulse.main")

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIST_DIR = BASE_DIR / "frontend" / "dist"
FRONTEND_DIR = BASE_DIR / "frontend"

CATEGORY_SLA_HOURS: dict[str, tuple[str, int]] = {
    "Electrical": ("Critical", 4),
    "Water Supply": ("Critical", 4),
    "Garbage & Solid Waste": ("High", 8),
    "Sanitation": ("High", 8),
    "Traffic": ("Critical", 4),
    "Roads": ("High", 12),
}

EXIF_MAX_DISTANCE_METERS = 30.0
DEDUP_RADIUS_METERS = 30.0
CHRONIC_REWORK_RADIUS_METERS = 15.0
CHRONIC_REWORK_DAYS = 60
CORRIDOR_RADIUS_METERS = 1000.0
CITIZEN_MAP_RADIUS_METERS = 1000.0
WARRANTY_HOURS = 72
NONCE_TTL_SECONDS = 120
TOKEN_TTL_HOURS = 24

_AUTH_SECRET = os.environ.get("CIVICPULSE_AUTH_SECRET") or "civicpulse-hackbites4-gba-signing-key"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(val: str) -> bytes:
    pad = "=" * (-len(val) % 4)
    return base64.urlsafe_b64decode(val + pad)


def create_access_token(user_row: dict[str, Any]) -> str:
    exp = int((_utc_now() + timedelta(hours=TOKEN_TTL_HOURS)).timestamp())
    payload = {
        "sub": user_row["id"],
        "role": user_row["role"],
        "authority_tier": int(user_row.get("authority_tier") or 0),
        "anonymous_alias": user_row["anonymous_alias"],
        "department": user_row.get("department"),
        "gba_corporation": user_row.get("gba_corporation"),
        "exp": exp,
    }
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(_AUTH_SECRET.encode("utf-8"), payload_b64.encode("utf-8"), hashlib.sha256).digest()
    return f"{payload_b64}.{_b64url_encode(sig)}"


def decode_access_token(token: str) -> dict[str, Any]:
    if "." not in token:
        raise HTTPException(status_code=401, detail="Invalid authentication token format.")
    payload_b64, sig_b64 = token.split(".", 1)
    expected_sig = hmac.new(_AUTH_SECRET.encode("utf-8"), payload_b64.encode("utf-8"), hashlib.sha256).digest()
    try:
        provided_sig = _b64url_decode(sig_b64)
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Malformed authentication token signature.") from exc

    if not hmac.compare_digest(expected_sig, provided_sig):
        raise HTTPException(status_code=401, detail="Invalid authentication token signature.")

    try:
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Corrupted authentication token payload.") from exc

    if int(payload.get("exp", 0)) < int(_utc_now().timestamp()):
        raise HTTPException(status_code=401, detail="Session expired. Please sign in again.")
    return payload


def get_current_user(authorization: Optional[str] = Header(default=None)) -> dict[str, Any]:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing Authorization: Bearer <token> header.")
    token = authorization.split(" ", 1)[1].strip()
    claims = decode_access_token(token)
    user_id = claims.get("sub")
    with get_connection() as conn:
        row = conn.execute(
            "SELECT id, role, authority_tier, anonymous_alias, department, gba_corporation FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=401, detail="User account no longer exists.")
    return dict(row)


def require_citizen(current_user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    if current_user["role"] != "CITIZEN":
        raise HTTPException(
            status_code=403,
            detail="Citizen role required. Authority accounts cannot submit citizen hazard reports.",
        )
    return current_user


def require_authority(current_user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    if current_user["role"] != "AUTHORITY":
        raise HTTPException(status_code=403, detail="Citizen accounts cannot access Authority Command.")
    return current_user


def require_authority_tier(min_tier: int):
    def _checker(current_user: dict[str, Any] = Depends(require_authority)) -> dict[str, Any]:
        tier = int(current_user.get("authority_tier") or 0)
        if tier < min_tier:
            raise HTTPException(
                status_code=403,
                detail=f"Tier {min_tier}+ Authority clearance required (your account is Tier {tier}).",
            )
        return current_user

    return _checker


def haversine_meters(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    earth_r = 6371000.0
    dlat = radians(lat2 - lat1)
    dlng = radians(lng2 - lng1)
    a = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlng / 2) ** 2
    return 2.0 * earth_r * asin(sqrt(a))


def _rational_to_float(val: Any) -> float:
    if isinstance(val, tuple) and len(val) == 2:
        num, den = val
        return float(num) / float(den) if den else 0.0
    return float(val)


def _dms_to_decimal(dms: Any, ref: str) -> float:
    deg = _rational_to_float(dms[0])
    mins = _rational_to_float(dms[1])
    secs = _rational_to_float(dms[2])
    decimal = deg + (mins / 60.0) + (secs / 3600.0)
    if ref in ("S", "W"):
        decimal = -decimal
    return round(decimal, 6)


def extract_exif_gps(image_bytes: bytes) -> tuple[float, float]:
    """Extract binary EXIF GPS (lat, lng) defensively using Pillow."""
    if not image_bytes:
        raise HTTPException(status_code=400, detail="Uploaded live photo is empty.")

    try:
        with Image.open(BytesIO(image_bytes)) as img:
            exif = img.getexif()
            gps_raw = exif.get_ifd(ExifTags.IFD.GPSInfo) if exif else {}
            if not gps_raw and hasattr(img, "_getexif") and img._getexif():
                legacy = img._getexif()
                for tag_id, value in legacy.items():
                    if ExifTags.TAGS.get(tag_id) == "GPSInfo":
                        gps_raw = value
                        break

        if not gps_raw:
            raise HTTPException(
                status_code=400,
                detail="Missing binary EXIF GPS metadata. Gallery uploads are blocked; use GeoCameraCapture.",
            )

        gps_named = {ExifTags.GPSTAGS.get(k, k): v for k, v in gps_raw.items()}
        lat_dms = gps_named.get("GPSLatitude")
        lat_ref = gps_named.get("GPSLatitudeRef")
        lng_dms = gps_named.get("GPSLongitude")
        lng_ref = gps_named.get("GPSLongitudeRef")

        if isinstance(lat_ref, bytes):
            lat_ref = lat_ref.decode("ascii", errors="ignore")
        if isinstance(lng_ref, bytes):
            lng_ref = lng_ref.decode("ascii", errors="ignore")

        if not lat_dms or not lng_dms or not lat_ref or not lng_ref or len(lat_dms) < 3 or len(lng_dms) < 3:
            raise HTTPException(status_code=400, detail="Incomplete EXIF GPS tags in live capture.")

        return _dms_to_decimal(lat_dms, str(lat_ref).upper()), _dms_to_decimal(lng_dms, str(lng_ref).upper())
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("EXIF GPS extraction failed")
        raise HTTPException(status_code=400, detail=f"Invalid EXIF GPS metadata in JPEG: {exc}") from exc


def _consume_capture_nonce(conn, nonce: str, expected_role: Optional[str] = None) -> None:
    if not nonce or not nonce.strip():
        raise HTTPException(
            status_code=400,
            detail="Missing single-use capture_nonce. Open GeoCameraCapture to obtain a cryptographic nonce.",
        )
    row = conn.execute("SELECT * FROM capture_nonces WHERE nonce = ?", (nonce.strip(),)).fetchone()
    if not row:
        raise HTTPException(status_code=400, detail="Invalid capture_nonce (unrecognized session).")
    if row["used_at"] is not None:
        raise HTTPException(status_code=400, detail="capture_nonce already consumed (anti-replay blocked).")
    if expected_role and row["role"] != expected_role:
        raise HTTPException(status_code=400, detail=f"capture_nonce role mismatch (expected {expected_role}).")

    exp_dt = _parse_iso(row["expires_at"])
    now = _utc_now()
    if exp_dt is None or now > exp_dt:
        raise HTTPException(status_code=400, detail="capture_nonce expired (>120s). Re-open GeoCameraCapture.")

    conn.execute("UPDATE capture_nonces SET used_at = ? WHERE nonce = ?", (_iso(now), nonce.strip()))


def _enrich_ticket(row, strip_owner_id: bool = True) -> dict[str, Any]:
    item = dict(row)
    now = _utc_now()

    sla_dt = _parse_iso(item.get("sla_deadline"))
    if item.get("status") in {"OPEN", "UNDER_CONSTRUCTION"} and sla_dt is not None and sla_dt <= now:
        item["status"] = "ESCALATED"
        if not item.get("ipgrs_draft") or not item.get("rti_notice"):
            notices = draft_statutory_notices(item)
            item["ipgrs_draft"] = notices["ipgrs_draft"]
            item["rti_notice"] = notices["rti_notice"]

    item["chronic_rework_flag"] = bool(item.get("chronic_rework_flag", 0))
    item["under_contractor_warranty"] = bool(item.get("under_contractor_warranty", 0))
    item["ppe_confirmed_by_crew"] = bool(item.get("ppe_confirmed_by_crew", 0))
    item["exif_verified"] = bool(item.get("exif_verified", 0))
    item["after_exif_verified"] = bool(item.get("after_exif_verified", 0))
    item["landmark_verified"] = bool(item.get("landmark_verified", 0))

    item["faces_blurred_count"] = int(item.get("faces_blurred_count") or 0)
    item["plates_blurred_count"] = int(item.get("plates_blurred_count") or 0)
    item["privacy_verified"] = bool(item.get("privacy_verified", 1))
    item["media_purged"] = bool(item.get("media_purged", 0))

    # Ensure before_image_url & before_photo_url are both populated consistently
    if item["media_purged"]:
        item["before_image_url"] = ""
        item["before_photo_url"] = ""
        item["media_url"] = ""
        item["after_media_url"] = ""
        item["evidence_photos"] = []
        item["corroborating_media"] = []
    else:
        before_url = item.get("before_image_url") or item.get("before_photo_url") or item.get("media_url") or ""
        item["before_image_url"] = before_url
        item["before_photo_url"] = before_url
        try:
            parsed_ev = json.loads(item.get("evidence_photos") or "[]")
            ev_list = [str(u) for u in parsed_ev if u] if isinstance(parsed_ev, list) else []
        except Exception:
            ev_list = []
        if not ev_list and before_url:
            ev_list = [before_url]
        item["evidence_photos"] = ev_list

        try:
            parsed_corr = json.loads(item.get("corroborating_media_json") or "[]")
            corr_list = parsed_corr if isinstance(parsed_corr, list) else []
        except Exception:
            corr_list = []
        if not corr_list and ev_list:
            corr_list = list(ev_list)
        item["corroborating_media"] = corr_list

    try:
        voters = json.loads(item.get("voter_ids_json") or "[]")
        if not isinstance(voters, list):
            voters = []
    except Exception:
        voters = []
    if not voters and item.get("reporter_alias"):
        voters = [{"citizen_id": item["reporter_alias"], "voted_at": item.get("created_at") or ""}]
    item["voter_ids"] = voters
    item["vote_count"] = max(int(item.get("vote_count") or 1), len(voters))
    item["high_priority_red"] = bool(item["vote_count"] > 5)
    item["area_name"] = item.get("area_name") or resolve_area_name(
        item.get("latitude", 12.9255),
        item.get("longitude", 77.5186),
        item.get("ward_name"),
    )
    item["escalation_level"] = int(item.get("escalation_level") or 1)
    item["escalation_reason"] = item.get("escalation_reason") or ""
    item["payment_frozen"] = bool(item.get("payment_frozen") or item["escalation_level"] >= 3)
    item["aee_warning_issued"] = bool(item.get("aee_warning_issued", 0))
    item["zonal_show_cause_issued"] = bool(item.get("zonal_show_cause_issued", 0))
    item["contractor_blacklist_flagged"] = bool(item.get("contractor_blacklist_flagged", 0))

    try:
        item["ppe_required_items"] = json.loads(item.get("ppe_required_items") or "[]")
    except Exception:
        item["ppe_required_items"] = []

    try:
        item["fix_sequence"] = json.loads(item.get("fix_sequence_json") or "[]")
    except Exception:
        item["fix_sequence"] = []

    prov_dt = _parse_iso(item.get("provisional_at"))
    if item.get("status") == "PROVISIONAL_FIX" and prov_dt is not None:
        elapsed_h = (now - prov_dt).total_seconds() / 3600.0
        rem = max(0.0, WARRANTY_HOURS - elapsed_h)
        item["probation_hours_remaining"] = round(rem, 1)
    else:
        item["probation_hours_remaining"] = 0.0

    item["live_geo_exif_badge"] = bool(
        item["exif_verified"] and item.get("capture_mode") in {"LIVE_CAMERA", "LIVE_VIDEO"}
    )

    if strip_owner_id:
        item.pop("reporter_user_id", None)
    item.pop("full_name", None)
    item.pop("email", None)
    return item


def _compute_ward_leaderboard(tickets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_ward: dict[str, dict[str, Any]] = {}
    for t in tickets:
        ward = t.get("ward_name") or "Unknown Ward"
        entry = by_ward.setdefault(
            ward,
            {
                "ward_name": ward,
                "ward_number": t.get("ward_number") or "",
                "gba_corporation": t.get("gba_corporation") or "",
                "total_issues": 0,
                "open_issues": 0,
                "under_construction": 0,
                "escalated_issues": 0,
                "provisional_issues": 0,
                "solved_issues": 0,
            },
        )
        entry["total_issues"] += 1
        st = t.get("status")
        if st == "OPEN":
            entry["open_issues"] += 1
        elif st == "UNDER_CONSTRUCTION":
            entry["under_construction"] += 1
        elif st == "ESCALATED":
            entry["escalated_issues"] += 1
        elif st == "PROVISIONAL_FIX":
            entry["provisional_issues"] += 1
        elif st == "SOLVED":
            entry["solved_issues"] += 1

    leaderboard = []
    for entry in by_ward.values():
        total = entry["total_issues"]
        closed_like = entry["solved_issues"] + entry["provisional_issues"]
        rate = round((closed_like / total) * 100, 1) if total > 0 else 0.0
        if rate >= 75:
            grade = "A+"
        elif rate >= 50:
            grade = "B"
        elif rate > 0:
            grade = "C"
        else:
            grade = "Action Needed"
        entry["resolution_rate"] = rate
        entry["grade"] = grade
        leaderboard.append(entry)

    leaderboard.sort(
        key=lambda x: (-x["resolution_rate"], x["escalated_issues"], -x["total_issues"], x["ward_name"])
    )
    return leaderboard


def _find_nearby_tickets(
    conn,
    lat: float,
    lng: float,
    exclude_id: Optional[int] = None,
    radius_m: float = CORRIDOR_RADIUS_METERS,
    only_user_id: Optional[int] = None,
) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM civic_tickets WHERE status != 'SOLVED'").fetchall()
    nearby: list[dict[str, Any]] = []
    for r in rows:
        if exclude_id is not None and r["id"] == exclude_id:
            continue
        if only_user_id is not None and r["reporter_user_id"] != only_user_id:
            continue
        dist = haversine_meters(lat, lng, float(r["latitude"]), float(r["longitude"]))
        if dist <= radius_m:
            d = _enrich_ticket(r)
            d["distance_meters"] = round(dist, 1)
            nearby.append(d)
    nearby.sort(key=lambda item: item["distance_meters"])
    return nearby


class AuthRegisterPayload(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=100)
    email: str = Field(..., min_length=5, max_length=120)
    password: str = Field(..., min_length=4, max_length=100)
    role: Literal["CITIZEN", "AUTHORITY"]
    authority_tier: int = Field(default=1, ge=0, le=4)
    department: Optional[str] = Field(default=None, max_length=80)
    gba_corporation: str = Field(default="Bengaluru West City Corporation", max_length=80)
    otp_verification_token: Optional[str] = Field(default=None, max_length=120)


class AuthSendOtpPayload(BaseModel):
    email: str = Field(..., min_length=5, max_length=120)
    full_name: str = Field(default="", max_length=100)
    role: Literal["CITIZEN", "AUTHORITY"] = "CITIZEN"


class AuthVerifyOtpPayload(BaseModel):
    email: str = Field(..., min_length=5, max_length=120)
    otp: str = Field(..., min_length=6, max_length=6)


class AuthLoginPayload(BaseModel):
    email: str = Field(..., min_length=3, max_length=120)
    password: str = Field(..., min_length=3, max_length=100)


class TicketReopenPayload(BaseModel):
    reason: str = Field(default="Hazard persists or repair failed during 72-hour probation", max_length=400)


class TicketFinalizePayload(BaseModel):
    purge_media: bool = False


def _delete_ticket_media_files(ticket_row: Any) -> list[str]:
    """Physically delete stored media file(s) for a ticket from uploads_dir & backend/media/."""
    urls = [
        ticket_row["before_image_url"] if "before_image_url" in ticket_row.keys() else "",
        ticket_row["before_photo_url"] if "before_photo_url" in ticket_row.keys() else "",
        ticket_row["media_url"] if "media_url" in ticket_row.keys() else "",
        ticket_row["after_media_url"] if "after_media_url" in ticket_row.keys() else "",
    ]
    if "evidence_photos" in ticket_row.keys() and ticket_row["evidence_photos"]:
        try:
            ev_urls = json.loads(ticket_row["evidence_photos"] or "[]")
            if isinstance(ev_urls, list):
                urls.extend([str(u) for u in ev_urls if u])
        except Exception:
            pass
    names: list[str] = []
    for url in urls:
        if not url:
            continue
        name = Path(str(url)).name
        if name and "/" not in name and "\\" not in name and name not in names:
            names.append(name)

    candidate_dirs = [get_uploads_dir(), BASE_DIR / "backend" / "media", BASE_DIR / "uploads"]
    deleted: list[str] = []
    for name in names:
        for folder in candidate_dirs:
            if not folder.exists():
                continue
            target = (folder / name).resolve()
            try:
                target.relative_to(folder.resolve())
            except ValueError:
                continue
            if target.exists() and target.is_file():
                try:
                    target.unlink()
                    if name not in deleted:
                        deleted.append(name)
                except Exception as exc:
                    logger.warning("Failed deleting media file %s: %s", target, exc)
    return deleted


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    ensure_privacy_models()
    try:
        re_redact_existing_uploads(
            uploads_dir=get_uploads_dir(),
            get_conn_fn=get_connection,
            gemini_box_detector=None,
            extra_dirs=[BASE_DIR / "backend" / "media"],
        )
    except Exception as exc:
        logger.warning("Startup re-redaction pass skipped/partial: %s", exc)
    yield


app = FastAPI(
    title="CivicPulse Radar (HackBites 4.0)",
    description="Role-authenticated, privacy-redacted GBA 369-ward civic grievance & safety platform.",
    version="3.2.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health_check():
    return {"status": "ok", "service": "CivicPulse Radar"}


def _hash_otp(email_norm: str, otp: str) -> str:
    return hashlib.sha256(f"{_AUTH_SECRET}:{email_norm}:{otp}".encode("utf-8")).hexdigest()


@app.post("/api/auth/send-otp")
async def send_signup_otp(payload: AuthSendOtpPayload):
    email_norm = payload.email.strip().lower()
    if "@" not in email_norm or "." not in email_norm.split("@", 1)[-1]:
        raise HTTPException(status_code=400, detail="Enter a valid Gmail / email address.")

    with get_connection() as conn:
        if conn.execute("SELECT id FROM users WHERE email = ?", (email_norm,)).fetchone():
            raise HTTPException(
                status_code=409,
                detail="An account with this email already exists. Please switch to Sign In.",
            )

        otp = f"{secrets.randbelow(900000) + 100000}"
        now = _utc_now()
        expires_at = now + timedelta(minutes=5)
        conn.execute(
            """
            INSERT OR REPLACE INTO email_otps (
                email, otp_hash, full_name, role, verified, verification_token, expires_at, created_at
            ) VALUES (?, ?, ?, ?, 0, '', ?, ?)
            """,
            (
                email_norm,
                _hash_otp(email_norm, otp),
                payload.full_name.strip(),
                payload.role,
                _iso(expires_at),
                _iso(now),
            ),
        )

    brevo_key = (os.environ.get("BREVO_API_KEY") or "").strip()
    sender_email = (os.environ.get("BREVO_SENDER_EMAIL") or "noreply@civicpulse.in").strip()
    if not brevo_key:
        logger.info("DEV MODE OTP for %s (valid 5 min): %s", email_norm, otp)
        return {
            "sent": True,
            "via": "dev_console",
            "expires_in_seconds": 300,
            "dev_otp_hint": otp,
            "message": f"Dev OTP logged to server console for {email_norm} (BREVO_API_KEY unset).",
        }

    brevo_body = {
        "sender": {"name": "CivicPulse Radar", "email": sender_email},
        "to": [{"email": email_norm}],
        "subject": "CivicPulse Radar — Your 6-Digit Verification OTP",
        "htmlContent": (
            "<div style='font-family:Inter,Arial,sans-serif;max-width:480px;margin:auto;padding:24px;"
            "border:1px solid #e2e8f0;border-radius:14px;background:#f8fafc;'>"
            "<h2 style='color:#059669;margin-top:0;'>CivicPulse Radar Verification</h2>"
            "<p style='color:#334155;font-size:14px;'>Use this 6-digit OTP to verify your email and create your password:</p>"
            f"<div style='font-size:28px;font-weight:800;letter-spacing:6px;color:#0f172a;background:#fff;"
            f"padding:14px 20px;border-radius:10px;border:1px solid #cbd5e1;text-align:center;'>{otp}</div>"
            "<p style='color:#64748b;font-size:12px;margin-top:16px;'>Expires in 5 minutes. Never share this code.</p>"
            "</div>"
        ),
    }

    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post(
                "https://api.brevo.com/v3/smtp/email",
                headers={
                    "api-key": brevo_key,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                json=brevo_body,
            )
        if resp.status_code in (200, 201, 202):
            return {
                "sent": True,
                "via": "brevo",
                "expires_in_seconds": 300,
                "message": f"6-digit verification OTP sent to {email_norm} via Brevo.",
            }
        logger.warning("Brevo API returned %s: %s", resp.status_code, resp.text[:300])
        # Safe fallback so local verification never hangs if sender isn't verified or quota limited
        logger.info("FALLBACK OTP for %s (valid 5 min): %s", email_norm, otp)
        return {
            "sent": True,
            "via": "dev_fallback",
            "expires_in_seconds": 300,
            "dev_otp_hint": otp,
            "message": f"Brevo status {resp.status_code} — dev fallback OTP issued for {email_norm}.",
        }
    except Exception as exc:
        logger.warning("Brevo API request failed (%s); logging dev OTP fallback for %s: %s", exc, email_norm, otp)
        return {
            "sent": True,
            "via": "dev_fallback",
            "expires_in_seconds": 300,
            "dev_otp_hint": otp,
            "message": f"Network fallback OTP issued for {email_norm}.",
        }


@app.post("/api/auth/verify-otp")
def verify_signup_otp(payload: AuthVerifyOtpPayload):
    email_norm = payload.email.strip().lower()
    otp_clean = payload.otp.strip()
    if len(otp_clean) != 6 or not otp_clean.isdigit():
        raise HTTPException(status_code=400, detail="Enter the 6-digit numeric OTP.")

    with get_connection() as conn:
        row = conn.execute("SELECT * FROM email_otps WHERE email = ?", (email_norm,)).fetchone()
        if not row:
            raise HTTPException(status_code=400, detail="No active OTP request found for this email.")

        exp = _parse_iso(row["expires_at"])
        if exp is not None and exp < _utc_now():
            raise HTTPException(status_code=400, detail="OTP has expired. Request a new 6-digit OTP.")

        if not hmac.compare_digest(row["otp_hash"], _hash_otp(email_norm, otp_clean)):
            raise HTTPException(status_code=400, detail="Incorrect 6-digit OTP. Please try again.")

        ver_token = secrets.token_urlsafe(24)
        conn.execute(
            "UPDATE email_otps SET verified = 1, verification_token = ? WHERE email = ?",
            (ver_token, email_norm),
        )

    return {
        "verified": True,
        "email": email_norm,
        "otp_verification_token": ver_token,
        "message": "Email verified via OTP! Set your password to complete signup.",
    }


@app.post("/api/auth/register", status_code=201)
def register_user(payload: AuthRegisterPayload):
    email_norm = payload.email.strip().lower()
    if payload.role == "AUTHORITY" and not (payload.department and payload.department.strip()):
        raise HTTPException(status_code=400, detail="Department is required for Authority accounts.")

    alias = (
        generate_citizen_alias()
        if payload.role == "CITIZEN"
        else f"{payload.department.strip()} Authority"
    )
    dept = payload.department.strip() if payload.role == "AUTHORITY" and payload.department else None
    now_iso = _iso(_utc_now())

    with get_connection() as conn:
        if payload.otp_verification_token:
            otp_row = conn.execute("SELECT * FROM email_otps WHERE email = ?", (email_norm,)).fetchone()
            if (
                not otp_row
                or int(otp_row["verified"]) != 1
                or not hmac.compare_digest(otp_row["verification_token"] or "", payload.otp_verification_token)
            ):
                raise HTTPException(status_code=400, detail="Invalid or unverified email OTP session.")
            exp = _parse_iso(otp_row["expires_at"])
            if exp is not None and exp < _utc_now():
                raise HTTPException(status_code=400, detail="Email verification session expired. Re-verify OTP.")

        existing = conn.execute("SELECT id FROM users WHERE email = ?", (email_norm,)).fetchone()
        if existing:
            raise HTTPException(status_code=409, detail="An account with this email already exists.")

        if payload.role == "CITIZEN":
            while conn.execute("SELECT id FROM users WHERE anonymous_alias = ?", (alias,)).fetchone():
                alias = generate_citizen_alias()

        auth_tier = int(payload.authority_tier or 1) if payload.role == "AUTHORITY" else 0
        cur = conn.execute(
            """
            INSERT INTO users (
                full_name, email, password_hash, role, authority_tier, anonymous_alias,
                department, gba_corporation, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.full_name.strip(),
                email_norm,
                hash_password(payload.password),
                payload.role,
                auth_tier,
                alias,
                dept,
                payload.gba_corporation.strip() or "Bengaluru West City Corporation",
                now_iso,
            ),
        )
        conn.execute("DELETE FROM email_otps WHERE email = ?", (email_norm,))
        user_row = dict(
            conn.execute(
                "SELECT id, role, authority_tier, anonymous_alias, department, gba_corporation FROM users WHERE id = ?",
                (cur.lastrowid,),
            ).fetchone()
        )

    token = create_access_token(user_row)
    return {
        "access_token": token,
        "token_type": "bearer",
        "user_id": user_row["id"],
        "role": user_row["role"],
        "authority_tier": int(user_row.get("authority_tier") or 0),
        "anonymous_alias": user_row["anonymous_alias"],
        "department": user_row["department"],
        "gba_corporation": user_row["gba_corporation"],
    }


@app.post("/api/auth/login")
def login_user(payload: AuthLoginPayload):
    email_norm = payload.email.strip().lower()
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (email_norm,)).fetchone()

    if not row or not verify_password(payload.password, row["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    user_public = {
        "id": row["id"],
        "role": row["role"],
        "authority_tier": int(row["authority_tier"] or 0) if "authority_tier" in row.keys() else (4 if row["role"] == "AUTHORITY" else 0),
        "anonymous_alias": row["anonymous_alias"],
        "department": row["department"],
        "gba_corporation": row["gba_corporation"],
    }
    token = create_access_token(user_public)
    return {
        "access_token": token,
        "token_type": "bearer",
        "user_id": user_public["id"],
        "role": user_public["role"],
        "authority_tier": user_public["authority_tier"],
        "anonymous_alias": user_public["anonymous_alias"],
        "department": user_public["department"],
        "gba_corporation": user_public["gba_corporation"],
    }


@app.get("/api/auth/me")
def get_me(current_user: dict[str, Any] = Depends(get_current_user)):
    return {
        "user_id": current_user["id"],
        "role": current_user["role"],
        "authority_tier": int(current_user.get("authority_tier") or 0),
        "anonymous_alias": current_user["anonymous_alias"],
        "department": current_user["department"],
        "gba_corporation": current_user["gba_corporation"],
    }


@app.get("/api/capture-session")
def issue_capture_session(
    role: Literal["CITIZEN", "OFFICER"] = Query(default="CITIZEN"),
    current_user: dict[str, Any] = Depends(get_current_user),
):
    if current_user["role"] == "CITIZEN" and role != "CITIZEN":
        raise HTTPException(status_code=403, detail="Citizen accounts can only start CITIZEN capture sessions.")
    if current_user["role"] == "AUTHORITY" and role != "OFFICER":
        raise HTTPException(status_code=403, detail="Authority accounts can only start OFFICER closure sessions.")

    now = _utc_now()
    expires = now + timedelta(seconds=NONCE_TTL_SECONDS)
    nonce = f"CPN-{secrets.token_hex(8).upper()}"
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO capture_nonces (nonce, role, created_at, expires_at, used_at) VALUES (?, ?, ?, ?, NULL)",
            (nonce, role, _iso(now), _iso(expires)),
        )
    return {
        "capture_nonce": nonce,
        "role": role,
        "expires_at": _iso(expires),
        "ttl_seconds": NONCE_TTL_SECONDS,
    }


@app.get("/api/jurisdiction")
def get_jurisdiction(
    lat: float = Query(..., ge=-90.0, le=90.0),
    lng: float = Query(..., ge=-180.0, le=180.0),
    category: str = Query(default="Roads"),
):
    try:
        return resolve_jurisdiction(lat, lng, category)
    except Exception as exc:
        logger.exception("Jurisdiction lookup error")
        raise HTTPException(status_code=400, detail=f"Could not resolve jurisdiction: {exc}") from exc


@app.get("/api/weather")
async def get_weather(
    lat: float = Query(default=12.9255, ge=-90.0, le=90.0),
    lng: float = Query(default=77.5186, ge=-180.0, le=180.0),
):
    return await fetch_live_weather(lat, lng)


@app.get("/api/radar/wards")
def get_gba_wards_geojson():
    if not WARDS_GEOJSON_PATH.exists():
        raise HTTPException(status_code=404, detail="GBA wards GeoJSON not found.")
    return json.loads(WARDS_GEOJSON_PATH.read_text(encoding="utf-8"))


@app.get("/api/radar/corporations")
def get_gba_corporations_geojson():
    if not CORPS_GEOJSON_PATH.exists():
        raise HTTPException(status_code=404, detail="GBA corporations GeoJSON not found.")
    return json.loads(CORPS_GEOJSON_PATH.read_text(encoding="utf-8"))


def _filter_tickets_for_user(
    rows: list[Any],
    current_user: dict[str, Any],
    lat: float,
    lng: float,
) -> list[dict[str, Any]]:
    tickets: list[dict[str, Any]] = []
    if current_user["role"] == "CITIZEN":
        uid = current_user["id"]
        for r in rows:
            if r["reporter_user_id"] != uid:
                continue
            dist = haversine_meters(float(r["latitude"]), float(r["longitude"]), lat, lng)
            if dist <= CITIZEN_MAP_RADIUS_METERS:
                enriched = _enrich_ticket(r, strip_owner_id=True)
                enriched["distance_meters"] = round(dist, 1)
                tickets.append(enriched)
    else:
        for r in rows:
            tickets.append(_enrich_ticket(r, strip_owner_id=True))

    status_rank = {"ESCALATED": 0, "REOPENED_VETO": 0, "OPEN": 1, "UNDER_CONSTRUCTION": 2, "PROVISIONAL_FIX": 3, "SOLVED": 4}
    tickets.sort(
        key=lambda t: (
            0 if t.get("high_priority_red") and t["status"] not in {"PROVISIONAL_FIX", "SOLVED"} else 1,
            status_rank.get(t["status"], 9),
            -int(t.get("escalation_level") or 1),
            -int(t.get("vote_count") or 1),
            -float(t["severity_score"]),
            t["sla_deadline"],
        )
    )
    return tickets


def evaluate_ticket_escalations(conn) -> None:
    """
    Automatic 4-Tier Authority Escalation Evaluator:
      Level 1: Default Field Engineer / Lineman (elapsed < 75%)
      Level 2: Sub-Division AEE (elapsed >= 75% OR status == 'REOPENED_VETO')
      Level 3: Zonal Joint Commissioner (elapsed >= 100%, OR chronic_rework, OR vote_count > 5 -> payment_frozen = 1)
      Level 4: GBA Chief Commissioner (elapsed >= 200% SLA double-breach)
    Every monotonic level promotion appends an immutable entry to SHA-256 audit_logs.
    """
    now = _utc_now()
    rows = conn.execute(
        "SELECT * FROM civic_tickets WHERE status IN ('OPEN', 'UNDER_CONSTRUCTION', 'ESCALATED', 'REOPENED_VETO')"
    ).fetchall()
    for row in rows:
        created_dt = _parse_iso(row["created_at"])
        sla_dt = _parse_iso(row["sla_deadline"])
        if created_dt and sla_dt and sla_dt > created_dt:
            elapsed_ratio = (now - created_dt).total_seconds() / (sla_dt - created_dt).total_seconds()
        elif sla_dt and now >= sla_dt:
            elapsed_ratio = 1.0
        else:
            elapsed_ratio = 0.0

        cur_level = int(row["escalation_level"] or 1)
        cur_reason = str(row["escalation_reason"] or "")
        votes = int(row["vote_count"] or 1)
        is_chronic = int(row["chronic_rework_flag"] or 0) == 1
        st = str(row["status"] or "OPEN")

        target_level = 1
        target_reason = cur_reason

        if elapsed_ratio >= 2.0:
            target_level = 4
            target_reason = "200%+ SLA Double-Breach -> Escalated to Tier 4 GBA Chief Commissioner"
        elif elapsed_ratio >= 1.0 or st == "ESCALATED" or is_chronic or votes > 5:
            target_level = 3
            if votes > 5:
                target_reason = "🔴 Vote Count >5 Red Flag -> Zonal Joint Commissioner (Payout Frozen)"
            elif is_chronic:
                target_reason = "Chronic Rework Defect -> Zonal Joint Commissioner (Payout Frozen)"
            else:
                target_reason = "100% SLA Breached -> Zonal Joint Commissioner (Payout Frozen)"
        elif elapsed_ratio >= 0.75 or st == "REOPENED_VETO":
            target_level = 2
            target_reason = "≥75% SLA Warning / Citizen Veto -> Sub-Division AEE"

        new_level = max(cur_level, target_level)
        new_reason = target_reason if target_level >= cur_level and target_reason else cur_reason
        new_status = "ESCALATED" if (st in {"OPEN", "UNDER_CONSTRUCTION"} and elapsed_ratio >= 1.0) else st
        new_frozen = 1 if (int(row["payment_frozen"] or 0) == 1 or new_level >= 3) else 0

        if new_level > cur_level or new_status != st or new_frozen != int(row["payment_frozen"] or 0):
            ipgrs = row["ipgrs_draft"] or ""
            rti = row["rti_notice"] or ""
            if new_status == "ESCALATED" and (not ipgrs or not rti):
                notices = draft_statutory_notices(dict(row))
                ipgrs = notices["ipgrs_draft"]
                rti = notices["rti_notice"]

            conn.execute(
                """
                UPDATE civic_tickets
                SET escalation_level = ?,
                    escalation_reason = ?,
                    status = ?,
                    payment_frozen = ?,
                    ipgrs_draft = ?,
                    rti_notice = ?
                WHERE id = ?
                """,
                (new_level, new_reason, new_status, new_frozen, ipgrs, rti, row["id"]),
            )
            if new_level > cur_level:
                append_audit_log(
                    conn,
                    row["id"],
                    row["ticket_code"],
                    f"AUTO_ESCALATED_TIER_{new_level}",
                    "SYSTEM_SLA_ENGINE",
                    {
                        "from_tier": cur_level,
                        "to_tier": new_level,
                        "reason": new_reason,
                        "payment_frozen": bool(new_frozen),
                        "vote_count": votes,
                    },
                )


@app.get("/api/tickets")
def list_tickets(
    lat: float = Query(default=12.9255, ge=-90.0, le=90.0),
    lng: float = Query(default=77.5186, ge=-180.0, le=180.0),
    current_user: dict[str, Any] = Depends(get_current_user),
):
    with get_connection() as conn:
        evaluate_ticket_escalations(conn)
        rows = conn.execute("SELECT * FROM civic_tickets ORDER BY id DESC").fetchall()

    tickets = _filter_tickets_for_user(rows, current_user, lat, lng)
    return {
        "role": current_user["role"],
        "authority_tier": int(current_user.get("authority_tier") or 0),
        "scope": "PERSONAL_1KM" if current_user["role"] == "CITIZEN" else "CITY_WIDE_ALL_WARDS",
        "tickets": tickets,
    }


@app.get("/api/safety-hazards")
def list_anonymized_safety_hazards(
    lat: float = Query(default=12.9255, ge=-90.0, le=90.0),
    lng: float = Query(default=77.5186, ge=-180.0, le=180.0),
    radius: float = Query(default=2000.0, ge=50.0, le=10000.0),
    current_user: dict[str, Any] = Depends(get_current_user),
):
    """
    Anonymized public safety radar feed within radius (default 2 km) for GPS proximity,
    hazard-bypass detour computation, and 1 km citizen upvote endorsement.
    Contains ZERO reporter PII, descriptions, or media.
    """
    now = _utc_now()
    my_alias = current_user.get("anonymous_alias") or ""
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, ticket_code, category, severity_score, status, sla_deadline,
                   latitude, longitude, ward_name, area_name, vote_count, voter_ids_json
            FROM civic_tickets
            WHERE status IN ('OPEN', 'UNDER_CONSTRUCTION', 'ESCALATED', 'REOPENED_VETO')
            ORDER BY id DESC
            """
        ).fetchall()

    hazards: list[dict[str, Any]] = []
    for row in rows:
        h_lat = float(row["latitude"])
        h_lng = float(row["longitude"])
        dist = haversine_meters(lat, lng, h_lat, h_lng)
        if dist > radius:
            continue
        effective_status = row["status"]
        sla_dt = _parse_iso(row["sla_deadline"])
        if effective_status in {"OPEN", "UNDER_CONSTRUCTION"} and sla_dt is not None and sla_dt <= now:
            effective_status = "ESCALATED"
        try:
            voters = json.loads(row["voter_ids_json"] or "[]")
            has_voted = any(v.get("citizen_id") == my_alias for v in voters if isinstance(v, dict))
        except Exception:
            has_voted = False
        votes = int(row["vote_count"] or 1)
        hazards.append(
            {
                "id": int(row["id"]),
                "category": row["category"],
                "severity": float(row["severity_score"] or 7.5),
                "status": effective_status,
                "lat": round(h_lat, 6),
                "lng": round(h_lng, 6),
                "ward_name": row["ward_name"] or "Bengaluru Ward",
                "area_name": row["area_name"] or "RR Nagar",
                "vote_count": votes,
                "high_priority_red": bool(votes > 5),
                "has_voted": has_voted,
                "distance_meters": round(dist, 1),
            }
        )

    hazards.sort(key=lambda h: (h["distance_meters"], -h["severity"]))
    return {
        "hazards": hazards,
        "radius_meters": radius,
        "count": len(hazards),
    }


@app.get("/api/audit-logs")
def get_audit_logs(
    ticket_id: Optional[int] = Query(default=None),
    limit: int = Query(default=80, ge=1, le=300),
    current_user: dict[str, Any] = Depends(get_current_user),
):
    with get_connection() as conn:
        all_rows = [dict(r) for r in conn.execute("SELECT * FROM audit_logs ORDER BY id ASC").fetchall()]
        chain_valid = verify_audit_chain(all_rows)

        if current_user["role"] == "CITIZEN":
            owned_ids = {
                r["id"]
                for r in conn.execute(
                    "SELECT id FROM civic_tickets WHERE reporter_user_id = ?",
                    (current_user["id"],),
                ).fetchall()
            }
            if ticket_id is not None and ticket_id not in owned_ids:
                raise HTTPException(status_code=403, detail="Cannot access audit logs of another citizen's ticket.")
            filtered = [r for r in all_rows if r["ticket_id"] in owned_ids]
        else:
            filtered = all_rows

        if ticket_id is not None:
            filtered = [r for r in filtered if r["ticket_id"] == ticket_id]
        filtered.sort(key=lambda r: -r["id"])
        return {"audit_logs": filtered[:limit], "chain_valid": chain_valid}


@app.get("/api/bootstrap")
async def get_bootstrap(
    lat: float = Query(default=12.9255, ge=-90.0, le=90.0),
    lng: float = Query(default=77.5186, ge=-180.0, le=180.0),
    current_user: dict[str, Any] = Depends(get_current_user),
):
    with get_connection() as conn:
        evaluate_ticket_escalations(conn)
        ticket_rows = conn.execute("SELECT * FROM civic_tickets ORDER BY id DESC").fetchall()
        dlp_rows = conn.execute("SELECT * FROM dlp_contracts").fetchall()
        audit_rows = [dict(r) for r in conn.execute("SELECT * FROM audit_logs ORDER BY id ASC").fetchall()]

    tickets = _filter_tickets_for_user(ticket_rows, current_user, lat, lng)
    chain_valid = verify_audit_chain(audit_rows)

    if current_user["role"] == "CITIZEN":
        owned_ids = {t["id"] for t in tickets}
        visible_logs = [r for r in audit_rows if r["ticket_id"] in owned_ids]
    else:
        visible_logs = audit_rows

    weather = await fetch_live_weather(lat, lng)

    return {
        "user": {
            "user_id": current_user["id"],
            "role": current_user["role"],
            "anonymous_alias": current_user["anonymous_alias"],
            "department": current_user["department"],
            "gba_corporation": current_user["gba_corporation"],
        },
        "tickets": tickets,
        "leaderboard": _compute_ward_leaderboard(tickets),
        "dlp_contracts": [dict(r) for r in dlp_rows],
        "audit_logs": sorted(visible_logs, key=lambda r: -r["id"])[:40],
        "chain_valid": chain_valid,
        "weather": weather,
    }


@app.get("/api/tickets/{ticket_id}")
async def get_ticket_detail(
    ticket_id: int,
    current_user: dict[str, Any] = Depends(get_current_user),
):
    with get_connection() as conn:
        evaluate_ticket_escalations(conn)
        row = conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Ticket not found.")
        if current_user["role"] == "CITIZEN" and row["reporter_user_id"] != current_user["id"]:
            raise HTTPException(status_code=403, detail="Access denied: you can only inspect your own reported tickets.")

        ticket = _enrich_ticket(row, strip_owner_id=True)
        only_uid = current_user["id"] if current_user["role"] == "CITIZEN" else None
        nearby = _find_nearby_tickets(
            conn,
            float(ticket["latitude"]),
            float(ticket["longitude"]),
            exclude_id=ticket_id,
            only_user_id=only_uid,
        )
        logs = [
            dict(r)
            for r in conn.execute("SELECT * FROM audit_logs WHERE ticket_id = ? ORDER BY id DESC", (ticket_id,)).fetchall()
        ]
    return {
        "ticket": ticket,
        "nearby_1km_tickets": nearby,
        "audit_logs": logs,
    }


@app.post("/api/tickets", status_code=201)
async def create_ticket(
    category: str = Form(..., min_length=2, max_length=80),
    description: str = Form(..., min_length=3, max_length=1200),
    latitude: float = Form(..., ge=-90.0, le=90.0),
    longitude: float = Form(..., ge=-180.0, le=180.0),
    capture_mode: str = Form(...),
    capture_nonce: str = Form(...),
    media: UploadFile = File(...),
    current_user: dict[str, Any] = Depends(require_citizen),
):
    if capture_mode not in {"LIVE_CAMERA", "LIVE_VIDEO"}:
        raise HTTPException(
            status_code=400,
            detail="Gallery uploads are prohibited. Only LIVE_CAMERA or LIVE_VIDEO captures are accepted.",
        )

    raw_bytes = await media.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded live capture payload is empty.")

    uploads_dir = get_uploads_dir()
    file_token = secrets.token_hex(6)

    try:
        jurisdiction = resolve_jurisdiction(latitude, longitude, category)
    except Exception as exc:
        logger.exception("resolve_jurisdiction fallback")
        jurisdiction = {
            "gba_corporation": "Greater Bengaluru Authority (GBA)",
            "ward_number": "",
            "ward_name": "Bengaluru Ward",
            "canonical_category": "Roads",
            "department": "GBA Engineering & Road Infrastructure",
            "agency_short_name": "GBA Roads",
            "helpline": "1533",
            "whatsapp": "9480685700",
            "portal": "https://nammabengaluru.org.in",
        }

    canonical_cat = jurisdiction.get("canonical_category") or "Roads"

    try:
        if capture_mode == "LIVE_CAMERA":
            exif_lat, exif_lng = extract_exif_gps(raw_bytes)
            drift_m = haversine_meters(exif_lat, exif_lng, latitude, longitude)
            if drift_m > EXIF_MAX_DISTANCE_METERS:
                raise HTTPException(status_code=400, detail=f"EXIF GPS mismatch ({drift_m:.1f}m > 30m limit).")

            relevance = verify_hazard_relevance_and_boxes(
                raw_bytes,
                submitted_category=category,
                canonical_category=canonical_cat,
                description=description,
            )
            if not relevance.get("relevant", True):
                raise HTTPException(
                    status_code=400,
                    detail=relevance.get("reason")
                    or "Selected civic issue not detected. Point your camera directly at the road hazard.",
                )

            # Zero-PII Gaussian blur (humans, bikes, vehicles, plates) + sharp hazard + #EF4444 boxes
            redacted_jpeg, redaction_stats = redact_image_pii_and_strip_metadata(
                raw_bytes,
                verified_lat=latitude,
                verified_lng=longitude,
                gemini_boxes=None,
                hazard_boxes=relevance.get("hazard_boxes"),
            )
            img_name = f"citizen_{file_token}.jpg"
            (uploads_dir / img_name).write_bytes(redacted_jpeg)
            media_type = "image"
            before_image_url = f"/media/{img_name}"
            media_url = before_image_url
            try:
                ai_triage = analyze_hazard_media(
                    redacted_jpeg,
                    submitted_category=category,
                    canonical_category=canonical_cat,
                    description=description,
                    ward_info=jurisdiction,
                    video_bytes=None,
                )
            except Exception as exc:
                logger.warning("Non-fatal AI triage fallback in create_ticket: %s", exc)
                ai_triage = analyze_hazard_media(
                    b"",
                    submitted_category=category,
                    canonical_category=canonical_cat,
                    description=description,
                    ward_info=jurisdiction,
                    video_bytes=None,
                )
        else:
            exif_lat, exif_lng = round(latitude, 6), round(longitude, 6)
            keyframe_jpg = extract_video_keyframe_jpeg(raw_bytes)
            relevance = verify_hazard_relevance_and_boxes(
                keyframe_jpg,
                submitted_category=category,
                canonical_category=canonical_cat,
                description=description,
                video_bytes=raw_bytes,
            )
            if not relevance.get("relevant", True):
                raise HTTPException(
                    status_code=400,
                    detail=relevance.get("reason")
                    or "Selected civic issue not detected. Point your camera directly at the road hazard.",
                )

            redacted_jpeg, redacted_video_bytes, redaction_stats = redact_video_in_temp_and_extract_frame(
                raw_bytes,
                verified_lat=latitude,
                verified_lng=longitude,
                gemini_box_detector=None,
                hazard_boxes=relevance.get("hazard_boxes"),
            )
            preview_name = f"citizen_{file_token}_frame.jpg"
            (uploads_dir / preview_name).write_bytes(redacted_jpeg)
            before_image_url = f"/media/{preview_name}"
            if redacted_video_bytes:
                vid_ext = redaction_stats.get("video_ext") or ".webm"
                vid_name = f"citizen_{file_token}{vid_ext}"
                (uploads_dir / vid_name).write_bytes(redacted_video_bytes)
                media_url = f"/media/{vid_name}"
            else:
                media_url = before_image_url
            media_type = "video"
            try:
                ai_triage = analyze_hazard_media(
                    redacted_jpeg,
                    submitted_category=category,
                    canonical_category=canonical_cat,
                    description=description,
                    ward_info=jurisdiction,
                    video_bytes=redacted_video_bytes,
                )
            except Exception as exc:
                logger.warning("Non-fatal AI video triage fallback in create_ticket: %s", exc)
                ai_triage = analyze_hazard_media(
                    b"",
                    submitted_category=category,
                    canonical_category=canonical_cat,
                    description=description,
                    ward_info=jurisdiction,
                    video_bytes=None,
                )
        if not before_image_url:
            raise HTTPException(status_code=500, detail="Media persistence check failed: before_image_url missing.")
    except HTTPException:
        raise
    except ValueError as exc:
        logger.warning("Media redaction validation error: %s", exc)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Unexpected error during live media processing")
        raise HTTPException(status_code=400, detail=f"Failed to process live capture media: {exc}") from exc

    verified_cat = ai_triage["verified_category"]
    try:
        jurisdiction = resolve_jurisdiction(latitude, longitude, verified_cat)
    except Exception:
        pass

    now = _utc_now()
    weather, landmark_ctx = await asyncio.gather(
        fetch_live_weather(latitude, longitude),
        fetch_nominatim_context(latitude, longitude),
    )
    reporter_alias = current_user["anonymous_alias"]
    reporter_user_id = current_user["id"]

    faces_cnt = int(redaction_stats.get("faces_blurred_count", 0))
    plates_cnt = int(redaction_stats.get("plates_blurred_count", 0))

    with get_connection() as conn:
        _consume_capture_nonce(conn, capture_nonce, expected_role="CITIZEN")

        # 30m Category-Aware Semantic + Spatial Merge & Citizen ID Voting Poll
        active_rows = conn.execute(
            "SELECT * FROM civic_tickets WHERE status IN ('OPEN', 'UNDER_CONSTRUCTION', 'ESCALATED', 'REOPENED_VETO')"
        ).fetchall()
        for existing in active_rows:
            if existing["category"] == verified_cat:
                dist = haversine_meters(latitude, longitude, float(existing["latitude"]), float(existing["longitude"]))
                if dist <= DEDUP_RADIUS_METERS:
                    new_count = int(existing["report_count"]) + 1
                    boosted_sev = min(
                        10.0,
                        round(max(float(existing["severity_score"]), ai_triage["severity_score"]) + 0.5, 1),
                    )
                    cur_urg = str(existing["urgency"] or "High")
                    new_urg = "Critical" if (new_count >= 2 or cur_urg in {"High", "Critical"}) else "High"

                    try:
                        ev_list = json.loads(existing["evidence_photos"] or "[]")
                        if not isinstance(ev_list, list):
                            ev_list = []
                    except Exception:
                        ev_list = []
                    base_ev = existing["before_image_url"] or existing["before_photo_url"] or ""
                    if base_ev and base_ev not in ev_list:
                        ev_list.append(base_ev)
                    if before_image_url and before_image_url not in ev_list:
                        ev_list.append(before_image_url)

                    try:
                        corr_list = json.loads(existing["corroborating_media_json"] or "[]")
                        if not isinstance(corr_list, list):
                            corr_list = []
                    except Exception:
                        corr_list = []
                    if base_ev and base_ev not in corr_list:
                        corr_list.append(base_ev)
                    new_media_entry = media_url or before_image_url
                    if new_media_entry and new_media_entry not in corr_list:
                        corr_list.append(new_media_entry)

                    try:
                        voters = json.loads(existing["voter_ids_json"] or "[]")
                        if not isinstance(voters, list):
                            voters = []
                    except Exception:
                        voters = []
                    if not voters and existing["reporter_alias"]:
                        voters = [{"citizen_id": existing["reporter_alias"], "voted_at": existing["created_at"]}]
                    already_voted = any(
                        isinstance(v, dict) and v.get("citizen_id") == reporter_alias for v in voters
                    )
                    if not already_voted:
                        voters.append({"citizen_id": reporter_alias, "voted_at": _iso(now)})

                    old_votes = int(existing["vote_count"] or max(1, len(voters) - (0 if already_voted else 1)))
                    new_votes = max(old_votes if already_voted else old_votes + 1, len(voters))

                    new_sla = existing["sla_deadline"]
                    cur_level = int(existing["escalation_level"] or 1)
                    cur_reason = str(existing["escalation_reason"] or "")
                    new_frozen = int(existing["payment_frozen"] or 0)

                    if new_votes > 5:
                        new_urg = "Critical"
                        if old_votes <= 5 and existing["status"] == "OPEN":
                            sla_dt = _parse_iso(existing["sla_deadline"])
                            if sla_dt and sla_dt > now:
                                new_sla = _iso(now + (sla_dt - now) * 0.70)
                        if cur_level < 3:
                            cur_level = 3
                            cur_reason = "🔴 Vote Count >5 Red Flag -> Zonal Joint Commissioner (Payout Frozen)"
                        new_frozen = 1

                    conn.execute(
                        """
                        UPDATE civic_tickets
                        SET report_count = ?,
                            severity_score = ?,
                            urgency = ?,
                            sla_deadline = ?,
                            evidence_photos = ?,
                            corroborating_media_json = ?,
                            voter_ids_json = ?,
                            vote_count = ?,
                            escalation_level = ?,
                            escalation_reason = ?,
                            payment_frozen = ?
                        WHERE id = ?
                        """,
                        (
                            new_count,
                            boosted_sev,
                            new_urg,
                            new_sla,
                            json.dumps(ev_list, ensure_ascii=False),
                            json.dumps(corr_list, ensure_ascii=False),
                            json.dumps(voters, ensure_ascii=False),
                            new_votes,
                            cur_level,
                            cur_reason,
                            new_frozen,
                            existing["id"],
                        ),
                    )
                    audit_entry = append_audit_log(
                        conn,
                        existing["id"],
                        existing["ticket_code"],
                        "DEDUPLICATED_CLUSTER_REPORT",
                        reporter_alias,
                        {
                            "distance_m": round(dist, 1),
                            "new_report_count": new_count,
                            "vote_count": new_votes,
                            "high_priority_red": new_votes > 5,
                            "escalated_urgency": new_urg,
                            "appended_evidence_url": before_image_url,
                            "sla_deadline": new_sla,
                            "faces_blurred_count": faces_cnt,
                            "plates_blurred_count": plates_cnt,
                        },
                    )
                    merged_ticket = _enrich_ticket(
                        conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (existing["id"],)).fetchone(),
                        strip_owner_id=True,
                    )
                    return {
                        "merged": True,
                        "deduplicated": True,
                        "ticket": merged_ticket,
                        "before_image_url": before_image_url,
                        "faces_blurred_count": faces_cnt,
                        "plates_blurred_count": plates_cnt,
                        "privacy_verified": True,
                        "audit_log": audit_entry,
                        "redaction": redaction_stats,
                        "message": "Merged with existing nearby hazard & recorded your Citizen ID vote!",
                    }

        cutoff = now - timedelta(days=CHRONIC_REWORK_DAYS)
        closed_rows = conn.execute(
            "SELECT * FROM civic_tickets WHERE status IN ('PROVISIONAL_FIX', 'SOLVED')"
        ).fetchall()
        chronic_flag = 0
        for c_row in closed_rows:
            closed_ts = _parse_iso(c_row["resolved_at"] or c_row["provisional_at"])
            if closed_ts and closed_ts >= cutoff:
                if haversine_meters(latitude, longitude, float(c_row["latitude"]), float(c_row["longitude"])) <= CHRONIC_REWORK_RADIUS_METERS:
                    chronic_flag = 1
                    break

        urgency, base_sla_hours = CATEGORY_SLA_HOURS.get(verified_cat, ("High", 12))
        sla_hours = max(2.0, base_sla_hours / 2.0) if chronic_flag else float(base_sla_hours)
        sla_deadline = _iso(now + timedelta(hours=sla_hours))

        dlp_rows = conn.execute("SELECT * FROM dlp_contracts").fetchall()
        dlp_contract_id = ""
        dlp_contractor_name = ""
        under_warranty = 0
        for dlp in dlp_rows:
            if haversine_meters(latitude, longitude, float(dlp["center_lat"]), float(dlp["center_lng"])) <= float(dlp["radius_meters"]):
                dlp_contract_id = dlp["contract_code"]
                dlp_contractor_name = dlp["contractor_name"]
                under_warranty = 1
                break

        next_num = (conn.execute("SELECT COALESCE(MAX(id), 0) FROM civic_tickets").fetchone()[0] or 0) + 1001
        ticket_code = f"CP-{next_num}"

        nearby_all_1km = _find_nearby_tickets(conn, latitude, longitude)
        temp_ticket = {
            "ticket_code": ticket_code,
            "category": verified_cat,
            "sub_category": category,
            "description": description,
            "severity_score": ai_triage["severity_score"],
            "ward_name": jurisdiction.get("ward_name") or "Bengaluru Ward",
            "ward_number": str(jurisdiction.get("ward_number") or ""),
            "gba_corporation": jurisdiction.get("gba_corporation") or "",
            "department": jurisdiction.get("department") or "",
            "agency_short_name": jurisdiction.get("agency_short_name") or "",
            "latitude": round(latitude, 6),
            "longitude": round(longitude, 6),
            "under_contractor_warranty": under_warranty,
            "dlp_contract_id": dlp_contract_id,
            "dlp_contractor_name": dlp_contractor_name,
        }
        corridor = analyze_corridor_1km(temp_ticket, nearby_all_1km, landmark_ctx, weather)
        notices = draft_statutory_notices(temp_ticket)

        area_name = resolve_area_name(latitude, longitude, jurisdiction.get("ward_name"))
        initial_voters = [{"citizen_id": reporter_alias, "voted_at": _iso(now)}]
        initial_media = [before_image_url] if before_image_url else []
        init_esc_level = 3 if chronic_flag else 1
        init_esc_reason = "Chronic Rework Defect -> Zonal Joint Commissioner" if chronic_flag else ""
        init_frozen = 1 if chronic_flag else 0

        cur = conn.execute(
            """
            INSERT INTO civic_tickets (
                ticket_code, reporter_user_id, reporter_alias, category, sub_category, description,
                media_type, media_url, before_photo_url, before_image_url, after_media_url, resolution_note,
                faces_blurred_count, plates_blurred_count, privacy_verified, evidence_photos,
                area_name, vote_count, voter_ids_json, corroborating_media_json,
                escalation_level, escalation_reason, payment_frozen,
                latitude, longitude, gba_corporation, ward_number, ward_name,
                department, agency_short_name, helpline, whatsapp, portal,
                severity_score, urgency, status, report_count, sla_deadline,
                chronic_rework_flag, dlp_contract_id, dlp_contractor_name, under_contractor_warranty,
                ppe_alert_en, ppe_alert_kn, ppe_required_items, ppe_confirmed_by_crew, ppe_confirmed_at,
                corridor_score, corridor_summary, fix_sequence_json,
                capture_mode, capture_nonce, exif_verified, exif_lat, exif_lng,
                after_exif_verified, landmark_verified,
                ipgrs_draft, rti_notice, dlp_notice,
                created_at, started_work_at, provisional_at, resolved_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', ?, ?, 1, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', 1, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, ?, ?, ?, ?, 1, ?, ?, 0, 0, '', '', ?, ?, NULL, NULL, NULL)
            """,
            (
                ticket_code,
                reporter_user_id,
                reporter_alias,
                verified_cat,
                category.strip(),
                description.strip(),
                media_type,
                media_url,
                before_image_url,
                before_image_url,
                faces_cnt,
                plates_cnt,
                json.dumps(initial_media, ensure_ascii=False),
                area_name,
                json.dumps(initial_voters, ensure_ascii=False),
                json.dumps(initial_media, ensure_ascii=False),
                init_esc_level,
                init_esc_reason,
                init_frozen,
                round(latitude, 6),
                round(longitude, 6),
                jurisdiction.get("gba_corporation") or "Greater Bengaluru Authority",
                str(jurisdiction.get("ward_number") or ""),
                jurisdiction.get("ward_name") or "Bengaluru Ward",
                jurisdiction.get("department") or "GBA",
                jurisdiction.get("agency_short_name") or "GBA",
                jurisdiction.get("circle_helpline") or jurisdiction.get("helpline") or "1533",
                jurisdiction.get("whatsapp") or "",
                jurisdiction.get("portal") or jurisdiction.get("official_directory") or "",
                ai_triage["severity_score"],
                urgency,
                sla_deadline,
                chronic_flag,
                dlp_contract_id,
                dlp_contractor_name,
                under_warranty,
                ai_triage["ppe_alert_en"],
                ai_triage["ppe_alert_kn"],
                json.dumps(ai_triage["ppe_required_items"], ensure_ascii=False),
                corridor["corridor_score"],
                corridor["corridor_summary"],
                json.dumps(corridor["fix_sequence"], ensure_ascii=False),
                capture_mode,
                capture_nonce,
                exif_lat,
                exif_lng,
                notices["dlp_notice"],
                _iso(now),
            ),
        )
        ticket_id = cur.lastrowid

        audit_entry = append_audit_log(
            conn,
            ticket_id,
            ticket_code,
            "EXIF_GPS_VERIFIED",
            reporter_alias,
            {
                "capture_mode": capture_mode,
                "media_type": media_type,
                "exif_lat": exif_lat,
                "exif_lng": exif_lng,
                "faces_blurred_count": faces_cnt,
                "plates_blurred_count": plates_cnt,
                "privacy_verified": True,
                "ward": jurisdiction.get("ward_name"),
                "corridor_score": corridor["corridor_score"],
            },
        )

        created_ticket = _enrich_ticket(
            conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone(),
            strip_owner_id=True,
        )

    return {
        "deduplicated": False,
        "ticket": created_ticket,
        "before_image_url": created_ticket["before_image_url"],
        "faces_blurred_count": faces_cnt,
        "plates_blurred_count": plates_cnt,
        "privacy_verified": True,
        "audit_log": audit_entry,
        "redaction": redaction_stats,
        "message": f"Ticket {ticket_code} submitted anonymously as {reporter_alias} & routed to {created_ticket['agency_short_name']}!",
    }


@app.post("/api/tickets/{ticket_id}/vote")
def vote_on_nearby_hazard(
    ticket_id: int,
    current_user: dict[str, Any] = Depends(require_citizen),
):
    """Allow citizens within 1 km to endorse/upvote an active nearby hazard with their Citizen ID."""
    now = _utc_now()
    citizen_id = current_user["anonymous_alias"]
    with get_connection() as conn:
        existing = conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Ticket not found.")
        if existing["status"] in {"SOLVED", "RESOLVED"}:
            raise HTTPException(status_code=400, detail="Cannot upvote an already solved hazard.")

        try:
            voters = json.loads(existing["voter_ids_json"] or "[]")
            if not isinstance(voters, list):
                voters = []
        except Exception:
            voters = []
        if not voters and existing["reporter_alias"]:
            voters = [{"citizen_id": existing["reporter_alias"], "voted_at": existing["created_at"]}]

        if any(isinstance(v, dict) and v.get("citizen_id") == citizen_id for v in voters):
            raise HTTPException(status_code=400, detail="Your Citizen ID has already voted on this hazard.")

        voters.append({"citizen_id": citizen_id, "voted_at": _iso(now)})
        old_votes = int(existing["vote_count"] or len(voters) - 1)
        new_votes = max(old_votes + 1, len(voters))

        new_urg = str(existing["urgency"] or "High")
        new_sla = existing["sla_deadline"]
        cur_level = int(existing["escalation_level"] or 1)
        cur_reason = str(existing["escalation_reason"] or "")
        new_frozen = int(existing["payment_frozen"] or 0)

        if new_votes > 5:
            new_urg = "Critical"
            if old_votes <= 5 and existing["status"] == "OPEN":
                sla_dt = _parse_iso(existing["sla_deadline"])
                if sla_dt and sla_dt > now:
                    new_sla = _iso(now + (sla_dt - now) * 0.70)
            if cur_level < 3:
                cur_level = 3
                cur_reason = "🔴 Vote Count >5 Red Flag -> Zonal Joint Commissioner (Payout Frozen)"
            new_frozen = 1

        conn.execute(
            """
            UPDATE civic_tickets
            SET voter_ids_json = ?,
                vote_count = ?,
                urgency = ?,
                sla_deadline = ?,
                escalation_level = ?,
                escalation_reason = ?,
                payment_frozen = ?
            WHERE id = ?
            """,
            (
                json.dumps(voters, ensure_ascii=False),
                new_votes,
                new_urg,
                new_sla,
                cur_level,
                cur_reason,
                new_frozen,
                ticket_id,
            ),
        )
        audit_entry = append_audit_log(
            conn,
            ticket_id,
            existing["ticket_code"],
            "CITIZEN_HAZARD_VOTE",
            citizen_id,
            {
                "vote_count": new_votes,
                "high_priority_red": new_votes > 5,
                "escalation_level": cur_level,
                "payment_frozen": bool(new_frozen),
            },
        )
        updated = _enrich_ticket(conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone())

    return {
        "voted": True,
        "ticket": updated,
        "audit_log": audit_entry,
        "message": f"Vote recorded as {citizen_id} ({updated['vote_count']} total citizen votes).",
    }


@app.post("/api/tickets/{ticket_id}/simulate-escalation")
def simulate_tier_escalation(
    ticket_id: int,
    current_user: dict[str, Any] = Depends(require_authority),
):
    """Stage-demo control: immediately promote a ticket along Tiers 1 -> 2 -> 3 -> 4 with SHA-256 logging."""
    tier_labels = {
        2: "Stage SLA ≥75% Fast-Forward -> Tier 2 Sub-Division AEE",
        3: "Stage SLA 100% Fast-Forward -> Tier 3 Zonal Joint Commissioner (Payout Frozen)",
        4: "Stage SLA 200% Double-Breach -> Tier 4 GBA Chief Commissioner",
    }
    with get_connection() as conn:
        existing = conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Ticket not found.")
        cur_level = int(existing["escalation_level"] or 1)
        next_level = min(4, cur_level + 1)
        if next_level == cur_level:
            updated = _enrich_ticket(existing)
            return {
                "ticket": updated,
                "message": f"{updated['ticket_code']} is already at Tier 4 (GBA Chief Commissioner).",
            }

        reason = tier_labels.get(next_level, f"Stage Fast-Forward -> Tier {next_level}")
        new_status = "ESCALATED" if next_level >= 3 and existing["status"] in {"OPEN", "UNDER_CONSTRUCTION"} else existing["status"]
        new_frozen = 1 if (int(existing["payment_frozen"] or 0) == 1 or next_level >= 3) else 0
        ipgrs = existing["ipgrs_draft"] or ""
        rti = existing["rti_notice"] or ""
        if new_status == "ESCALATED" and (not ipgrs or not rti):
            notices = draft_statutory_notices(dict(existing))
            ipgrs = notices["ipgrs_draft"]
            rti = notices["rti_notice"]

        conn.execute(
            """
            UPDATE civic_tickets
            SET escalation_level = ?,
                escalation_reason = ?,
                status = ?,
                payment_frozen = ?,
                ipgrs_draft = ?,
                rti_notice = ?
            WHERE id = ?
            """,
            (next_level, reason, new_status, new_frozen, ipgrs, rti, ticket_id),
        )
        audit_entry = append_audit_log(
            conn,
            ticket_id,
            existing["ticket_code"],
            f"STAGE_ESCALATED_TIER_{next_level}",
            current_user["anonymous_alias"],
            {
                "from_tier": cur_level,
                "to_tier": next_level,
                "reason": reason,
                "payment_frozen": bool(new_frozen),
            },
        )
        updated = _enrich_ticket(conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone())

    return {
        "ticket": updated,
        "audit_log": audit_entry,
        "message": f"{updated['ticket_code']} escalated to Tier {next_level}!" + (" Contractor payout frozen." if new_frozen else ""),
    }


@app.post("/api/tickets/{ticket_id}/aee-warning")
def issue_aee_warning(
    ticket_id: int,
    current_user: dict[str, Any] = Depends(require_authority_tier(2)),
):
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Ticket not found.")
        new_lvl = max(int(row["escalation_level"] or 1), 2)
        conn.execute(
            "UPDATE civic_tickets SET aee_warning_issued = 1, escalation_level = ? WHERE id = ?",
            (new_lvl, ticket_id),
        )
        audit_entry = append_audit_log(
            conn,
            ticket_id,
            row["ticket_code"],
            "TIER2_AEE_BACKUP_DISPATCH_WARNING",
            current_user["anonymous_alias"],
            {"authority_tier": current_user.get("authority_tier")},
        )
        updated = _enrich_ticket(conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone())
    return {"ticket": updated, "audit_log": audit_entry, "message": f"Backup crew dispatched & AEE Warning issued on {updated['ticket_code']}."}


@app.post("/api/tickets/{ticket_id}/zonal-show-cause")
def issue_zonal_show_cause(
    ticket_id: int,
    current_user: dict[str, Any] = Depends(require_authority_tier(3)),
):
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Ticket not found.")
        new_lvl = max(int(row["escalation_level"] or 1), 3)
        conn.execute(
            "UPDATE civic_tickets SET zonal_show_cause_issued = 1, payment_frozen = 1, escalation_level = ? WHERE id = ?",
            (new_lvl, ticket_id),
        )
        audit_entry = append_audit_log(
            conn,
            ticket_id,
            row["ticket_code"],
            "TIER3_ZONAL_SHOW_CAUSE_PAYOUT_FROZEN",
            current_user["anonymous_alias"],
            {"authority_tier": current_user.get("authority_tier"), "payment_frozen": True},
        )
        updated = _enrich_ticket(conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone())
    return {"ticket": updated, "audit_log": audit_entry, "message": f"Zonal Show-Cause Order issued & Contractor Payout Frozen on {updated['ticket_code']}."}


@app.post("/api/tickets/{ticket_id}/blacklist-contractor")
def blacklist_contractor_action(
    ticket_id: int,
    current_user: dict[str, Any] = Depends(require_authority_tier(4)),
):
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Ticket not found.")
        new_lvl = max(int(row["escalation_level"] or 1), 4)
        conn.execute(
            "UPDATE civic_tickets SET contractor_blacklist_flagged = 1, payment_frozen = 1, escalation_level = ? WHERE id = ?",
            (new_lvl, ticket_id),
        )
        audit_entry = append_audit_log(
            conn,
            ticket_id,
            row["ticket_code"],
            "TIER4_CHIEF_COMMISSIONER_BLACKLIST_FLAG",
            current_user["anonymous_alias"],
            {"authority_tier": current_user.get("authority_tier"), "contractor": row["dlp_contractor_name"] or "Assigned Vendor"},
        )
        updated = _enrich_ticket(conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone())
    return {"ticket": updated, "audit_log": audit_entry, "message": f"Contractor flagged for GBA City-Wide Blacklist on {updated['ticket_code']}."}


@app.post("/api/tickets/{ticket_id}/confirm-ppe")
def confirm_ppe_safety(
    ticket_id: int,
    current_user: dict[str, Any] = Depends(require_authority_tier(1)),
):
    now = _iso(_utc_now())
    with get_connection() as conn:
        evaluate_ticket_escalations(conn)
        row = conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Ticket not found.")
        conn.execute(
            "UPDATE civic_tickets SET ppe_confirmed_by_crew = 1, ppe_confirmed_at = ? WHERE id = ?",
            (now, ticket_id),
        )
        audit_entry = append_audit_log(
            conn,
            ticket_id,
            row["ticket_code"],
            "PPE_SAFETY_CONFIRMED",
            current_user["anonymous_alias"],
            {"department": current_user.get("department"), "ppe_confirmed_at": now},
        )
        updated = _enrich_ticket(conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone())
    return {"ticket": updated, "audit_log": audit_entry, "message": "Frontline worker PPE safety confirmed."}


@app.post("/api/tickets/{ticket_id}/start-work")
def mark_under_construction(
    ticket_id: int,
    current_user: dict[str, Any] = Depends(require_authority_tier(1)),
):
    now = _iso(_utc_now())
    with get_connection() as conn:
        evaluate_ticket_escalations(conn)
        row = conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Ticket not found.")
        if not row["ppe_confirmed_by_crew"]:
            raise HTTPException(
                status_code=400,
                detail="Field Worker Live-Hazard PPE Gate: crew must confirm hazard read & PPE equipped first.",
            )
        conn.execute(
            "UPDATE civic_tickets SET status = 'UNDER_CONSTRUCTION', started_work_at = ? WHERE id = ?",
            (now, ticket_id),
        )
        audit_entry = append_audit_log(
            conn,
            ticket_id,
            row["ticket_code"],
            "WORK_STARTED_UNDER_CONSTRUCTION",
            current_user["anonymous_alias"],
            {"department": current_user.get("department"), "started_work_at": now},
        )
        updated = _enrich_ticket(conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone())
    return {"ticket": updated, "audit_log": audit_entry, "message": f"{updated['ticket_code']} marked UNDER_CONSTRUCTION."}


@app.post("/api/tickets/{ticket_id}/resolve")
async def resolve_ticket(
    ticket_id: int,
    latitude: float = Form(..., ge=-90.0, le=90.0),
    longitude: float = Form(..., ge=-180.0, le=180.0),
    capture_mode: str = Form(...),
    capture_nonce: str = Form(...),
    media: UploadFile = File(...),
    resolution_note: str = Form(default=""),
    purge_media: bool = Form(default=False),
    current_user: dict[str, Any] = Depends(require_authority),
):
    if capture_mode not in {"LIVE_CAMERA", "LIVE_VIDEO"}:
        raise HTTPException(status_code=400, detail="Only LIVE_CAMERA or LIVE_VIDEO closure proof accepted.")

    raw_bytes = await media.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded closure proof is empty.")

    with get_connection() as conn:
        existing = conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Ticket not found.")
        if not existing["ppe_confirmed_by_crew"]:
            raise HTTPException(
                status_code=400,
                detail="Confirm Field Worker PPE Safety Briefing before submitting closure proof.",
            )

        _consume_capture_nonce(conn, capture_nonce, expected_role="OFFICER")

        uploads_dir = get_uploads_dir()
        file_token = secrets.token_hex(6)
        try:
            if capture_mode == "LIVE_CAMERA":
                exif_lat, exif_lng = extract_exif_gps(raw_bytes)
                exif_drift = haversine_meters(exif_lat, exif_lng, latitude, longitude)
                if exif_drift > EXIF_MAX_DISTANCE_METERS:
                    raise HTTPException(status_code=400, detail=f"Closure EXIF GPS drift {exif_drift:.1f}m exceeds 30m.")
                redacted_after, redaction_stats = redact_image_pii_and_strip_metadata(
                    raw_bytes,
                    verified_lat=latitude,
                    verified_lng=longitude,
                    gemini_boxes=None,
                )
                after_name = f"closure_{file_token}.jpg"
                (uploads_dir / after_name).write_bytes(redacted_after)
                after_url = f"/media/{after_name}"
            else:
                redacted_after, _, redaction_stats = redact_video_in_temp_and_extract_frame(
                    raw_bytes,
                    verified_lat=latitude,
                    verified_lng=longitude,
                    gemini_box_detector=None,
                )
                after_name = f"closure_{file_token}_frame.jpg"
                (uploads_dir / after_name).write_bytes(redacted_after)
                after_url = f"/media/{after_name}"
        except HTTPException:
            raise
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Closure proof processing error")
            raise HTTPException(status_code=400, detail=f"Invalid closure media: {exc}") from exc

        incident_dist = haversine_meters(latitude, longitude, float(existing["latitude"]), float(existing["longitude"]))
        if incident_dist > EXIF_MAX_DISTANCE_METERS:
            raise HTTPException(
                status_code=400,
                detail=f"Officer is {incident_dist:.1f}m away from incident pin (30m geofence enforced).",
            )

        before_bytes = None
        before_ref = existing["before_image_url"] or existing["before_photo_url"]
        if before_ref:
            rel_name = Path(before_ref).name
            candidate = uploads_dir / rel_name
            if candidate.exists():
                before_bytes = candidate.read_bytes()
        landmark_check = verify_closure_landmarks(before_bytes, redacted_after, existing["description"])
        if not landmark_check["verified"]:
            raise HTTPException(status_code=400, detail=f"Closure landmark mismatch: {landmark_check['reason']}")

        now_iso = _iso(_utc_now())
        note = resolution_note.strip() or "Verified live geo-tagged closure proof submitted; 72h Citizen Probation started."
        conn.execute(
            """
            UPDATE civic_tickets
            SET status = 'PROVISIONAL_FIX',
                after_media_url = ?,
                resolution_note = ?,
                after_exif_verified = 1,
                landmark_verified = 1,
                provisional_at = ?
            WHERE id = ?
            """,
            (after_url, note, now_iso, ticket_id),
        )

        audit_entry = append_audit_log(
            conn,
            ticket_id,
            existing["ticket_code"],
            "EXIF_GPS_VERIFIED",
            current_user["anonymous_alias"],
            {
                "action": "PROVISIONAL_FIX",
                "department": current_user.get("department"),
                "distance_to_incident_m": round(incident_dist, 2),
                "landmark_reason": landmark_check["reason"],
                "redaction": redaction_stats,
            },
        )
        if purge_media:
            refreshed_row = conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone()
            deleted_files = _delete_ticket_media_files(refreshed_row)
            conn.execute(
                """
                UPDATE civic_tickets
                SET media_url = '', before_photo_url = '', before_image_url = '', after_media_url = '', media_purged = 1
                WHERE id = ?
                """,
                (ticket_id,),
            )
            audit_entry = append_audit_log(
                conn,
                ticket_id,
                existing["ticket_code"],
                "MEDIA_DELETED_FOR_PRIVACY",
                current_user["anonymous_alias"],
                {
                    "role": current_user["role"],
                    "ticket_status": "PROVISIONAL_FIX",
                    "deleted_files": deleted_files,
                    "sha256_audit_preserved": True,
                },
            )
        updated = _enrich_ticket(conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone())

    return {
        "ticket": updated,
        "audit_log": audit_entry,
        "message": f"Ticket {updated['ticket_code']} moved to PROVISIONAL_FIX (72-Hour Citizen Probation)."
        + (" Media permanently purged for privacy." if purge_media else ""),
    }


@app.post("/api/tickets/{ticket_id}/reopen")
@app.patch("/api/tickets/{ticket_id}/reopen")
def reopen_provisional_ticket(
    ticket_id: int,
    payload: Optional[TicketReopenPayload] = Body(default=None),
    current_user: dict[str, Any] = Depends(require_citizen),
):
    now = _utc_now()
    new_sla = _iso(now + timedelta(hours=4))
    with get_connection() as conn:
        existing = conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Ticket not found.")
        if existing["reporter_user_id"] != current_user["id"]:
            raise HTTPException(status_code=403, detail="Only the reporting citizen can trigger the 72h warranty veto.")
        if existing["status"] not in {"PROVISIONAL_FIX", "SOLVED"}:
            raise HTTPException(status_code=400, detail="Only PROVISIONAL_FIX tickets can be vetoed.")

        reason = payload.reason.strip() if payload and payload.reason else "Citizen veto during 72h probation"
        notices = draft_statutory_notices(dict(existing))
        new_lvl = max(int(existing["escalation_level"] or 1) if "escalation_level" in existing.keys() else 1, 2)
        conn.execute(
            """
            UPDATE civic_tickets
            SET status = 'ESCALATED',
                chronic_rework_flag = 1,
                escalation_level = ?,
                escalation_reason = 'Citizen 72h Probation Veto -> Escalated to Sub-Division AEE',
                sla_deadline = ?,
                ipgrs_draft = ?,
                rti_notice = ?,
                provisional_at = NULL
            WHERE id = ?
            """,
            (new_lvl, new_sla, notices["ipgrs_draft"], notices["rti_notice"], ticket_id),
        )
        audit_entry = append_audit_log(
            conn,
            ticket_id,
            existing["ticket_code"],
            "CITIZEN_72H_VETO_ESCALATED",
            current_user["anonymous_alias"],
            {"reason": reason},
        )
        updated = _enrich_ticket(conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone())
    return {
        "ticket": updated,
        "audit_log": audit_entry,
        "message": f"72h Citizen Veto triggered! {updated['ticket_code']} escalated with IPGRS & Section 6 RTI draft.",
    }


@app.post("/api/tickets/{ticket_id}/finalize")
def finalize_provisional_ticket(
    ticket_id: int,
    payload: Optional[TicketFinalizePayload] = Body(default=None),
    current_user: dict[str, Any] = Depends(require_authority),
):
    now_iso = _iso(_utc_now())
    purge_now = bool(payload and payload.purge_media)
    with get_connection() as conn:
        existing = conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Ticket not found.")
        conn.execute(
            "UPDATE civic_tickets SET status = 'SOLVED', resolved_at = ? WHERE id = ?",
            (now_iso, ticket_id),
        )
        audit_entry = append_audit_log(
            conn,
            ticket_id,
            existing["ticket_code"],
            "PROBATION_COMPLETED_SOLVED",
            current_user["anonymous_alias"],
            {"resolved_at": now_iso},
        )
        if purge_now:
            deleted_files = _delete_ticket_media_files(existing)
            conn.execute(
                """
                UPDATE civic_tickets
                SET media_url = '', before_photo_url = '', before_image_url = '', after_media_url = '', media_purged = 1
                WHERE id = ?
                """,
                (ticket_id,),
            )
            audit_entry = append_audit_log(
                conn,
                ticket_id,
                existing["ticket_code"],
                "MEDIA_DELETED_FOR_PRIVACY",
                current_user["anonymous_alias"],
                {
                    "role": current_user["role"],
                    "ticket_status": "SOLVED",
                    "deleted_files": deleted_files,
                    "sha256_audit_preserved": True,
                },
            )
        updated = _enrich_ticket(conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone())
    return {
        "ticket": updated,
        "audit_log": audit_entry,
        "message": f"{updated['ticket_code']} verified SOLVED." + (" Media permanently purged for privacy." if purge_now else ""),
    }


@app.put("/api/tickets/{ticket_id}/media")
async def replace_ticket_media(
    ticket_id: int,
    latitude: float = Form(..., ge=-90.0, le=90.0),
    longitude: float = Form(..., ge=-180.0, le=180.0),
    capture_mode: str = Form(...),
    capture_nonce: str = Form(...),
    media: UploadFile = File(...),
    current_user: dict[str, Any] = Depends(require_citizen),
):
    if capture_mode not in {"LIVE_CAMERA", "LIVE_VIDEO"}:
        raise HTTPException(status_code=400, detail="Only LIVE_CAMERA or LIVE_VIDEO replacement media accepted.")

    raw_bytes = await media.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Replacement capture file is empty.")

    with get_connection() as conn:
        existing = conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Ticket not found.")
        if existing["reporter_user_id"] != current_user["id"]:
            raise HTTPException(status_code=403, detail="Only the creating citizen can retake & replace ticket media.")
        if existing["status"] in {"PROVISIONAL_FIX", "SOLVED"}:
            raise HTTPException(status_code=400, detail="Cannot replace submission photo after closure proof is filed.")

        _consume_capture_nonce(conn, capture_nonce, expected_role="CITIZEN")

        uploads_dir = get_uploads_dir()
        file_token = secrets.token_hex(6)
        ward_info = {
            "ward_name": existing["ward_name"],
            "gba_corporation": existing["gba_corporation"],
        }
        try:
            if capture_mode == "LIVE_CAMERA":
                exif_lat, exif_lng = extract_exif_gps(raw_bytes)
                drift_m = haversine_meters(exif_lat, exif_lng, latitude, longitude)
                if drift_m > EXIF_MAX_DISTANCE_METERS:
                    raise HTTPException(status_code=400, detail=f"EXIF GPS mismatch ({drift_m:.1f}m > 30m limit).")
                relevance = verify_hazard_relevance_and_boxes(
                    raw_bytes,
                    submitted_category=existing["sub_category"] or existing["category"],
                    canonical_category=existing["category"],
                    description=existing["description"],
                )
                if not relevance.get("relevant", True):
                    raise HTTPException(
                        status_code=400,
                        detail=relevance.get("reason")
                        or "Selected civic issue not detected. Point your camera directly at the road hazard.",
                    )
                redacted_jpeg, redaction_stats = redact_image_pii_and_strip_metadata(
                    raw_bytes,
                    verified_lat=latitude,
                    verified_lng=longitude,
                    gemini_boxes=None,
                    hazard_boxes=relevance.get("hazard_boxes"),
                )
                img_name = f"citizen_{file_token}.jpg"
                (uploads_dir / img_name).write_bytes(redacted_jpeg)
                new_media_type = "image"
                new_before_url = f"/media/{img_name}"
                new_media_url = new_before_url
            else:
                exif_lat, exif_lng = round(latitude, 6), round(longitude, 6)
                keyframe_jpg = extract_video_keyframe_jpeg(raw_bytes)
                relevance = verify_hazard_relevance_and_boxes(
                    keyframe_jpg,
                    submitted_category=existing["sub_category"] or existing["category"],
                    canonical_category=existing["category"],
                    description=existing["description"],
                    video_bytes=raw_bytes,
                )
                if not relevance.get("relevant", True):
                    raise HTTPException(
                        status_code=400,
                        detail=relevance.get("reason")
                        or "Selected civic issue not detected. Point your camera directly at the road hazard.",
                    )
                redacted_jpeg, redacted_video_bytes, redaction_stats = redact_video_in_temp_and_extract_frame(
                    raw_bytes,
                    verified_lat=latitude,
                    verified_lng=longitude,
                    gemini_box_detector=None,
                    hazard_boxes=relevance.get("hazard_boxes"),
                )
                preview_name = f"citizen_{file_token}_frame.jpg"
                (uploads_dir / preview_name).write_bytes(redacted_jpeg)
                new_before_url = f"/media/{preview_name}"
                if redacted_video_bytes:
                    vid_ext = redaction_stats.get("video_ext") or ".webm"
                    vid_name = f"citizen_{file_token}{vid_ext}"
                    (uploads_dir / vid_name).write_bytes(redacted_video_bytes)
                    new_media_url = f"/media/{vid_name}"
                else:
                    new_media_url = new_before_url
                new_media_type = "video"
        except HTTPException:
            raise
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Media replacement processing error")
            raise HTTPException(status_code=400, detail=f"Failed to replace live media: {exc}") from exc

        # Remove old before-media file(s) only after redacted replacement is persisted
        _delete_ticket_media_files(existing)

        faces_cnt = int(redaction_stats.get("faces_blurred_count", 0))
        plates_cnt = int(redaction_stats.get("plates_blurred_count", 0))

        conn.execute(
            """
            UPDATE civic_tickets
            SET media_type = ?,
                media_url = ?,
                before_photo_url = ?,
                before_image_url = ?,
                evidence_photos = ?,
                faces_blurred_count = ?,
                plates_blurred_count = ?,
                privacy_verified = 1,
                media_purged = 0,
                capture_mode = ?,
                capture_nonce = ?,
                exif_verified = 1,
                exif_lat = ?,
                exif_lng = ?
            WHERE id = ?
            """,
            (
                new_media_type,
                new_media_url,
                new_before_url,
                new_before_url,
                json.dumps([new_before_url] if new_before_url else [], ensure_ascii=False),
                faces_cnt,
                plates_cnt,
                capture_mode,
                capture_nonce,
                exif_lat,
                exif_lng,
                ticket_id,
            ),
        )
        audit_entry = append_audit_log(
            conn,
            ticket_id,
            existing["ticket_code"],
            "MEDIA_REPLACED_LIVE_CAMERA",
            current_user["anonymous_alias"],
            {
                "capture_mode": capture_mode,
                "media_type": new_media_type,
                "faces_blurred_count": faces_cnt,
                "plates_blurred_count": plates_cnt,
                "privacy_verified": True,
            },
        )
        updated = _enrich_ticket(conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone())

    return {
        "ticket": updated,
        "before_image_url": updated["before_image_url"],
        "faces_blurred_count": faces_cnt,
        "plates_blurred_count": plates_cnt,
        "privacy_verified": True,
        "audit_log": audit_entry,
        "message": (
            f"Ticket {updated['ticket_code']} live media replaced & redacted "
            f"({faces_cnt} face(s), {plates_cnt} plate(s) blurred)."
        ),
    }


@app.delete("/api/tickets/{ticket_id}")
def delete_completed_ticket(
    ticket_id: int,
    current_user: dict[str, Any] = Depends(require_citizen),
):
    """Permanently delete a citizen's own completed ticket ONLY when status is SOLVED or RESOLVED."""
    with get_connection() as conn:
        existing = conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Ticket not found.")
        if existing["reporter_user_id"] != current_user["id"]:
            raise HTTPException(status_code=403, detail="Only the reporting citizen can delete this ticket.")
        if existing["status"] not in ("SOLVED", "RESOLVED"):
            raise HTTPException(
                status_code=403,
                detail="Cannot delete a pending or provisional ticket before final completion.",
            )

        deleted_files = _delete_ticket_media_files(existing)
        conn.execute("DELETE FROM audit_logs WHERE ticket_id = ?", (ticket_id,))
        conn.execute("DELETE FROM civic_tickets WHERE id = ?", (ticket_id,))
        rechain_audit_logs(conn)

    return {
        "status": "deleted",
        "ticket_id": ticket_id,
        "deleted_ticket_id": ticket_id,
        "ticket_code": existing["ticket_code"],
        "deleted_files": deleted_files,
        "message": f"Completed ticket {existing['ticket_code']} removed from your history.",
    }


@app.delete("/api/tickets/{ticket_id}/media")
def delete_ticket_media(
    ticket_id: int,
    current_user: dict[str, Any] = Depends(get_current_user),
):
    with get_connection() as conn:
        existing = conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Ticket not found.")

        is_creator = existing["reporter_user_id"] == current_user["id"]
        if not (is_creator or current_user["role"] == "AUTHORITY"):
            raise HTTPException(status_code=403, detail="Only the creating citizen or an authority officer can purge solved media.")

        if existing["status"] not in {"SOLVED", "PROVISIONAL_FIX"}:
            raise HTTPException(
                status_code=400,
                detail="Media purge is allowed only after resolution (PROVISIONAL_FIX or SOLVED). Use Retake/Replace or Delete Ticket on active reports.",
            )

        deleted_files = _delete_ticket_media_files(existing)
        conn.execute(
            """
            UPDATE civic_tickets
            SET media_url = '',
                before_photo_url = '',
                before_image_url = '',
                after_media_url = '',
                media_purged = 1
            WHERE id = ?
            """,
            (ticket_id,),
        )
        audit_entry = append_audit_log(
            conn,
            ticket_id,
            existing["ticket_code"],
            "MEDIA_DELETED_FOR_PRIVACY",
            current_user["anonymous_alias"],
            {
                "role": current_user["role"],
                "ticket_status": existing["status"],
                "deleted_files": deleted_files,
                "sha256_audit_preserved": True,
            },
        )
        updated = _enrich_ticket(
            conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone(),
            strip_owner_id=(current_user["role"] != "CITIZEN"),
        )

    return {
        "ticket": updated,
        "deleted_files": deleted_files,
        "audit_log": audit_entry,
        "message": f"Media permanently deleted for {updated['ticket_code']} — SHA-256 audit hash preserved.",
    }


# Serve redacted uploads dynamically from get_uploads_dir() & backend/media/ with explicit MIME types
_MEDIA_MIME_MAP = {
    ".webm": "video/webm",
    ".mp4": "video/mp4",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}


@app.get("/uploads/{filename}")
@app.get("/media/{filename}")
def serve_redacted_upload(filename: str):
    if "/" in filename or "\\" in filename:
        raise HTTPException(status_code=404, detail="Invalid filename.")
    for folder in (
        get_uploads_dir().resolve(),
        (BASE_DIR / "backend" / "media").resolve(),
        (BASE_DIR / "uploads").resolve(),
    ):
        target = (folder / filename).resolve()
        if target.parent == folder and target.is_file():
            mime = _MEDIA_MIME_MAP.get(target.suffix.lower())
            return FileResponse(path=str(target), media_type=mime)
    raise HTTPException(status_code=404, detail="Redacted media file not found.")


if FRONTEND_DIST_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIST_DIR), html=True), name="frontend")
elif FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
