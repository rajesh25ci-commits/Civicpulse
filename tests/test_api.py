from __future__ import annotations

import json
from fractions import Fraction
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
        return (Fraction(deg, 1), Fraction(mins, 1), Fraction(secs, 10000))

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
    uploads_dir = tmp_path / "uploads"
    monkeypatch.setenv("CIVICPULSE_DB_PATH", str(db_file))
    monkeypatch.setenv("CIVICPULSE_UPLOADS_DIR", str(uploads_dir))
    # Keep unit tests deterministic offline without external Gemini latency
    monkeypatch.setenv("GOOGLE_API_KEY", "")
    monkeypatch.setenv("GEMINI_API_KEY", "")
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

    # Demo Citizen & Authority logins work immediately on clean zero-dummy DB
    c_login = client.post("/api/auth/login", json={"email": "citizen@civicpulse.in", "password": "demo123"})
    assert c_login.status_code == 200
    c_data = c_login.json()
    assert c_data["role"] == "CITIZEN"
    assert c_data["anonymous_alias"] == "Citizen #R7K9"
    c_token = c_data["access_token"]

    c2_login = client.post("/api/auth/login", json={"email": "citizen2@civicpulse.in", "password": "demo123"})
    assert c2_login.status_code == 200
    c2_token = c2_login.json()["access_token"]

    a_login = client.post("/api/auth/login", json={"email": "officer@bescom.gov.in", "password": "demo123"})
    assert a_login.status_code == 200
    a_data = a_login.json()
    assert a_data["role"] == "AUTHORITY"
    assert a_data["department"] == "BESCOM"
    a_token = a_data["access_token"]

    # Zero dummy tickets exist initially for both Citizen and Authority
    assert client.get("/api/tickets?lat=12.9255&lng=77.5186", headers=_auth_headers(c_token)).json()["tickets"] == []
    assert client.get("/api/tickets", headers=_auth_headers(a_token)).json()["tickets"] == []

    # Submit live Citizen 1 ticket in RR Nagar, Citizen 1 ticket in Indiranagar, and Citizen 2 ticket in RR Nagar
    def _post_live(tok: str, lat: float, lng: float, cat: str, desc: str):
        nonce = client.get("/api/capture-session?role=CITIZEN", headers=_auth_headers(tok)).json()["capture_nonce"]
        r = client.post(
            "/api/tickets",
            headers=_auth_headers(tok),
            data={
                "category": cat,
                "description": desc,
                "latitude": str(lat),
                "longitude": str(lng),
                "capture_mode": "LIVE_CAMERA",
                "capture_nonce": nonce,
            },
            files={"media": ("live.jpg", _make_exif_jpeg(lat, lng), "image/jpeg")},
        )
        assert r.status_code == 201
        return r.json()["ticket"]

    t_rrn = _post_live(c_token, 12.9255, 77.5186, "Electrical", "Live pole hazard")
    t_ind = _post_live(c_token, 12.9784, 77.6408, "Roads", "Indiranagar pothole >10km away")
    t_other = _post_live(c2_token, 12.9259, 77.5181, "Sanitation", "Other citizen report in RR Nagar")

    assert t_rrn["before_image_url"].startswith("/media/")
    assert client.get(t_rrn["before_image_url"]).status_code == 200

    # Citizen 1 map at RR Nagar (12.9255, 77.5186) sees ONLY own tickets within 1 km
    c_tickets_res = client.get("/api/tickets?lat=12.9255&lng=77.5186", headers=_auth_headers(c_token))
    assert c_tickets_res.status_code == 200
    c_codes = {t["ticket_code"] for t in c_tickets_res.json()["tickets"]}
    assert t_rrn["ticket_code"] in c_codes
    assert t_ind["ticket_code"] not in c_codes, "Own ticket in Indiranagar (>10km away) must be filtered out of 1km citizen map"
    assert t_other["ticket_code"] not in c_codes, "Another citizen's ticket inside 1km must NEVER be returned to citizen"

    # Citizen cannot access Authority endpoints (403)
    assert client.post(f"/api/tickets/{t_rrn['id']}/confirm-ppe", headers=_auth_headers(c_token)).status_code == 403
    assert client.post(f"/api/tickets/{t_rrn['id']}/start-work", headers=_auth_headers(c_token)).status_code == 403

    # Authority sees ALL 3 live tickets city-wide with ZERO citizen PII
    a_tickets_res = client.get("/api/tickets", headers=_auth_headers(a_token))
    assert a_tickets_res.status_code == 200
    a_tickets = a_tickets_res.json()["tickets"]
    a_codes = {t["ticket_code"] for t in a_tickets}
    assert {t_rrn["ticket_code"], t_ind["ticket_code"], t_other["ticket_code"]}.issubset(a_codes)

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
    r1_body = r1.json()
    t1 = r1_body["ticket"]
    assert r1_body["before_image_url"].startswith("/media/")
    assert r1_body["privacy_verified"] is True
    assert "faces_blurred_count" in r1_body
    assert "plates_blurred_count" in r1_body
    assert t1["before_image_url"] == r1_body["before_image_url"]
    assert t1["reporter_alias"] == "Citizen #R7K9"
    assert t1["under_contractor_warranty"] is True
    assert client.get(t1["before_image_url"]).status_code == 200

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


def test_hybrid_privacy_redactor_pixelates_gemini_boxes_and_strips_exif():
    from io import BytesIO
    import numpy as np
    from PIL import Image, ExifTags
    from backend.privacy_redactor import redact_image_pii_and_strip_metadata

    # Create synthetic image with high-frequency checkerboard inside face box & plate box
    img = Image.new("RGB", (400, 400), color=(240, 240, 240))
    arr = np.array(img)
    # Face target around [ymin=100, xmin=100, ymax=300, xmax=300] -> pixels [40..120, 40..120]
    for y in range(45, 115):
        for x in range(45, 115):
            arr[y, x] = (0, 0, 0) if ((x // 3 + y // 3) % 2 == 0) else (255, 255, 255)
    # Unredacted corner landmark around (350, 350)
    arr[340:370, 340:370] = (10, 120, 220)

    src = Image.fromarray(arr)
    exif = Image.Exif()
    exif[ExifTags.Base.Make] = "SecretPhoneCorp"
    exif[ExifTags.Base.Artist] = "PrivateCitizenName"
    buf = BytesIO()
    src.save(buf, format="JPEG", quality=95, exif=exif.tobytes())

    redacted_bytes, stats = redact_image_pii_and_strip_metadata(
        buf.getvalue(),
        verified_lat=12.9255,
        verified_lng=77.5186,
        gemini_boxes={"faces": [[100, 100, 300, 300]], "plates": [[600, 100, 700, 400]]},
    )
    assert stats["faces_blurred_count"] >= 1
    assert stats["plates_blurred_count"] >= 1
    assert stats["privacy_verified"] == 1

    out_img = Image.open(BytesIO(redacted_bytes))
    out_exif = out_img.getexif()
    assert ExifTags.Base.Make not in out_exif
    assert ExifTags.Base.Artist not in out_exif
    assert out_exif.get_ifd(ExifTags.IFD.GPSInfo)  # Verified GPS preserved

    # Checkerboard high-frequency contrast inside the face ROI must collapse into coarse 8x8 mosaic blocks
    src_arr = np.array(src)
    src_diff = float(np.mean(np.abs(np.diff(src_arr[55:105, 55:105].astype(float), axis=1))))
    out_arr = np.array(out_img)
    out_diff = float(np.mean(np.abs(np.diff(out_arr[55:105, 55:105].astype(float), axis=1))))
    assert out_diff < src_diff * 0.25
    # Corner landmark outside ROI stays blue
    assert out_arr[355, 355, 2] > 180


def test_garbage_category_media_replace_and_post_resolution_purge_lifecycle(client: TestClient, tmp_path: Path):
    # Login as Citizen & Authority
    c_tok = client.post("/api/auth/login", json={"email": "citizen@civicpulse.in", "password": "demo123"}).json()["access_token"]
    a_tok = client.post("/api/auth/login", json={"email": "officer@bescom.gov.in", "password": "demo123"}).json()["access_token"]

    lat, lng = 12.9255, 77.5186
    img1 = _make_exif_jpeg(lat, lng)
    img2 = _make_exif_jpeg(lat, lng, include_personal_tag=False)

    # (a) Report a "Garbage & Solid Waste" issue -> GBA Solid Waste Management / BSWML (1533) & Pourakarmika PPE
    nonce1 = client.get("/api/capture-session?role=CITIZEN", headers=_auth_headers(c_tok)).json()["capture_nonce"]
    res1 = client.post(
        "/api/tickets",
        headers=_auth_headers(c_tok),
        data={
            "category": "Garbage & Solid Waste",
            "description": "Large uncollected garbage dump overflowing onto RR Nagar main road.",
            "latitude": str(lat),
            "longitude": str(lng),
            "capture_mode": "LIVE_CAMERA",
            "capture_nonce": nonce1,
        },
        files={"media": ("garbage1.jpg", img1, "image/jpeg")},
    )
    assert res1.status_code == 201
    t = res1.json()["ticket"]
    tid = t["id"]
    assert t["category"] == "Garbage & Solid Waste"
    assert "BSWML" in t["department"]
    assert t["helpline"] == "1533"
    assert "gloves" in t["ppe_alert_en"].lower()
    assert "biohazard" in t["ppe_alert_en"].lower()

    old_filename = Path(t["before_image_url"]).name
    uploads_dir = tmp_path / "uploads"
    assert (uploads_dir / old_filename).exists()

    # Neither authority nor citizen can purge media while ticket is still OPEN
    assert client.delete(f"/api/tickets/{tid}/media", headers=_auth_headers(a_tok)).status_code == 400
    assert client.delete(f"/api/tickets/{tid}/media", headers=_auth_headers(c_tok)).status_code == 400

    # (b) Citizen retakes & replaces media on active ticket with fresh nonce
    nonce2 = client.get("/api/capture-session?role=CITIZEN", headers=_auth_headers(c_tok)).json()["capture_nonce"]
    rep = client.put(
        f"/api/tickets/{tid}/media",
        headers=_auth_headers(c_tok),
        data={
            "latitude": str(lat),
            "longitude": str(lng),
            "capture_mode": "LIVE_CAMERA",
            "capture_nonce": nonce2,
        },
        files={"media": ("garbage_retake.jpg", img2, "image/jpeg")},
    )
    assert rep.status_code == 200
    rep_ticket = rep.json()["ticket"]
    new_filename = Path(rep_ticket["before_image_url"]).name
    assert new_filename != old_filename
    assert not (uploads_dir / old_filename).exists()
    assert (uploads_dir / new_filename).exists()
    assert rep.json()["audit_log"]["event_type"] == "MEDIA_REPLACED_LIVE_CAMERA"

    # (c) Authority confirms PPE -> starts work -> submits closure -> graduates SOLVED -> deletes solved media
    assert client.post(f"/api/tickets/{tid}/confirm-ppe", headers=_auth_headers(a_tok)).status_code == 200
    assert client.post(f"/api/tickets/{tid}/start-work", headers=_auth_headers(a_tok)).status_code == 200
    off_nonce = client.get("/api/capture-session?role=OFFICER", headers=_auth_headers(a_tok)).json()["capture_nonce"]
    closure = client.post(
        f"/api/tickets/{tid}/resolve",
        headers=_auth_headers(a_tok),
        data={
            "latitude": str(lat),
            "longitude": str(lng),
            "capture_mode": "LIVE_CAMERA",
            "capture_nonce": off_nonce,
            "resolution_note": "Cleared by BSWML Pourakarmika crew.",
            "purge_media": "false",
        },
        files={"media": ("after.jpg", img2, "image/jpeg")},
    )
    assert closure.status_code == 200
    after_filename = Path(closure.json()["ticket"]["after_media_url"]).name
    assert (uploads_dir / after_filename).exists()

    fin = client.post(f"/api/tickets/{tid}/finalize", headers=_auth_headers(a_tok), json={"purge_media": False})
    assert fin.status_code == 200
    assert fin.json()["ticket"]["status"] == "SOLVED"

    # Delete solved media via DELETE /api/tickets/{tid}/media
    purge = client.delete(f"/api/tickets/{tid}/media", headers=_auth_headers(a_tok))
    assert purge.status_code == 200
    purged_t = purge.json()["ticket"]
    assert purged_t["media_purged"] is True
    assert purged_t["before_image_url"] == ""
    assert purged_t["media_url"] == ""
    assert purged_t["after_media_url"] == ""
    assert not (uploads_dir / new_filename).exists()
    assert not (uploads_dir / after_filename).exists()
    assert purge.json()["audit_log"]["event_type"] == "MEDIA_DELETED_FOR_PRIVACY"

    # Verify SHA-256 chain remains valid after replacement + purge
    audit_res = client.get(f"/api/audit-logs?ticket_id={tid}", headers=_auth_headers(a_tok)).json()
    assert audit_res["chain_valid"] is True
    events = [l["event_type"] for l in audit_res["audit_logs"]]
    assert "MEDIA_REPLACED_LIVE_CAMERA" in events
    assert "MEDIA_DELETED_FOR_PRIVACY" in events


def test_live_video_webm_redaction_and_range_playback(client: TestClient):
    import tempfile
    import os
    import cv2
    import numpy as np

    c_tok = client.post("/api/auth/login", json={"email": "citizen@civicpulse.in", "password": "demo123"}).json()["access_token"]
    lat, lng = 12.9255, 77.5186

    # Build a synthetic multi-frame WebM clip via OpenCV VP80
    tmp_vid = tempfile.mktemp(suffix=".webm")
    w = cv2.VideoWriter(tmp_vid, cv2.VideoWriter_fourcc(*"VP80"), 10.0, (320, 240))
    assert w.isOpened()
    for i in range(15):
        frame = np.full((240, 320, 3), (30 + i * 8, 90, 200), dtype=np.uint8)
        cv2.rectangle(frame, (80, 60), (240, 180), (255, 220, 40), -1)
        w.write(frame)
    w.release()
    raw_webm = Path(tmp_vid).read_bytes()
    os.unlink(tmp_vid)

    nonce = client.get("/api/capture-session?role=CITIZEN", headers=_auth_headers(c_tok)).json()["capture_nonce"]
    res = client.post(
        "/api/tickets",
        headers=_auth_headers(c_tok),
        data={
            "category": "Roads",
            "description": "6s live situation video of road crater.",
            "latitude": str(lat),
            "longitude": str(lng),
            "capture_mode": "LIVE_VIDEO",
            "capture_nonce": nonce,
        },
        files={"media": ("capture.webm", raw_webm, "video/webm")},
    )
    assert res.status_code == 201
    t = res.json()["ticket"]
    assert t["media_type"] == "video"
    assert t["media_url"].endswith(".webm")
    assert t["before_image_url"].endswith("_frame.jpg")

    # Serve redacted WebM with explicit MIME type and HTTP Range support
    vid_full = client.get(t["media_url"])
    assert vid_full.status_code == 200
    assert vid_full.headers.get("content-type") == "video/webm"
    assert vid_full.headers.get("accept-ranges") == "bytes"
    assert len(vid_full.content) > 500

    vid_range = client.get(t["media_url"], headers={"Range": "bytes=0-255"})
    assert vid_range.status_code == 206
    assert len(vid_range.content) == 256


def test_citizen_full_ticket_withdraw_and_delete(client: TestClient, tmp_path: Path):
    c_tok = client.post("/api/auth/login", json={"email": "citizen@civicpulse.in", "password": "demo123"}).json()["access_token"]
    lat, lng = 12.9295, 77.5230
    img = _make_exif_jpeg(lat, lng)
    nonce = client.get("/api/capture-session?role=CITIZEN", headers=_auth_headers(c_tok)).json()["capture_nonce"]
    created = client.post(
        "/api/tickets",
        headers=_auth_headers(c_tok),
        data={
            "category": "Roads",
            "description": "Accidental duplicate report test.",
            "latitude": str(lat),
            "longitude": str(lng),
            "capture_mode": "LIVE_CAMERA",
            "capture_nonce": nonce,
        },
        files={"media": ("accidental.jpg", img, "image/jpeg")},
    )
    assert created.status_code == 201
    t = created.json()["ticket"]
    tid = t["id"]
    fname = Path(t["before_image_url"]).name
    uploads_dir = tmp_path / "uploads"
    assert (uploads_dir / fname).exists()

    # Delete entire accidental ticket
    del_res = client.delete(f"/api/tickets/{tid}", headers=_auth_headers(c_tok))
    assert del_res.status_code == 200
    assert del_res.json()["deleted_ticket_id"] == tid
    assert not (uploads_dir / fname).exists()
    assert client.get(f"/api/tickets/{tid}", headers=_auth_headers(c_tok)).status_code == 404

    # Audit chain for remaining tickets stays cryptographically valid
    audit_res = client.get("/api/audit-logs", headers=_auth_headers(c_tok)).json()
    assert audit_res["chain_valid"] is True


def test_anonymized_safety_hazards_feed(client: TestClient):
    assert client.get("/api/safety-hazards").status_code == 401
    c_tok = client.post("/api/auth/login", json={"email": "citizen@civicpulse.in", "password": "demo123"}).json()["access_token"]

    # Clean DB starts empty
    empty_res = client.get("/api/safety-hazards?lat=12.9255&lng=77.5186&radius=2000", headers=_auth_headers(c_tok))
    assert empty_res.status_code == 200
    assert empty_res.json()["hazards"] == []

    # Submit a live hazard and verify anonymized feed
    lat, lng = 12.9255, 77.5186
    nonce = client.get("/api/capture-session?role=CITIZEN", headers=_auth_headers(c_tok)).json()["capture_nonce"]
    client.post(
        "/api/tickets",
        headers=_auth_headers(c_tok),
        data={
            "category": "Electrical",
            "description": "Live nighttime street hazard.",
            "latitude": str(lat),
            "longitude": str(lng),
            "capture_mode": "LIVE_CAMERA",
            "capture_nonce": nonce,
        },
        files={"media": ("night.jpg", _make_exif_jpeg(lat, lng), "image/jpeg")},
    )

    res = client.get("/api/safety-hazards?lat=12.9255&lng=77.5186&radius=2000", headers=_auth_headers(c_tok))
    assert res.status_code == 200
    data = res.json()
    hazards = data["hazards"]
    assert len(hazards) == 1

    allowed_keys = {"id", "category", "severity", "status", "lat", "lng", "ward_name", "distance_meters"}
    for h in hazards:
        assert set(h.keys()) == allowed_keys
        assert h["status"] in {"OPEN", "UNDER_CONSTRUCTION", "ESCALATED"}
        assert h["distance_meters"] <= 2000.0

    # Strictly zero reporter identity, descriptions, media, or ticket codes
    dumped = json.dumps(data)
    assert "Citizen #" not in dumped
    assert "Ananya Rao" not in dumped
    assert "before_image_url" not in dumped
    assert "CP-10" not in dumped
