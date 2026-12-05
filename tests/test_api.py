from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import ExifTags, Image

from backend.database import init_db
from backend.geo_router import resolve_jurisdiction
from backend.main import app


def _make_exif_jpeg(lat: float, lng: float, include_personal_tag: bool = True) -> bytes:
    def _to_dms(decimal: float):
        abs_val = abs(decimal)
        deg = int(abs_val)
        rem_min = (abs_val - deg) * 60.0
        mins = int(rem_min)
        secs = round((rem_min - mins) * 60.0 * 10000)
        return ((deg, 1), (mins, 1), (secs, 10000))

    img = Image.new("RGB", (320, 220), color=(30, 58, 138))
    exif = Image.Exif()
    if include_personal_tag:
        exif[ExifTags.Base.Make] = "SecretPersonalPhone"
        exif[ExifTags.Base.Artist] = "PrivateCitizenName"
    exif.get_ifd(ExifTags.IFD.GPSInfo).update(
        {
            ExifTags.GPS.GPSLatitudeRef: "N" if lat >= 0 else "S",
            ExifTags.GPS.GPSLatitude: _to_dms(lat),
            ExifTags.GPS.GPSLongitudeRef: "E" if lng >= 0 else "W",
            ExifTags.GPS.GPSLongitude: _to_dms(lng),
        }
    )
    buf = BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes())
    return buf.getvalue()


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "test_civicpulse.db"
    media_dir = tmp_path / "media"
    monkeypatch.setenv("CIVICPULSE_DB_PATH", str(db_file))
    monkeypatch.setenv("CIVICPULSE_MEDIA_DIR", str(media_dir))
    init_db()
    with TestClient(app) as test_client:
        yield test_client


def _auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_no_file_input_anywhere_in_frontend():
    src_dir = Path(__file__).resolve().parent.parent / "frontend" / "src"
    for p in src_dir.rglob("*"):
        if p.is_file() and p.suffix in {".js", ".jsx", ".ts", ".tsx", ".html"}:
            txt = p.read_text(encoding="utf-8")
            assert 'type="file"' not in txt and "type='file'" not in txt, f"Found forbidden file input in {p}"


def test_role_auth_registration_and_strict_map_isolation(client: TestClient):
    # Unauthenticated requests to protected endpoints must fail with 401
    assert client.get("/api/tickets").status_code == 401
    assert client.get("/api/bootstrap").status_code == 401

    # Demo Citizen login
    c_login = client.post("/api/auth/login", json={"email": "citizen@civicpulse.in", "password": "demo123"})
    assert c_login.status_code == 200
    c_data = c_login.json()
    assert c_data["role"] == "CITIZEN"
    assert c_data["anonymous_alias"] == "Citizen #R7K9"
    c_token = c_data["access_token"]

    # Demo Citizen map at RR Nagar (12.9255, 77.5186) sees ONLY own tickets within 1 km
    c_tickets_res = client.get("/api/tickets?lat=12.9255&lng=77.5186", headers=_auth_headers(c_token))
    assert c_tickets_res.status_code == 200
    c_codes = {t["ticket_code"] for t in c_tickets_res.json()["tickets"]}
    assert "CP-1001" in c_codes
    assert "CP-1008" not in c_codes, "Own ticket in Indiranagar (>10km away) must be filtered out of 1km citizen map"
    assert "CP-1009" not in c_codes, "Another citizen's ticket inside 1km must NEVER be returned to citizen"

    # Citizen cannot access Authority endpoints (403)
    cp1001_id = next(t["id"] for t in c_tickets_res.json()["tickets"] if t["ticket_code"] == "CP-1001")
    assert client.post(f"/api/tickets/{cp1001_id}/confirm-ppe", headers=_auth_headers(c_token)).status_code == 403
    assert client.post(f"/api/tickets/{cp1001_id}/start-work", headers=_auth_headers(c_token)).status_code == 403

    # Demo Authority login
    a_login = client.post("/api/auth/login", json={"email": "officer@bescom.gov.in", "password": "demo123"})
    assert a_login.status_code == 200
    a_data = a_login.json()
    assert a_data["role"] == "AUTHORITY"
    assert a_data["department"] == "BESCOM"
    a_token = a_data["access_token"]

    # Authority sees ALL city-wide tickets (including CP-1008 and CP-1009) with ZERO citizen PII
    a_tickets_res = client.get("/api/tickets", headers=_auth_headers(a_token))
    assert a_tickets_res.status_code == 200
    a_tickets = a_tickets_res.json()["tickets"]
    a_codes = {t["ticket_code"] for t in a_tickets}
    assert {"CP-1001", "CP-1008", "CP-1009"}.issubset(a_codes)

    serialized = json.dumps(a_tickets)
    assert "Ananya Rao" not in serialized
    assert "citizen@civicpulse.in" not in serialized
    assert "Vikram Deshmukh" not in serialized
    assert "citizen2@civicpulse.in" not in serialized

    # Register a new Citizen & verify they start with 0 tickets on their personal map
    reg_res = client.post(
        "/api/auth/register",
        json={
            "full_name": "Priya Nair",
            "email": "priya@example.in",
            "password": "secret123",
            "role": "CITIZEN",
            "gba_corporation": "Bengaluru West City Corporation",
        },
    )
    assert reg_res.status_code == 201
    new_c = reg_res.json()
    assert new_c["anonymous_alias"].startswith("Citizen #")
    new_tickets = client.get("/api/tickets?lat=12.9255&lng=77.5186", headers=_auth_headers(new_c["access_token"])).json()["tickets"]
    assert new_tickets == []


def test_gba_369_wards_and_nonce_dedup_dlp_lifecycle(client: TestClient):
    res = resolve_jurisdiction(12.9255, 77.5186, "Roads")
    assert res["gba_corporation"] == "Bengaluru West City Corporation"
    assert res["ward_number"] == "23"
    assert res["ward_name"] == "Rajarajeshwari Nagara"

    c_token = client.post("/api/auth/login", json={"email": "citizen@civicpulse.in", "password": "demo123"}).json()["access_token"]
    a_token = client.post("/api/auth/login", json={"email": "officer@bescom.gov.in", "password": "demo123"}).json()["access_token"]

    nonce = client.get("/api/capture-session?role=CITIZEN", headers=_auth_headers(c_token)).json()["capture_nonce"]
    lat, lng = 12.92492, 77.51782
    jpeg = _make_exif_jpeg(lat, lng)

    r1 = client.post(
        "/api/tickets",
        headers=_auth_headers(c_token),
        data={
            "category": "Roads",
            "description": "Road cave-in re-occurred at exact same patch.",
            "latitude": str(lat),
            "longitude": str(lng),
            "capture_mode": "LIVE_CAMERA",
            "capture_nonce": nonce,
        },
        files={"media": ("live.jpg", jpeg, "image/jpeg")},
    )
    assert r1.status_code == 201
    t1 = r1.json()["ticket"]
    assert t1["reporter_alias"] == "Citizen #R7K9"
    assert t1["chronic_rework_flag"] is True
    assert t1["under_contractor_warranty"] is True

    # Replay same nonce fails
    replay = client.post(
        "/api/tickets",
        headers=_auth_headers(c_token),
        data={
            "category": "Roads",
            "description": "Replay attempt.",
            "latitude": str(lat),
            "longitude": str(lng),
            "capture_mode": "LIVE_CAMERA",
            "capture_nonce": nonce,
        },
        files={"media": ("live.jpg", jpeg, "image/jpeg")},
    )
    assert replay.status_code == 400

    # Authority PPE gate -> Start Work -> 4-point Closure -> Citizen 72h Veto
    tid = t1["id"]
    assert client.post(f"/api/tickets/{tid}/start-work", headers=_auth_headers(a_token)).status_code == 400
    assert client.post(f"/api/tickets/{tid}/confirm-ppe", headers=_auth_headers(a_token)).status_code == 200
    assert client.post(f"/api/tickets/{tid}/start-work", headers=_auth_headers(a_token)).status_code == 200

    off_nonce = client.get("/api/capture-session?role=OFFICER", headers=_auth_headers(a_token)).json()["capture_nonce"]
    resolve_res = client.post(
        f"/api/tickets/{tid}/resolve",
        headers=_auth_headers(a_token),
        data={
            "latitude": str(lat),
            "longitude": str(lng),
            "capture_mode": "LIVE_CAMERA",
            "capture_nonce": off_nonce,
            "resolution_note": "Re-laid asphalt under DLP warranty.",
        },
        files={"media": ("ok.jpg", jpeg, "image/jpeg")},
    )
    assert resolve_res.status_code == 200
    assert resolve_res.json()["ticket"]["status"] == "PROVISIONAL_FIX"

    veto = client.post(
        f"/api/tickets/{tid}/reopen",
        headers=_auth_headers(c_token),
        json={"reason": "Patch still sinking"},
    )
    assert veto.status_code == 200
    assert veto.json()["ticket"]["status"] == "ESCALATED"
    assert client.get("/api/audit-logs", headers=_auth_headers(a_token)).json()["chain_valid"] is True


def test_react_dist_served_at_root(client: TestClient):
    r = client.get("/")
    assert r.status_code == 200
    assert "CivicPulse Radar" in r.text
