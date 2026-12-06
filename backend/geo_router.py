from __future__ import annotations

import json
import logging
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from shapely.geometry import Point, shape
from shapely.prepared import prep

logger = logging.getLogger("civicpulse.geo_router")

DATA_DIR = Path(__file__).resolve().parent / "data"
WARDS_GEOJSON_PATH = DATA_DIR / "gba_wards.geojson"
CORPS_GEOJSON_PATH = DATA_DIR / "gba_corporations.geojson"
DEPARTMENTS_PATH = DATA_DIR / "departments.json"

CORPORATION_FULL_NAMES: dict[str, str] = {
    "Central": "Bengaluru Central City Corporation",
    "East": "Bengaluru East City Corporation",
    "North": "Bengaluru North City Corporation",
    "South": "Bengaluru South City Corporation",
    "West": "Bengaluru West City Corporation",
}


@lru_cache(maxsize=1)
def _load_wards_index() -> list[tuple[Any, dict[str, Any]]]:
    if not WARDS_GEOJSON_PATH.exists():
        return []
    raw = json.loads(WARDS_GEOJSON_PATH.read_text(encoding="utf-8"))
    indexed: list[tuple[Any, dict[str, Any]]] = []
    for feat in raw.get("features", []):
        geom = feat.get("geometry")
        if not geom:
            continue
        try:
            indexed.append((prep(shape(geom)), feat.get("properties") or {}))
        except Exception as exc:
            logger.warning("Skipping invalid ward geometry: %s", exc)
    return indexed


@lru_cache(maxsize=1)
def _load_corporations_index() -> list[tuple[Any, dict[str, Any]]]:
    if not CORPS_GEOJSON_PATH.exists():
        return []
    raw = json.loads(CORPS_GEOJSON_PATH.read_text(encoding="utf-8"))
    indexed: list[tuple[Any, dict[str, Any]]] = []
    for feat in raw.get("features", []):
        geom = feat.get("geometry")
        if not geom:
            continue
        try:
            indexed.append((prep(shape(geom)), feat.get("properties") or {}))
        except Exception as exc:
            logger.warning("Skipping invalid corporation geometry: %s", exc)
    return indexed


@lru_cache(maxsize=1)
def _load_departments() -> dict[str, Any]:
    if not DEPARTMENTS_PATH.exists():
        return {"agencies": {}, "keyword_rules": [], "default_agency_id": "gba_roads"}
    return json.loads(DEPARTMENTS_PATH.read_text(encoding="utf-8"))


def _extract_short_corporation(full_name: str) -> Optional[str]:
    for short in CORPORATION_FULL_NAMES:
        if short.lower() in full_name.lower():
            return short
    return None


def resolve_department(category: str, corporation_short: Optional[str] = None) -> dict[str, Any]:
    """Map an issue category string to the responsible Bengaluru civic agency & contact details."""
    config = _load_departments()
    agencies: dict[str, Any] = config.get("agencies", {})
    normalized = (category or "").strip().lower()

    matched_agency: Optional[dict[str, Any]] = None

    for agency in agencies.values():
        cats = [c.lower() for c in agency.get("categories", [])]
        if normalized in cats:
            matched_agency = agency
            break

    if matched_agency is None:
        for rule in config.get("keyword_rules", []):
            if any(kw in normalized for kw in rule.get("keywords", [])):
                matched_agency = agencies.get(rule.get("agency_id"))
                if matched_agency:
                    break

    if matched_agency is None:
        default_id = config.get("default_agency_id", "gba_roads")
        matched_agency = agencies.get(default_id, {})

    circle_helplines = matched_agency.get("circle_helplines") or {}
    circle_helpline = circle_helplines.get(corporation_short) if corporation_short else None

    return {
        "agency_id": matched_agency.get("id", "gba_roads"),
        "canonical_category": matched_agency.get("canonical_category", "Roads"),
        "department": matched_agency.get("department", "GBA Engineering & Road Infrastructure"),
        "agency_short_name": matched_agency.get("short_name", "GBA"),
        "helpline": matched_agency.get("helpline", "1533"),
        "whatsapp": matched_agency.get("whatsapp"),
        "portal": matched_agency.get("portal"),
        "official_directory": matched_agency.get("official_directory"),
        "circle_helpline": circle_helpline,
        "circle_helplines": circle_helplines or None,
    }


def resolve_jurisdiction(lat: float, lng: float, category: str = "Roads") -> dict[str, Any]:
    """Perform defensive point-in-polygon lookup on Bengaluru GBA 369 wards & 5 corporations."""
    try:
        point = Point(float(lng), float(lat))
    except Exception as exc:
        logger.warning("Invalid coordinates for resolve_jurisdiction (%s, %s): %s", lat, lng, exc)
        dept = resolve_department(category, None)
        return {
            "latitude": 12.9716,
            "longitude": 77.5946,
            "category": category,
            "inside_gba": False,
            "match_source": "fallback",
            "gba_corporation": "Greater Bengaluru Authority (GBA)",
            "corporation_short": None,
            "corporation_kn": None,
            "ward_number": None,
            "ward_name": "Bengaluru Central",
            "ward_name_kn": None,
            "zone_name": None,
            "assembly": None,
            "ro_division": None,
            **dept,
        }

    ward_props: Optional[dict[str, Any]] = None
    for prepared_geom, props in _load_wards_index():
        try:
            if prepared_geom.covers(point):
                ward_props = props
                break
        except Exception as exc:
            logger.warning("Polygon check error in gba_wards: %s", exc)

    if ward_props is not None:
        corp_short = (ward_props.get("Corporation") or "").strip() or None
        gba_corporation = CORPORATION_FULL_NAMES.get(
            corp_short or "",
            f"Bengaluru {corp_short} City Corporation" if corp_short else "Greater Bengaluru Authority (GBA)",
        )
        dept = resolve_department(category, corp_short)
        return {
            "latitude": round(float(lat), 6),
            "longitude": round(float(lng), 6),
            "category": category,
            "inside_gba": True,
            "match_source": "gba_wards",
            "gba_corporation": gba_corporation,
            "corporation_short": corp_short,
            "corporation_kn": ward_props.get("corporation_kn"),
            "ward_number": ward_props.get("ward_id"),
            "ward_name": ward_props.get("ward_name"),
            "ward_name_kn": ward_props.get("ward_name_kn"),
            "zone_name": ward_props.get("zone_name"),
            "assembly": ward_props.get("Assembly"),
            "ro_division": ward_props.get("RO_Division"),
            **dept,
        }

    corp_props: Optional[dict[str, Any]] = None
    for prepared_geom, props in _load_corporations_index():
        try:
            if prepared_geom.covers(point):
                corp_props = props
                break
        except Exception as exc:
            logger.warning("Polygon check error in gba_corporations: %s", exc)

    if corp_props is not None:
        gba_corporation = corp_props.get("namecol") or "Greater Bengaluru Authority (GBA)"
        corp_short = _extract_short_corporation(gba_corporation)
        dept = resolve_department(category, corp_short)
        return {
            "latitude": round(float(lat), 6),
            "longitude": round(float(lng), 6),
            "category": category,
            "inside_gba": True,
            "match_source": "gba_corporations",
            "gba_corporation": gba_corporation,
            "corporation_short": corp_short,
            "corporation_kn": None,
            "ward_number": None,
            "ward_name": "GBA Corporation Boundary",
            "ward_name_kn": None,
            "zone_name": None,
            "assembly": None,
            "ro_division": None,
            **dept,
        }

    dept = resolve_department(category, None)
    return {
        "latitude": round(float(lat), 6),
        "longitude": round(float(lng), 6),
        "category": category,
        "inside_gba": False,
        "match_source": "outside_gba",
        "gba_corporation": "Outside Greater Bengaluru Authority (GBA)",
        "corporation_short": None,
        "corporation_kn": None,
        "ward_number": None,
        "ward_name": "Outside GBA Limits",
        "ward_name_kn": None,
        "zone_name": None,
        "assembly": None,
        "ro_division": None,
        **dept,
    }


def resolve_area_name(lat: float, lng: float, ward_name: Optional[str] = None) -> str:
    """Resolve user-friendly Bengaluru area tag (e.g., RR Nagar, Kengeri, Banashankari) from coords & ward."""
    try:
        flat, flng = float(lat), float(lng)
    except Exception:
        flat, flng = 12.9255, 77.5186

    # RR Nagar / Ideal Homes / GAT stage anchor radius (~2.5 km)
    if abs(flat - 12.9255) <= 0.025 and abs(flng - 77.5186) <= 0.025:
        return "RR Nagar"
    if abs(flat - 12.9784) <= 0.02 and abs(flng - 77.6408) <= 0.02:
        return "Indiranagar"
    if abs(flat - 12.9081) <= 0.025 and abs(flng - 77.4847) <= 0.025:
        return "Kengeri"

    w = (ward_name or "").strip()
    wl = w.lower()
    if any(k in wl for k in ("rajarajeshwari", "rr nagar", "ideal homes", "gattigere")):
        return "RR Nagar"
    for known in ("Kengeri", "Uttarahalli", "Banashankari", "Indiranagar", "Jayanagar", "Koramangala", "Yelahanka", "Whitefield", "Malleshwaram", "Hebbal"):
        if known.lower() in wl:
            return known
    return w if w and w not in ("Bengaluru Ward", "GBA Corporation Boundary") else "RR Nagar"
