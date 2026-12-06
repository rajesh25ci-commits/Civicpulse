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

from backend.geo_router import resolve_area_name, resolve_jurisdiction

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = BASE_DIR / "civicpulse.db"
DEFAULT_UPLOADS_DIR = BASE_DIR / "backend" / "media"


def get_db_path() -> Path:
    env_path = os.environ.get("CIVICPULSE_DB_PATH")
    if env_path:
        return Path(env_path)
    return DEFAULT_DB_PATH


def get_uploads_dir() -> Path:
    env_uploads = os.environ.get("CIVICPULSE_UPLOADS_DIR") or os.environ.get("CIVICPULSE_MEDIA_DIR")
    p = Path(env_uploads) if env_uploads else DEFAULT_UPLOADS_DIR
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
    uploads_dir = get_uploads_dir()
    out_path = uploads_dir / filename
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


def _ensure_user_columns(cursor: sqlite3.Cursor) -> None:
    """Safely migrate existing users columns if DB predates latest RBAC schema."""
    existing_cols = {
        row[1] for row in cursor.execute("PRAGMA table_info(users)").fetchall()
    }
    if "authority_tier" not in existing_cols:
        cursor.execute("ALTER TABLE users ADD COLUMN authority_tier INTEGER NOT NULL DEFAULT 0")
    cursor.execute(
        "UPDATE users SET authority_tier = 4 WHERE role = 'AUTHORITY' AND (authority_tier IS NULL OR authority_tier = 0)"
    )


def _ensure_ticket_columns(cursor: sqlite3.Cursor) -> None:
    """Safely migrate existing civic_tickets columns if DB predates latest schema."""
    existing_cols = {
        row[1] for row in cursor.execute("PRAGMA table_info(civic_tickets)").fetchall()
    }
    migrations = {
        "reporter_user_id": "INTEGER NOT NULL DEFAULT 1",
        "before_image_url": "TEXT DEFAULT ''",
        "faces_blurred_count": "INTEGER NOT NULL DEFAULT 0",
        "plates_blurred_count": "INTEGER NOT NULL DEFAULT 0",
        "privacy_verified": "INTEGER NOT NULL DEFAULT 1",
        "media_purged": "INTEGER NOT NULL DEFAULT 0",
        "evidence_photos": "TEXT DEFAULT '[]'",
        "area_name": "TEXT NOT NULL DEFAULT 'RR Nagar'",
        "vote_count": "INTEGER NOT NULL DEFAULT 1",
        "voter_ids_json": "TEXT NOT NULL DEFAULT '[]'",
        "corroborating_media_json": "TEXT NOT NULL DEFAULT '[]'",
        "escalation_level": "INTEGER NOT NULL DEFAULT 1",
        "escalation_reason": "TEXT NOT NULL DEFAULT ''",
        "payment_frozen": "INTEGER NOT NULL DEFAULT 0",
        "aee_warning_issued": "INTEGER NOT NULL DEFAULT 0",
        "zonal_show_cause_issued": "INTEGER NOT NULL DEFAULT 0",
        "contractor_blacklist_flagged": "INTEGER NOT NULL DEFAULT 0",
    }
    for col, col_def in migrations.items():
        if col not in existing_cols:
            cursor.execute(f"ALTER TABLE civic_tickets ADD COLUMN {col} {col_def}")

    # Backfill before_image_url from before_photo_url if empty
    cursor.execute(
        "UPDATE civic_tickets SET before_image_url = before_photo_url WHERE (before_image_url IS NULL OR before_image_url = '') AND before_photo_url != ''"
    )
    # Backfill evidence_photos array with initial before_image_url if empty
    cursor.execute(
        "UPDATE civic_tickets SET evidence_photos = json_array(before_image_url) "
        "WHERE (evidence_photos IS NULL OR evidence_photos = '' OR evidence_photos = '[]') "
        "AND before_image_url IS NOT NULL AND before_image_url != ''"
    )
    cursor.execute(
        "UPDATE civic_tickets SET corroborating_media_json = evidence_photos "
        "WHERE (corroborating_media_json IS NULL OR corroborating_media_json = '' OR corroborating_media_json = '[]') "
        "AND evidence_photos IS NOT NULL AND evidence_photos != '[]'"
    )
    # Backfill initial voter_ids_json from reporter_alias if empty
    rows = cursor.execute(
        "SELECT id, reporter_alias, created_at, latitude, longitude, ward_name, area_name, voter_ids_json FROM civic_tickets"
    ).fetchall()
    for row in rows:
        updates = []
        params: list[Any] = []
        if not row["voter_ids_json"] or row["voter_ids_json"] == "[]":
            updates.append("voter_ids_json = ?")
            params.append(json.dumps([{"citizen_id": row["reporter_alias"], "voted_at": row["created_at"]}]))
        resolved_area = resolve_area_name(row["latitude"], row["longitude"], row["ward_name"])
        if not row["area_name"] or (row["area_name"] == "RR Nagar" and resolved_area != "RR Nagar"):
            updates.append("area_name = ?")
            params.append(resolved_area)
        if updates:
            params.append(row["id"])
            cursor.execute(f"UPDATE civic_tickets SET {', '.join(updates)} WHERE id = ?", params)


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


def rechain_audit_logs(conn: sqlite3.Connection) -> None:
    """Recompute prev_hash -> current_hash chain after removing an accidental ticket's logs."""
    rows = conn.execute("SELECT * FROM audit_logs ORDER BY id ASC").fetchall()
    prev_hash = "GENESIS"
    for row in rows:
        hash_input = (
            f"{prev_hash}|{row['ticket_id']}|{row['ticket_code']}|"
            f"{row['event_type']}|{row['actor_alias']}|{row['details_json']}|{row['created_at']}"
        )
        new_hash = hashlib.sha256(hash_input.encode("utf-8")).hexdigest()
        conn.execute(
            "UPDATE audit_logs SET prev_hash = ?, current_hash = ? WHERE id = ?",
            (prev_hash, new_hash, row["id"]),
        )
        prev_hash = new_hash


def init_db() -> None:
    """Initialize SQLite schema, migrate columns safely, and seed demo accounts & Bengaluru tickets."""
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
                authority_tier INTEGER NOT NULL DEFAULT 0,
                anonymous_alias TEXT NOT NULL,
                department TEXT,
                gba_corporation TEXT DEFAULT 'Bengaluru West City Corporation',
                created_at TEXT NOT NULL
            )
            """
        )
        _ensure_user_columns(cursor)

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
            CREATE TABLE IF NOT EXISTS email_otps (
                email TEXT PRIMARY KEY,
                otp_hash TEXT NOT NULL,
                full_name TEXT DEFAULT '',
                role TEXT DEFAULT 'CITIZEN',
                verified INTEGER NOT NULL DEFAULT 0,
                verification_token TEXT DEFAULT '',
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL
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
                before_image_url TEXT DEFAULT '',
                after_media_url TEXT DEFAULT '',
                resolution_note TEXT DEFAULT '',
                faces_blurred_count INTEGER NOT NULL DEFAULT 0,
                plates_blurred_count INTEGER NOT NULL DEFAULT 0,
                privacy_verified INTEGER NOT NULL DEFAULT 1,
                media_purged INTEGER NOT NULL DEFAULT 0,
                evidence_photos TEXT DEFAULT '[]',
                area_name TEXT NOT NULL DEFAULT 'RR Nagar',
                vote_count INTEGER NOT NULL DEFAULT 1,
                voter_ids_json TEXT NOT NULL DEFAULT '[]',
                corroborating_media_json TEXT NOT NULL DEFAULT '[]',
                escalation_level INTEGER NOT NULL DEFAULT 1,
                escalation_reason TEXT NOT NULL DEFAULT '',
                payment_frozen INTEGER NOT NULL DEFAULT 0,
                aee_warning_issued INTEGER NOT NULL DEFAULT 0,
                zonal_show_cause_issued INTEGER NOT NULL DEFAULT 0,
                contractor_blacklist_flagged INTEGER NOT NULL DEFAULT 0,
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
        _ensure_ticket_columns(cursor)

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

        demo_accounts = [
            (
                "Ananya Rao",
                "citizen@civicpulse.in",
                hash_password("demo123"),
                "CITIZEN",
                0,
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
                4,
                "BESCOM Authority (Tier 4)",
                "BESCOM",
                "Bengaluru West City Corporation",
                _iso(now - timedelta(days=30)),
            ),
            (
                "Vikram Deshmukh",
                "citizen2@civicpulse.in",
                hash_password("demo123"),
                "CITIZEN",
                0,
                "Citizen #M4P2",
                None,
                "Bengaluru West City Corporation",
                _iso(now - timedelta(days=25)),
            ),
            (
                "JE Ramesh Gowda (Ward Field Engineer)",
                "je.rrnagar@gba.gov.in",
                hash_password("demo123"),
                "AUTHORITY",
                1,
                "GBA Tier 1 Field Engineer",
                "GBA",
                "Bengaluru West City Corporation",
                _iso(now - timedelta(days=20)),
            ),
            (
                "AEE Kavitha Rao (Sub-Division AEE)",
                "aee.west@gba.gov.in",
                hash_password("demo123"),
                "AUTHORITY",
                2,
                "GBA Tier 2 Sub-Division AEE",
                "GBA",
                "Bengaluru West City Corporation",
                _iso(now - timedelta(days=20)),
            ),
            (
                "JC Arvind Shetty (Zonal Joint Commissioner)",
                "jc.west@gba.gov.in",
                hash_password("demo123"),
                "AUTHORITY",
                3,
                "GBA Tier 3 Zonal Commissioner",
                "GBA",
                "Bengaluru West City Corporation",
                _iso(now - timedelta(days=20)),
            ),
            (
                "Chief Commissioner M. Deepa (GBA)",
                "commissioner@gba.gov.in",
                hash_password("demo123"),
                "AUTHORITY",
                4,
                "GBA Tier 4 Chief Commissioner",
                "GBA",
                "Bengaluru Central City Corporation",
                _iso(now - timedelta(days=20)),
            ),
        ]
        cursor.executemany(
            """
            INSERT OR IGNORE INTO users (
                full_name, email, password_hash, role, authority_tier, anonymous_alias,
                department, gba_corporation, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            demo_accounts,
        )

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

        # No dummy/mock tickets are seeded: Authority Command reflects live Citizen submissions only.
