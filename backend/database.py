from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from PIL import Image, ImageDraw

from backend.geo_router import resolve_jurisdiction

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = BASE_DIR / "civicpulse.db"
MEDIA_DIR = BASE_DIR / "backend" / "media"


def get_db_path() -> Path:
    env_path = os.environ.get("CIVICPULSE_DB_PATH")
    if env_path:
        return Path(env_path)
    return DEFAULT_DB_PATH


def get_media_dir() -> Path:
    env_media = os.environ.get("CIVICPULSE_MEDIA_DIR")
    if env_media:
        p = Path(env_media)
    else:
        p = MEDIA_DIR
    p.mkdir(parents=True, exist_ok=True)
    return p


@contextmanager
def get_connection() -> Iterator[sqlite3.Connection]:
    db_path = get_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


def hash_password(password: str, salt: str | None = None) -> str:
    actual_salt = salt or secrets.token_hex(16)
    digest = hashlib.sha256(f"{actual_salt}:{password}".encode("utf-8")).hexdigest()
    return f"{actual_salt}${digest}"


def verify_password(password: str, stored_hash: str) -> bool:
    if "$" not in stored_hash:
        return False
    salt, expected = stored_hash.split("$", 1)
    candidate = hashlib.sha256(f"{salt}:{password}".encode("utf-8")).hexdigest()
    return hmac.compare_digest(candidate, expected)


def generate_citizen_alias() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    suffix = "".join(secrets.choice(alphabet) for _ in range(4))
    return f"Citizen #{suffix}"


def _create_seed_redacted_jpeg(
    filename: str,
    title: str,
    subtitle: str,
    bg: tuple[int, int, int],
    accent: tuple[int, int, int],
) -> str:
    media_dir = get_media_dir()
    out_path = media_dir / filename
    if not out_path.exists():
        img = Image.new("RGB", (640, 380), color=bg)
        draw = ImageDraw.Draw(img)
        draw.rectangle([18, 18, 622, 310], outline=accent, width=3)
        draw.rectangle([0, 320, 640, 380], fill=(15, 23, 42))
        draw.rectangle([0, 320, 640, 323], fill=(245, 158, 11))
        draw.text((34, 130), title, fill=accent)
        draw.text((34, 168), subtitle, fill=(226, 232, 240))
        draw.text((16, 344), f"CivicPulse Redacted Media | Bengaluru GBA | {filename}", fill=(248, 250, 252))
        img.save(out_path, format="JPEG", quality=88)
    return f"/media/{filename}"


def append_audit_log(
    conn: sqlite3.Connection,
    ticket_id: int,
    ticket_code: str,
    event_type: str,
    actor_alias: str,
    details: dict[str, Any],
) -> dict[str, Any]:
    """Append a tamper-evident SHA-256 hash-chained entry to audit_logs."""
    now_iso = _iso(_utc_now())
    prev_row = conn.execute(
        "SELECT current_hash FROM audit_logs ORDER BY id DESC LIMIT 1"
    ).fetchone()
    prev_hash = prev_row["current_hash"] if prev_row else "GENESIS"
    details_json = json.dumps(details, sort_keys=True, ensure_ascii=False)

    hash_input = f"{prev_hash}|{ticket_id}|{ticket_code}|{event_type}|{actor_alias}|{details_json}|{now_iso}"
    current_hash = hashlib.sha256(hash_input.encode("utf-8")).hexdigest()

    cursor = conn.execute(
        """
        INSERT INTO audit_logs (
            ticket_id, ticket_code, event_type, actor_alias,
            details_json, prev_hash, current_hash, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            ticket_id,
            ticket_code,
            event_type,
            actor_alias,
            details_json,
            prev_hash,
            current_hash,
            now_iso,
        ),
    )
    row = conn.execute("SELECT * FROM audit_logs WHERE id = ?", (cursor.lastrowid,)).fetchone()
    return dict(row)


def verify_audit_chain(rows: list[dict[str, Any]]) -> bool:
    """Verify SHA-256 prev_hash -> current_hash chain integrity in chronological order."""
    ordered = sorted(rows, key=lambda r: r["id"])
    expected_prev = "GENESIS"
    for row in ordered:
        if row["prev_hash"] != expected_prev:
            return False
        hash_input = (
            f"{row['prev_hash']}|{row['ticket_id']}|{row['ticket_code']}|"
            f"{row['event_type']}|{row['actor_alias']}|{row['details_json']}|{row['created_at']}"
        )
        recomputed = hashlib.sha256(hash_input.encode("utf-8")).hexdigest()
        if row["current_hash"] != recomputed:
            return False
        expected_prev = row["current_hash"]
    return True


def init_db() -> None:
    """Initialize SQLite schema and seed demo Citizen/Authority accounts & Bengaluru tickets."""
    with get_connection() as conn:
        cursor = conn.cursor()

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT NOT NULL,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('CITIZEN', 'AUTHORITY')),
                anonymous_alias TEXT NOT NULL,
                department TEXT,
                gba_corporation TEXT DEFAULT 'Bengaluru West City Corporation',
                created_at TEXT NOT NULL
            )
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS capture_nonces (
                nonce TEXT PRIMARY KEY,
                role TEXT NOT NULL,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                used_at TEXT
            )
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS dlp_contracts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                contract_code TEXT NOT NULL UNIQUE,
                contractor_name TEXT NOT NULL,
                road_corridor TEXT NOT NULL,
                center_lat REAL NOT NULL,
                center_lng REAL NOT NULL,
                radius_meters REAL NOT NULL DEFAULT 250.0,
                warranty_end_date TEXT NOT NULL,
                security_deposit_inr INTEGER NOT NULL
            )
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS civic_tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_code TEXT NOT NULL UNIQUE,
                reporter_user_id INTEGER NOT NULL DEFAULT 1,
                reporter_alias TEXT NOT NULL,
                category TEXT NOT NULL,
                sub_category TEXT NOT NULL,
                description TEXT NOT NULL,
                media_type TEXT NOT NULL DEFAULT 'image',
                media_url TEXT DEFAULT '',
                before_photo_url TEXT DEFAULT '',
                after_media_url TEXT DEFAULT '',
                resolution_note TEXT DEFAULT '',
                latitude REAL NOT NULL,
                longitude REAL NOT NULL,
                gba_corporation TEXT NOT NULL,
                ward_number TEXT DEFAULT '',
                ward_name TEXT NOT NULL,
                department TEXT NOT NULL,
                agency_short_name TEXT NOT NULL,
                helpline TEXT DEFAULT '',
                whatsapp TEXT DEFAULT '',
                portal TEXT DEFAULT '',
                severity_score REAL NOT NULL DEFAULT 7.5,
                urgency TEXT NOT NULL DEFAULT 'High',
                status TEXT NOT NULL DEFAULT 'OPEN',
                report_count INTEGER NOT NULL DEFAULT 1,
                sla_deadline TEXT NOT NULL,
                chronic_rework_flag INTEGER NOT NULL DEFAULT 0,
                dlp_contract_id TEXT DEFAULT '',
                dlp_contractor_name TEXT DEFAULT '',
                under_contractor_warranty INTEGER NOT NULL DEFAULT 0,
                ppe_alert_en TEXT DEFAULT '',
                ppe_alert_kn TEXT DEFAULT '',
                ppe_required_items TEXT DEFAULT '[]',
                ppe_confirmed_by_crew INTEGER NOT NULL DEFAULT 0,
                ppe_confirmed_at TEXT,
                corridor_score REAL NOT NULL DEFAULT 7.5,
                corridor_summary TEXT DEFAULT '',
                fix_sequence_json TEXT DEFAULT '[]',
                capture_mode TEXT NOT NULL DEFAULT 'LIVE_CAMERA',
                capture_nonce TEXT DEFAULT '',
                exif_verified INTEGER NOT NULL DEFAULT 1,
                exif_lat REAL,
                exif_lng REAL,
                after_exif_verified INTEGER NOT NULL DEFAULT 0,
                landmark_verified INTEGER NOT NULL DEFAULT 0,
                ipgrs_draft TEXT DEFAULT '',
                rti_notice TEXT DEFAULT '',
                dlp_notice TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                started_work_at TEXT,
                provisional_at TEXT,
                resolved_at TEXT,
                FOREIGN KEY(reporter_user_id) REFERENCES users(id)
            )
            """
        )

        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ticket_id INTEGER NOT NULL,
                ticket_code TEXT NOT NULL,
                event_type TEXT NOT NULL,
                actor_alias TEXT NOT NULL,
                details_json TEXT NOT NULL,
                prev_hash TEXT NOT NULL,
                current_hash TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """
        )

        now = _utc_now()

        # Seed Demo Accounts if users table is empty
        if cursor.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
            cursor.executemany(
                """
                INSERT INTO users (
                    full_name, email, password_hash, role, anonymous_alias,
                    department, gba_corporation, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        "Ananya Rao",
                        "citizen@civicpulse.in",
                        hash_password("demo123"),
                        "CITIZEN",
                        "Citizen #R7K9",
                        None,
                        "Bengaluru West City Corporation",
                        _iso(now - timedelta(days=30)),
                    ),
                    (
                        "Inspector Karthik Hegde",
                        "officer@bescom.gov.in",
                        hash_password("demo123"),
                        "AUTHORITY",
                        "BESCOM Authority",
                        "BESCOM",
                        "Bengaluru West City Corporation",
                        _iso(now - timedelta(days=30)),
                    ),
                    (
                        "Vikram Deshmukh",
                        "citizen2@civicpulse.in",
                        hash_password("demo123"),
                        "CITIZEN",
                        "Citizen #M4P2",
                        None,
                        "Bengaluru West City Corporation",
                        _iso(now - timedelta(days=25)),
                    ),
                ],
            )

        # Seed active Defect-Liability Period (DLP) contractor warranties
        if cursor.execute("SELECT COUNT(*) FROM dlp_contracts").fetchone()[0] == 0:
            cursor.executemany(
                """
                INSERT INTO dlp_contracts (
                    contract_code, contractor_name, road_corridor,
                    center_lat, center_lng, radius_meters, warranty_end_date, security_deposit_inr
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        "DLP-RRN-2025-09",
                        "M/s Cauvery Infra Projects Pvt. Ltd.",
                        "Ideal Homes / GAT Main Road, Rajarajeshwari Nagar",
                        12.9261,
                        77.5194,
                        250.0,
                        "2027-11-30",
                        4800000,
                    ),
                    (
                        "DLP-IND-2025-04",
                        "M/s Namma Urban Asphalt Works",
                        "100 Feet Road Corridor, Indiranagar",
                        12.9784,
                        77.6408,
                        250.0,
                        "2027-08-15",
                        3500000,
                    ),
                ],
            )

        # Pre-seed Rajarajeshwari Nagar & Bengaluru city-wide dataset
        if cursor.execute("SELECT COUNT(*) FROM civic_tickets").fetchone()[0] == 0:
            img_elec = _create_seed_redacted_jpeg(
                "seed_elec_open.jpg",
                "LIVE HAZARD: Leaning 11kV Pole & Waterlogging",
                "GAT Road, RR Nagar • Faces & Plates Auto-Blurred",
                (30, 41, 59),
                (248, 113, 113),
            )
            img_dlp = _create_seed_redacted_jpeg(
                "seed_dlp_pothole.jpg",
                "ROAD DEFECT: Deep Pothole (DLP Covered)",
                "Ideal Homes Twp, RR Nagar • Faces & Plates Blurred",
                (51, 65, 85),
                (251, 191, 36),
            )
            img_water = _create_seed_redacted_jpeg(
                "seed_water_burst.jpg",
                "BWSSB BURST MAIN: 100m Upstream Erosion",
                "RR Nagar 3rd Stage • Redacted Capture",
                (15, 23, 42),
                (56, 189, 248),
            )
            img_work = _create_seed_redacted_jpeg(
                "seed_swd_work.jpg",
                "UNDER CONSTRUCTION: SWD Culvert Desilting",
                "Beml Layout, RR Nagar • Crew On-Site",
                (69, 26, 3),
                (251, 146, 60),
            )
            img_prov_before = _create_seed_redacted_jpeg(
                "seed_traffic_before.jpg",
                "BEFORE: Traffic Signal Controller Outage",
                "RR Nagar Arch Junction • Citizen Capture",
                (30, 41, 59),
                (248, 113, 113),
            )
            img_prov_after = _create_seed_redacted_jpeg(
                "seed_traffic_after.jpg",
                "AFTER PROOF: Signal Controller Restored",
                "72h Citizen Probation Active • EXIF Verified",
                (6, 78, 59),
                (52, 211, 153),
            )
            img_esc = _create_seed_redacted_jpeg(
                "seed_manhole_esc.jpg",
                "ESCALATED: Chronic Open Manhole Defect",
                "Halagevaderahalli, RR Nagar • SLA Breached",
                (69, 10, 10),
                (252, 165, 165),
            )
            img_solved_before = _create_seed_redacted_jpeg(
                "seed_solved_before.jpg",
                "BEFORE: Feeder Pillar Door Broken",
                "RR Nagar Double Road • Citizen Capture",
                (30, 41, 59),
                (248, 113, 113),
            )
            img_solved_after = _create_seed_redacted_jpeg(
                "seed_solved_after.jpg",
                "VERIFIED SOLVED: Feeder Pillar Locked & Painted",
                "BESCOM West Circle • Landmark Verified",
                (6, 78, 59),
                (52, 211, 153),
            )

            seed_specs = [
                {
                    "code": "CP-1001",
                    "uid": 1,
                    "alias": "Citizen #R7K9",
                    "cat": "Electrical",
                    "sub": "Damaged Electric Pole with Exposed Live Wire & Waterlogging",
                    "desc": "Leaning BESCOM concrete pole with sparking 3-phase service wire overhanging rainwater puddle near Global Academy of Technology gate.",
                    "media_url": img_elec,
                    "before_url": img_elec,
                    "after_url": "",
                    "note": "",
                    "lat": 12.9255,
                    "lng": 77.5186,
                    "sev": 9.4,
                    "urg": "Critical",
                    "status": "OPEN",
                    "rep_cnt": 3,
                    "sla": _iso(now + timedelta(hours=2, minutes=45)),
                    "chronic": 0,
                    "dlp_id": "",
                    "dlp_name": "",
                    "dlp_flag": 0,
                    "ppe_en": "HIGH-VOLTAGE & WATERLOGGING ALERT: De-energize feeder line at nearest BESCOM RMU before approaching. Standing water conducts stray current across 10m radius.",
                    "ppe_kn": "ಹೈ-ವೋಲ್ಟೇಜ್ ಮತ್ತು ನೀರು ನಿಂತಿರುವ ಎಚ್ಚರಿಕೆ: ಹತ್ತಿರದ BESCOM RMU ನಲ್ಲಿ ವಿದ್ಯುತ್ ಸ್ಥಗಿತಗೊಳಿಸಿ ನಂತರವೇ ಹತ್ತಿರ ಹೋಗಿ.",
                    "ppe_items": ["11kV Insulated Rubber Gloves", "Dielectric Safety Boots", "Non-Contact Voltage Tester", "20m Perimeter Barricade Tape"],
                    "ppe_ok": 0,
                    "ppe_at": None,
                    "c_score": 9.1,
                    "c_sum": "Compound Electrocution & Flood Risk across 1 km RR Nagar corridor: Exposed live wire above waterlogged culvert near school zone.",
                    "fix_seq": ["1. BESCOM (1912): Isolate feeder & clamp exposed service wire.", "2. GBA SWD (1533): Clear roadside catch-pit stagnation."],
                    "ipgrs": "",
                    "rti": "",
                    "dlp_notice": "",
                    "created": _iso(now - timedelta(minutes=35)),
                    "started": None,
                    "prov": None,
                    "resolved": None,
                },
                {
                    "code": "CP-1002",
                    "uid": 1,
                    "alias": "Citizen #R7K9",
                    "cat": "Roads",
                    "sub": "DLP-Covered Deep Pothole Cluster",
                    "desc": "Freshly laid asphalt caved in 18cm deep along Ideal Homes Main Road, threatening two-wheelers.",
                    "media_url": img_dlp,
                    "before_url": img_dlp,
                    "after_url": "",
                    "note": "",
                    "lat": 12.9261,
                    "lng": 77.5194,
                    "sev": 8.4,
                    "urg": "High",
                    "status": "OPEN",
                    "rep_cnt": 2,
                    "sla": _iso(now + timedelta(hours=9, minutes=20)),
                    "chronic": 0,
                    "dlp_id": "DLP-RRN-2025-09",
                    "dlp_name": "M/s Cauvery Infra Projects Pvt. Ltd.",
                    "dlp_flag": 1,
                    "ppe_en": "ACTIVE ROADWAY WORK ZONE: Set up 30m upstream reflective cones and wear Class-2 high-visibility gear.",
                    "ppe_kn": "ರಸ್ತೆ ಕಾಮಗಾರಿ ಎಚ್ಚರಿಕೆ: 30 ಮೀಟರ್ ಹಿಂದೆ ಪ್ರತಿಫಲಿತ ಕೋನ್‌ಗಳನ್ನು ಇರಿಸಿ.",
                    "ppe_items": ["Class-2 Reflective Vest", "Steel-Toe Safety Shoes", "30m Traffic Warning Cones"],
                    "ppe_ok": 0,
                    "ppe_at": None,
                    "c_score": 8.9,
                    "c_sum": "Cross-Departmental Correlation (3 hazards in 1 km): Upstream BWSSB water leak (CP-1003) 95m away is eroding the DLP road sub-base.",
                    "fix_seq": ["1. BWSSB (1916): Shut sluice valve & seal burst main (CP-1003).", "2. Contractor M/s Cauvery Infra: Re-lay asphalt under DLP warranty at ₹0 taxpayer cost."],
                    "ipgrs": "",
                    "rti": "",
                    "dlp_notice": "DEFECT-LIABILITY PERIOD (DLP) WARRANTY CLAWBACK NOTICE — ₹0 TAXPAYER COST\nContract: DLP-RRN-2025-09 | Contractor: M/s Cauvery Infra Projects Pvt. Ltd.\nDirective: Defect occurred within active warranty (valid till 2027-11-30). Rectify at zero cost to GBA within 24h or face Security Deposit hold (₹48,00,000).",
                    "created": _iso(now - timedelta(hours=2, minutes=40)),
                    "started": None,
                    "prov": None,
                    "resolved": None,
                },
                {
                    "code": "CP-1003",
                    "uid": 1,
                    "alias": "Citizen #R7K9",
                    "cat": "Water Supply",
                    "sub": "Burst BWSSB Distribution Pipe",
                    "desc": "Pressurized clean water gushing out of damaged valve chamber, flowing downhill onto Ideal Homes road.",
                    "media_url": img_water,
                    "before_url": img_water,
                    "after_url": "",
                    "note": "",
                    "lat": 12.9268,
                    "lng": 77.5189,
                    "sev": 8.8,
                    "urg": "Critical",
                    "status": "OPEN",
                    "rep_cnt": 1,
                    "sla": _iso(now + timedelta(hours=3, minutes=15)),
                    "chronic": 0,
                    "dlp_id": "",
                    "dlp_name": "",
                    "dlp_flag": 0,
                    "ppe_en": "PRESSURIZED MAIN & SUBGRADE EROSION: Isolate BWSSB sluice valve upstream before excavation.",
                    "ppe_kn": "ಒತ್ತಡದ ನೀರಿನ ಪೈಪ್ ಎಚ್ಚರಿಕೆ: ಅಗೆಯುವ ಮೊದಲು BWSSB ವಾಲ್ವ್ ಬಂದ್ ಮಾಡಿ.",
                    "ppe_items": ["Underground Cable Locator", "Waterproof Gumboots", "High-Visibility Vest"],
                    "ppe_ok": 1,
                    "ppe_at": _iso(now - timedelta(minutes=15)),
                    "c_score": 8.9,
                    "c_sum": "Primary upstream cause of adjacent road erosion (CP-1002) 95m downhill.",
                    "fix_seq": ["1. BWSSB (1916): Isolate valve & clamp 150mm main."],
                    "ipgrs": "",
                    "rti": "",
                    "dlp_notice": "",
                    "created": _iso(now - timedelta(minutes=45)),
                    "started": None,
                    "prov": None,
                    "resolved": None,
                },
                {
                    "code": "CP-1004",
                    "uid": 1,
                    "alias": "Citizen #R7K9",
                    "cat": "Sanitation",
                    "sub": "Blocked Stormwater Culvert & Drain",
                    "desc": "Silt-choked stormwater drain causing backflow across Beml Layout 5th Stage crossroad.",
                    "media_url": img_work,
                    "before_url": img_work,
                    "after_url": "",
                    "note": "",
                    "lat": 12.9244,
                    "lng": 77.5172,
                    "sev": 7.4,
                    "urg": "High",
                    "status": "UNDER_CONSTRUCTION",
                    "rep_cnt": 2,
                    "sla": _iso(now + timedelta(hours=6, minutes=10)),
                    "chronic": 0,
                    "dlp_id": "",
                    "dlp_name": "",
                    "dlp_flag": 0,
                    "ppe_en": "TOXIC GAS & FALL HAZARD: Mandatory H2S/Methane gas detector check before manhole entry.",
                    "ppe_kn": "ವಿಷಕಾರಿ ಅನಿಲ ಅಪಾಯ: ಮ್ಯಾನ್‌ಹೋಲ್ ಪ್ರವೇಶಿಸುವ ಮೊದಲು ಅನಿಲ ಪರೀಕ್ಷಕ ಕಡ್ಡಾಯ.",
                    "ppe_items": ["Multi-Gas H2S/CH4 Detector", "Full-Body Safety Harness", "High-Vis Traffic Cones"],
                    "ppe_ok": 1,
                    "ppe_at": _iso(now - timedelta(hours=1)),
                    "c_score": 7.8,
                    "c_sum": "Drainage corridor desilting active; mitigates downstream flooding.",
                    "fix_seq": ["1. GBA SWD Crew: Complete jetting & silt extraction."],
                    "ipgrs": "",
                    "rti": "",
                    "dlp_notice": "",
                    "created": _iso(now - timedelta(hours=3)),
                    "started": _iso(now - timedelta(minutes=50)),
                    "prov": None,
                    "resolved": None,
                },
                {
                    "code": "CP-1005",
                    "uid": 1,
                    "alias": "Citizen #R7K9",
                    "cat": "Traffic",
                    "sub": "Traffic Signal Controller Failure",
                    "desc": "4-way signal blank at RR Nagar Arch junction during evening rush hour.",
                    "media_url": img_prov_before,
                    "before_url": img_prov_before,
                    "after_url": img_prov_after,
                    "note": "Replaced faulty signal relay timer & verified all 4 aspects cycling.",
                    "lat": 12.9275,
                    "lng": 77.5205,
                    "sev": 8.2,
                    "urg": "Critical",
                    "status": "PROVISIONAL_FIX",
                    "rep_cnt": 1,
                    "sla": _iso(now + timedelta(hours=1)),
                    "chronic": 0,
                    "dlp_id": "",
                    "dlp_name": "",
                    "dlp_flag": 0,
                    "ppe_en": "LIVE TRAFFIC JUNCTION HAZARD: Deploy illuminated traffic batons and reflective vest.",
                    "ppe_kn": "ಸಂಚಾರ ಜಂಕ್ಷನ್ ಅಪಾಯ: ಪ್ರತಿಫಲಿತ ಜಾಕೆಟ್ ಮತ್ತು ಬ್ಯಾರಿಕೇಡ್ ಬಳಸಿ.",
                    "ppe_items": ["LED Reflective Vest", "Illuminated Traffic Baton"],
                    "ppe_ok": 1,
                    "ppe_at": _iso(now - timedelta(hours=5)),
                    "c_score": 7.2,
                    "c_sum": "Signal junction restored; under 72-hour public citizen probation.",
                    "fix_seq": ["1. Traffic Engineering Cell: Monitor 72h uptime."],
                    "ipgrs": "",
                    "rti": "",
                    "dlp_notice": "",
                    "created": _iso(now - timedelta(hours=8)),
                    "started": _iso(now - timedelta(hours=5)),
                    "prov": _iso(now - timedelta(hours=3)),
                    "resolved": None,
                },
                {
                    "code": "CP-1006",
                    "uid": 1,
                    "alias": "Citizen #R7K9",
                    "cat": "Sanitation",
                    "sub": "Open Manhole (Chronic Rework)",
                    "desc": "Missing cast-iron manhole cover on Halagevaderahalli crossroad — second failure within 45 days.",
                    "media_url": img_esc,
                    "before_url": img_esc,
                    "after_url": "",
                    "note": "",
                    "lat": 12.9238,
                    "lng": 77.5199,
                    "sev": 9.6,
                    "urg": "Critical",
                    "status": "ESCALATED",
                    "rep_cnt": 4,
                    "sla": _iso(now - timedelta(hours=1, minutes=40)),
                    "chronic": 1,
                    "dlp_id": "",
                    "dlp_name": "",
                    "dlp_flag": 0,
                    "ppe_en": "TOXIC GAS & FALL HAZARD: Mandatory H2S/Methane gas detector check before manhole entry.",
                    "ppe_kn": "ವಿಷಕಾರಿ ಅನಿಲ ಮತ್ತು ಬೀಳುವ ಅಪಾಯ: ಅನಿಲ ಪರೀಕ್ಷಕ ಕಡ್ಡಾಯ.",
                    "ppe_items": ["Multi-Gas H2S/CH4 Detector", "Full-Body Safety Harness", "Heavy-Duty Steel Barricade"],
                    "ppe_ok": 0,
                    "ppe_at": None,
                    "c_score": 9.3,
                    "c_sum": "SLA Breached & Repeat-Offender Infrastructure Defect within 15m of prior closure.",
                    "fix_seq": ["1. GBA Commissioner Escalation: Install heavy-duty SFRC frame & cover immediately."],
                    "ipgrs": "KARNATAKA IPGRS STATUTORY ESCALATION — REF CP-1006\nTo: Chief Commissioner, Bengaluru West City Corporation\nSubject: SLA Breach & Chronic Rework Open Manhole at Ward #23 Rajarajeshwari Nagara (12.9238, 77.5199).",
                    "rti": "RTI ACT 2005 — SECTION 6(1) STATUTORY NOTICE (CP-1006)\nTo: PIO, Bengaluru West City Corporation\nRequest: Certified work-order records & contractor accountability report for 12.9238, 77.5199.",
                    "dlp_notice": "",
                    "created": _iso(now - timedelta(hours=6)),
                    "started": None,
                    "prov": None,
                    "resolved": None,
                },
                {
                    "code": "CP-1007",
                    "uid": 1,
                    "alias": "Citizen #R7K9",
                    "cat": "Electrical",
                    "sub": "Streetlight Feeder Pillar Restored",
                    "desc": "Broken feeder pillar door with exposed MCBs near RR Nagar Double Road park.",
                    "media_url": img_solved_before,
                    "before_url": img_solved_before,
                    "after_url": img_solved_after,
                    "note": "Fitted weatherproof steel door, padlocked, and tested earth leakage relay.",
                    "lat": 12.9282,
                    "lng": 77.5168,
                    "sev": 7.0,
                    "urg": "High",
                    "status": "SOLVED",
                    "rep_cnt": 1,
                    "sla": _iso(now - timedelta(days=3)),
                    "chronic": 0,
                    "dlp_id": "",
                    "dlp_name": "",
                    "dlp_flag": 0,
                    "ppe_en": "HIGH-VOLTAGE CABINET: Use insulated gloves & lockout tag.",
                    "ppe_kn": "ವಿದ್ಯುತ್ ಪೆಟ್ಟಿಗೆ ಸುರಕ್ಷತೆ: ನಿರೋಧಕ ಕೈಗವಸು ಬಳಸಿ.",
                    "ppe_items": ["Insulated Gloves", "Lockout Tag"],
                    "ppe_ok": 1,
                    "ppe_at": _iso(now - timedelta(days=4)),
                    "c_score": 6.4,
                    "c_sum": "Verified closed after 72-hour public probation with zero citizen vetoes.",
                    "fix_seq": ["Closed & verified."],
                    "ipgrs": "",
                    "rti": "",
                    "dlp_notice": "",
                    "created": _iso(now - timedelta(days=4)),
                    "started": _iso(now - timedelta(days=4) + timedelta(hours=1)),
                    "prov": _iso(now - timedelta(days=3, hours=12)),
                    "resolved": _iso(now - timedelta(hours=12)),
                },
                {
                    "code": "CP-1000",
                    "uid": 1,
                    "alias": "Citizen #R7K9",
                    "cat": "Roads",
                    "sub": "Historical Patchwork (20d ago)",
                    "desc": "Prior road patch near Beml 3rd Stage cross (used for 15m/60d Chronic Rework detection).",
                    "media_url": img_solved_before,
                    "before_url": img_solved_before,
                    "after_url": img_solved_after,
                    "note": "Patched and closed 20 days ago.",
                    "lat": 12.9249,
                    "lng": 77.5178,
                    "sev": 6.5,
                    "urg": "Medium",
                    "status": "SOLVED",
                    "rep_cnt": 1,
                    "sla": _iso(now - timedelta(days=19)),
                    "chronic": 0,
                    "dlp_id": "",
                    "dlp_name": "",
                    "dlp_flag": 0,
                    "ppe_en": "Standard roadway PPE.",
                    "ppe_kn": "ಪ್ರಮಾಣಿತ ರಸ್ತೆ ಸುರಕ್ಷತಾ ಕವಚ.",
                    "ppe_items": ["Reflective Vest"],
                    "ppe_ok": 1,
                    "ppe_at": _iso(now - timedelta(days=20)),
                    "c_score": 5.0,
                    "c_sum": "Historical closed baseline.",
                    "fix_seq": ["Closed."],
                    "ipgrs": "",
                    "rti": "",
                    "dlp_notice": "",
                    "created": _iso(now - timedelta(days=21)),
                    "started": _iso(now - timedelta(days=20, hours=12)),
                    "prov": _iso(now - timedelta(days=20)),
                    "resolved": _iso(now - timedelta(days=17)),
                },
                # Ticket by Demo Citizen #R7K9 OUTSIDE 1 km of RR Nagar (Indiranagar) -> filtered out on 1km RR Nagar citizen map, visible to Authority
                {
                    "code": "CP-1008",
                    "uid": 1,
                    "alias": "Citizen #R7K9",
                    "cat": "Roads",
                    "sub": "Indiranagar 100ft Rd Asphalt Sinkage",
                    "desc": "Severe pavement settlement outside Indiranagar metro station (>10km from RR Nagar).",
                    "media_url": img_dlp,
                    "before_url": img_dlp,
                    "after_url": "",
                    "note": "",
                    "lat": 12.9784,
                    "lng": 77.6408,
                    "sev": 8.1,
                    "urg": "High",
                    "status": "OPEN",
                    "rep_cnt": 1,
                    "sla": _iso(now + timedelta(hours=10)),
                    "chronic": 0,
                    "dlp_id": "DLP-IND-2025-04",
                    "dlp_name": "M/s Namma Urban Asphalt Works",
                    "dlp_flag": 1,
                    "ppe_en": "ACTIVE ROADWAY WORK ZONE: Set up 30m upstream cones.",
                    "ppe_kn": "ರಸ್ತೆ ಕಾಮಗಾರಿ ಎಚ್ಚರಿಕೆ: ಸುರಕ್ಷತಾ ಕೋನ್ ಇರಿಸಿ.",
                    "ppe_items": ["Class-2 Reflective Vest", "Traffic Cones"],
                    "ppe_ok": 0,
                    "ppe_at": None,
                    "c_score": 7.9,
                    "c_sum": "Indiranagar East Zone DLP corridor defect.",
                    "fix_seq": ["1. Contractor M/s Namma Urban Asphalt Works: Re-level paving."],
                    "ipgrs": "",
                    "rti": "",
                    "dlp_notice": "DLP WARRANTY CLAWBACK — Contract DLP-IND-2025-04.",
                    "created": _iso(now - timedelta(hours=2)),
                    "started": None,
                    "prov": None,
                    "resolved": None,
                },
                # Ticket by ANOTHER citizen (#M4P2) inside RR Nagar 1km -> NEVER visible to Demo Citizen, ALWAYS visible to Authority!
                {
                    "code": "CP-1009",
                    "uid": 3,
                    "alias": "Citizen #M4P2",
                    "cat": "Sanitation",
                    "sub": "Overflowing Waste Transfer Point",
                    "desc": "Uncollected commercial waste pile near RR Nagar 3rd Stage Bus Stop (reported by another citizen).",
                    "media_url": img_work,
                    "before_url": img_work,
                    "after_url": "",
                    "note": "",
                    "lat": 12.9259,
                    "lng": 77.5181,
                    "sev": 6.8,
                    "urg": "Medium",
                    "status": "OPEN",
                    "rep_cnt": 1,
                    "sla": _iso(now + timedelta(hours=7)),
                    "chronic": 0,
                    "dlp_id": "",
                    "dlp_name": "",
                    "dlp_flag": 0,
                    "ppe_en": "SANITATION BIO-HAZARD: Wear puncture-resistant gloves & N95 mask.",
                    "ppe_kn": "ಸ್ವಚ್ಛತಾ ಸುರಕ್ಷತೆ: ಕೈಗವಸು ಮತ್ತು ಮಾಸ್ಕ್ ಧರಿಸಿ.",
                    "ppe_items": ["Nitrile Gloves", "N95 Mask"],
                    "ppe_ok": 0,
                    "ppe_at": None,
                    "c_score": 6.9,
                    "c_sum": "Local SWM clearance required within RR Nagar Ward #23.",
                    "fix_seq": ["1. GBA SWM Auto-Tipper: Clear & sanitize transfer point."],
                    "ipgrs": "",
                    "rti": "",
                    "dlp_notice": "",
                    "created": _iso(now - timedelta(hours=1)),
                    "started": None,
                    "prov": None,
                    "resolved": None,
                },
            ]

            for s in seed_specs:
                j = resolve_jurisdiction(s["lat"], s["lng"], s["cat"])
                cur = cursor.execute(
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
                    ) VALUES (?, ?, ?, ?, ?, ?, 'image', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'LIVE_CAMERA', 'SEED_NONCE', 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        s["code"],
                        s["uid"],
                        s["alias"],
                        s["cat"],
                        s["sub"],
                        s["desc"],
                        s["media_url"],
                        s["before_url"],
                        s["after_url"],
                        s["note"],
                        s["lat"],
                        s["lng"],
                        j.get("gba_corporation") or "Bengaluru West City Corporation",
                        str(j.get("ward_number") or ""),
                        j.get("ward_name") or "Rajarajeshwari Nagara",
                        j.get("department") or "GBA",
                        j.get("agency_short_name") or "GBA",
                        j.get("circle_helpline") or j.get("helpline") or "1533",
                        j.get("whatsapp") or "",
                        j.get("portal") or j.get("official_directory") or "",
                        s["sev"],
                        s["urg"],
                        s["status"],
                        s["rep_cnt"],
                        s["sla"],
                        s["chronic"],
                        s["dlp_id"],
                        s["dlp_name"],
                        s["dlp_flag"],
                        s["ppe_en"],
                        s["ppe_kn"],
                        json.dumps(s["ppe_items"], ensure_ascii=False),
                        s["ppe_ok"],
                        s["ppe_at"],
                        s["c_score"],
                        s["c_sum"],
                        json.dumps(s["fix_seq"], ensure_ascii=False),
                        s["lat"],
                        s["lng"],
                        1 if s["status"] in {"PROVISIONAL_FIX", "SOLVED"} else 0,
                        1 if s["status"] in {"PROVISIONAL_FIX", "SOLVED"} else 0,
                        s["ipgrs"],
                        s["rti"],
                        s["dlp_notice"],
                        s["created"],
                        s["started"],
                        s["prov"],
                        s["resolved"],
                    ),
                )
                append_audit_log(
                    conn,
                    cur.lastrowid,
                    s["code"],
                    "EXIF_GPS_VERIFIED",
                    s["alias"],
                    {
                        "category": s["cat"],
                        "ward_name": j.get("ward_name"),
                        "exif_lat": s["lat"],
                        "exif_lng": s["lng"],
                        "status": s["status"],
                    },
                )
