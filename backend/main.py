from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from io import BytesIO
from math import asin, cos, radians, sin, sqrt
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import Body, Depends, FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from PIL import ExifTags, Image
from pydantic import BaseModel, Field

from backend.ai_engine import (
    analyze_corridor_1km,
    analyze_hazard_media,
    draft_statutory_notices,
    fetch_live_weather,
    fetch_nominatim_context,
    verify_closure_landmarks,
)
from backend.database import (
    append_audit_log,
    generate_citizen_alias,
    get_connection,
    get_media_dir,
    hash_password,
    init_db,
    verify_audit_chain,
    verify_password,
)
from backend.geo_router import CORPS_GEOJSON_PATH, WARDS_GEOJSON_PATH, resolve_jurisdiction
from backend.privacy_redactor import extract_and_redact_video_frame, redact_image_pii_and_strip_metadata

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIST_DIR = BASE_DIR / "frontend" / "dist"
FRONTEND_DIR = BASE_DIR / "frontend"

CATEGORY_SLA_HOURS: dict[str, tuple[str, int]] = {
    "Electrical": ("Critical", 4),
    "Water Supply": ("Critical", 4),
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
            "SELECT id, role, anonymous_alias, department, gba_corporation FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=401, detail="User account no longer exists.")
    return dict(row)


def require_citizen(current_user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    if current_user["role"] != "CITIZEN":
        raise HTTPException(status_code=403, detail="Citizen role required for this action.")
    return current_user


def require_authority(current_user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    if current_user["role"] != "AUTHORITY":
        raise HTTPException(status_code=403, detail="Department Authority role required. Access denied.")
    return current_user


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
    """Extract binary EXIF GPS (lat, lng) from an uploaded JPEG using Pillow."""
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
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid live JPEG image: {exc}") from exc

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

    if not lat_dms or not lng_dms or not lat_ref or not lng_ref:
        raise HTTPException(status_code=400, detail="Incomplete EXIF GPS tags in live capture.")

    return _dms_to_decimal(lat_dms, str(lat_ref).upper()), _dms_to_decimal(lng_dms, str(lng_ref).upper())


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


# Auth Schemas
class AuthRegisterPayload(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=100)
    email: str = Field(..., min_length=5, max_length=120)
    password: str = Field(..., min_length=4, max_length=100)
    role: Literal["CITIZEN", "AUTHORITY"]
    department: Optional[str] = Field(default=None, max_length=80)
    gba_corporation: str = Field(default="Bengaluru West City Corporation", max_length=80)


class AuthLoginPayload(BaseModel):
    email: str = Field(..., min_length=3, max_length=120)
    password: str = Field(..., min_length=3, max_length=100)


class TicketReopenPayload(BaseModel):
    reason: str = Field(default="Hazard persists or repair failed during 72-hour probation", max_length=400)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="CivicPulse Radar (HackBites 4.0)",
    description="Role-authenticated, tamper-evident GBA 369-ward civic grievance, 1km AI corridor & frontline safety platform.",
    version="3.1.0",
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
        existing = conn.execute("SELECT id FROM users WHERE email = ?", (email_norm,)).fetchone()
        if existing:
            raise HTTPException(status_code=409, detail="An account with this email already exists.")

        # Ensure unique anonymous_alias
        if payload.role == "CITIZEN":
            while conn.execute("SELECT id FROM users WHERE anonymous_alias = ?", (alias,)).fetchone():
                alias = generate_citizen_alias()

        cur = conn.execute(
            """
            INSERT INTO users (
                full_name, email, password_hash, role, anonymous_alias,
                department, gba_corporation, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.full_name.strip(),
                email_norm,
                hash_password(payload.password),
                payload.role,
                alias,
                dept,
                payload.gba_corporation.strip() or "Bengaluru West City Corporation",
                now_iso,
            ),
        )
        user_row = dict(
            conn.execute(
                "SELECT id, role, anonymous_alias, department, gba_corporation FROM users WHERE id = ?",
                (cur.lastrowid,),
            ).fetchone()
        )

    token = create_access_token(user_row)
    return {
        "access_token": token,
        "token_type": "bearer",
        "user_id": user_row["id"],
        "role": user_row["role"],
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
        "anonymous_alias": user_public["anonymous_alias"],
        "department": user_public["department"],
        "gba_corporation": user_public["gba_corporation"],
    }


@app.get("/api/auth/me")
def get_me(current_user: dict[str, Any] = Depends(get_current_user)):
    return {
        "user_id": current_user["id"],
        "role": current_user["role"],
        "anonymous_alias": current_user["anonymous_alias"],
        "department": current_user["department"],
        "gba_corporation": current_user["gba_corporation"],
    }


@app.get("/api/capture-session")
def issue_capture_session(
    role: Literal["CITIZEN", "OFFICER"] = Query(default="CITIZEN"),
    current_user: dict[str, Any] = Depends(get_current_user),
):
    """Issue a single-use cryptographic capture_nonce valid for 120 seconds."""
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
    return resolve_jurisdiction(lat, lng, category)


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

    status_rank = {"ESCALATED": 0, "OPEN": 1, "UNDER_CONSTRUCTION": 2, "PROVISIONAL_FIX": 3, "SOLVED": 4}
    tickets.sort(key=lambda t: (status_rank.get(t["status"], 9), -float(t["severity_score"]), t["sla_deadline"]))
    return tickets


@app.get("/api/tickets")
def list_tickets(
    lat: float = Query(default=12.9255, ge=-90.0, le=90.0),
    lng: float = Query(default=77.5186, ge=-180.0, le=180.0),
    current_user: dict[str, Any] = Depends(get_current_user),
):
    """
    Role-enforced map & ticket isolation:
    - CITIZEN: strictly returns ONLY tickets where reporter_user_id == current_user.id AND <= 1000m from (lat, lng).
    - AUTHORITY: returns ALL city-wide tickets across all GBA wards, stripping citizen full_name/email.
    """
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM civic_tickets ORDER BY id DESC").fetchall()

    tickets = _filter_tickets_for_user(rows, current_user, lat, lng)
    return {
        "role": current_user["role"],
        "scope": "PERSONAL_1KM" if current_user["role"] == "CITIZEN" else "CITY_WIDE_ALL_WARDS",
        "tickets": tickets,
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

    media_dir = get_media_dir()
    file_token = secrets.token_hex(6)

    if capture_mode == "LIVE_CAMERA":
        exif_lat, exif_lng = extract_exif_gps(raw_bytes)
        drift_m = haversine_meters(exif_lat, exif_lng, latitude, longitude)
        if drift_m > EXIF_MAX_DISTANCE_METERS:
            raise HTTPException(status_code=400, detail=f"EXIF GPS mismatch ({drift_m:.1f}m > 30m limit).")
        redacted_jpeg, redaction_stats = redact_image_pii_and_strip_metadata(
            raw_bytes, verified_lat=latitude, verified_lng=longitude
        )
        img_name = f"citizen_{file_token}.jpg"
        (media_dir / img_name).write_bytes(redacted_jpeg)
        media_type = "image"
        media_url = f"/media/{img_name}"
        before_photo_url = media_url
        video_bytes_for_ai = None
    else:
        exif_lat, exif_lng = round(latitude, 6), round(longitude, 6)
        vid_name = f"citizen_{file_token}.webm"
        vid_path = media_dir / vid_name
        vid_path.write_bytes(raw_bytes)
        redacted_jpeg, redaction_stats = extract_and_redact_video_frame(vid_path)
        preview_name = f"citizen_{file_token}_frame.jpg"
        (media_dir / preview_name).write_bytes(redacted_jpeg)
        media_type = "video"
        media_url = f"/media/{vid_name}"
        before_photo_url = f"/media/{preview_name}"
        video_bytes_for_ai = raw_bytes

    jurisdiction = resolve_jurisdiction(latitude, longitude, category)
    canonical_cat = jurisdiction.get("canonical_category") or "Roads"

    ai_triage = analyze_hazard_media(
        redacted_jpeg,
        submitted_category=category,
        canonical_category=canonical_cat,
        description=description,
        ward_info=jurisdiction,
        video_bytes=video_bytes_for_ai,
    )
    verified_cat = ai_triage["verified_category"]
    jurisdiction = resolve_jurisdiction(latitude, longitude, verified_cat)

    now = _utc_now()
    weather = await fetch_live_weather(latitude, longitude)
    landmark_ctx = await fetch_nominatim_context(latitude, longitude)
    reporter_alias = current_user["anonymous_alias"]
    reporter_user_id = current_user["id"]

    with get_connection() as conn:
        _consume_capture_nonce(conn, capture_nonce, expected_role="CITIZEN")

        # 30m Category-Aware Semantic + Spatial Deduplication (internal cross-user clustering without leaking PII)
        active_rows = conn.execute(
            "SELECT * FROM civic_tickets WHERE status IN ('OPEN', 'UNDER_CONSTRUCTION', 'ESCALATED')"
        ).fetchall()
        for existing in active_rows:
            if existing["category"] == verified_cat:
                dist = haversine_meters(latitude, longitude, float(existing["latitude"]), float(existing["longitude"]))
                if dist <= DEDUP_RADIUS_METERS:
                    new_count = int(existing["report_count"]) + 1
                    boosted_sev = min(
                        10.0,
                        round(max(float(existing["severity_score"]), ai_triage["severity_score"]) + 0.4, 1),
                    )
                    conn.execute(
                        "UPDATE civic_tickets SET report_count = ?, severity_score = ? WHERE id = ?",
                        (new_count, boosted_sev, existing["id"]),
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
                            "fixed_sla_preserved": existing["sla_deadline"],
                            "redaction": redaction_stats,
                        },
                    )
                    merged_ticket = _enrich_ticket(
                        conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (existing["id"],)).fetchone(),
                        strip_owner_id=True,
                    )
                    return {
                        "deduplicated": True,
                        "ticket": merged_ticket,
                        "audit_log": audit_entry,
                        "redaction": redaction_stats,
                        "message": f"Merged into active {merged_ticket['ticket_code']} ({round(dist, 1)}m away). Report count: {new_count}. Fixed SLA preserved!",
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

        # Internal 1 km Cross-Departmental Neighborhood Hazard Scan (counts & sequence, no PII exposed)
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

        cur = conn.execute(
            """
            INSERT INTO civic_tickets (
                ticket_code, reporter_user_id, reporter_alias, category, sub_category, description,
                media_type, media_url, before_photo_url, after_media_url, resolution_note,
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
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', 1, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, ?, ?, ?, ?, 1, ?, ?, 0, 0, '', '', ?, ?, NULL, NULL, NULL)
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
                before_photo_url,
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
                "redaction": redaction_stats,
                "ward": jurisdiction.get("ward_name"),
                "corridor_score": corridor["corridor_score"],
                "chronic_rework_flag": bool(chronic_flag),
                "under_contractor_warranty": bool(under_warranty),
            },
        )

        created_ticket = _enrich_ticket(
            conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone(),
            strip_owner_id=True,
        )

    return {
        "deduplicated": False,
        "ticket": created_ticket,
        "audit_log": audit_entry,
        "redaction": redaction_stats,
        "message": f"Ticket {ticket_code} submitted anonymously as {reporter_alias} & routed to {created_ticket['agency_short_name']}!",
    }


@app.post("/api/tickets/{ticket_id}/confirm-ppe")
def confirm_ppe_safety(
    ticket_id: int,
    current_user: dict[str, Any] = Depends(require_authority),
):
    now = _iso(_utc_now())
    with get_connection() as conn:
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
    current_user: dict[str, Any] = Depends(require_authority),
):
    now = _iso(_utc_now())
    with get_connection() as conn:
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

        media_dir = get_media_dir()
        file_token = secrets.token_hex(6)
        if capture_mode == "LIVE_CAMERA":
            exif_lat, exif_lng = extract_exif_gps(raw_bytes)
            exif_drift = haversine_meters(exif_lat, exif_lng, latitude, longitude)
            if exif_drift > EXIF_MAX_DISTANCE_METERS:
                raise HTTPException(status_code=400, detail=f"Closure EXIF GPS drift {exif_drift:.1f}m exceeds 30m.")
            redacted_after, redaction_stats = redact_image_pii_and_strip_metadata(
                raw_bytes, verified_lat=latitude, verified_lng=longitude
            )
            after_name = f"closure_{file_token}.jpg"
            (media_dir / after_name).write_bytes(redacted_after)
            after_url = f"/media/{after_name}"
        else:
            vid_name = f"closure_{file_token}.webm"
            vid_path = media_dir / vid_name
            vid_path.write_bytes(raw_bytes)
            redacted_after, redaction_stats = extract_and_redact_video_frame(vid_path)
            after_name = f"closure_{file_token}_frame.jpg"
            (media_dir / after_name).write_bytes(redacted_after)
            after_url = f"/media/{after_name}"

        incident_dist = haversine_meters(latitude, longitude, float(existing["latitude"]), float(existing["longitude"]))
        if incident_dist > EXIF_MAX_DISTANCE_METERS:
            raise HTTPException(
                status_code=400,
                detail=f"Officer is {incident_dist:.1f}m away from incident pin (30m geofence enforced).",
            )

        before_bytes = None
        if existing["before_photo_url"]:
            rel_name = Path(existing["before_photo_url"]).name
            candidate = media_dir / rel_name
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
        updated = _enrich_ticket(conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone())

    return {
        "ticket": updated,
        "audit_log": audit_entry,
        "message": f"Ticket {updated['ticket_code']} moved to PROVISIONAL_FIX (72-Hour Citizen Probation).",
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
        conn.execute(
            """
            UPDATE civic_tickets
            SET status = 'ESCALATED',
                chronic_rework_flag = 1,
                sla_deadline = ?,
                ipgrs_draft = ?,
                rti_notice = ?,
                provisional_at = NULL
            WHERE id = ?
            """,
            (new_sla, notices["ipgrs_draft"], notices["rti_notice"], ticket_id),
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
    current_user: dict[str, Any] = Depends(require_authority),
):
    now_iso = _iso(_utc_now())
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
        updated = _enrich_ticket(conn.execute("SELECT * FROM civic_tickets WHERE id = ?", (ticket_id,)).fetchone())
    return {"ticket": updated, "audit_log": audit_entry, "message": f"{updated['ticket_code']} verified SOLVED."}


app.mount("/media", StaticFiles(directory=str(get_media_dir())), name="media")

if FRONTEND_DIST_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIST_DIR), html=True), name="frontend")
elif FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
