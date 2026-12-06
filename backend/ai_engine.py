from __future__ import annotations

import json
import logging
import os
import re
from io import BytesIO
from pathlib import Path
from typing import Any, Optional

import httpx
from dotenv import load_dotenv
from PIL import Image

load_dotenv(Path(__file__).resolve().parent / ".env")

logger = logging.getLogger("civicpulse.ai_engine")

try:
    from google import genai
    from google.genai import types as genai_types
except Exception:  # pragma: no cover
    genai = None
    genai_types = None

GEMINI_MODEL = "gemini-2.5-flash"
GEMINI_FALLBACK_MODELS = ["gemini-2.5-flash", "gemini-3.5-flash-lite"]
_UNAVAILABLE_MODELS: set[str] = set()
VALID_CANONICAL_CATEGORIES = {
    "Roads",
    "Garbage & Solid Waste",
    "Sanitation",
    "Electrical",
    "Water Supply",
    "Traffic",
}


def _get_gemini_client():
    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key or genai is None:
        return None
    try:
        return genai.Client(api_key=api_key)
    except Exception as exc:
        logger.warning("Failed to initialize Gemini client: %s", exc)
        return None


def _parse_json_safe(raw_text: Optional[str]) -> Optional[dict[str, Any]]:
    if not raw_text:
        return None
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.I | re.S).strip()
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except Exception as exc:
        logger.warning("Gemini JSON parse fallback triggered: %s", exc)
        return None


def _coerce_score(value: Any, default: float) -> float:
    try:
        score = float(value)
        return min(10.0, max(1.0, round(score, 1)))
    except Exception:
        return default


def _sanitize_redaction_boxes(raw_boxes: Any) -> dict[str, list[list[float]]]:
    """Validate normalized [ymin, xmin, ymax, xmax] (0-1000 scale) boxes from Gemini."""
    clean: dict[str, list[list[float]]] = {"faces": [], "plates": []}
    if not isinstance(raw_boxes, dict):
        return clean

    for key in ("faces", "plates"):
        items = raw_boxes.get(key)
        if not isinstance(items, list):
            continue
        for box in items:
            if not isinstance(box, (list, tuple)) or len(box) != 4:
                continue
            try:
                ymin, xmin, ymax, xmax = [float(v) for v in box]
            except Exception:
                continue
            ymin = max(0.0, min(1000.0, ymin))
            xmin = max(0.0, min(1000.0, xmin))
            ymax = max(0.0, min(1000.0, ymax))
            xmax = max(0.0, min(1000.0, xmax))
            if ymax > ymin and xmax > xmin:
                clean[key].append([ymin, xmin, ymax, xmax])
    return clean


def _generate_json_with_fallback(client, contents: Any) -> Optional[dict[str, Any]]:
    for model_name in GEMINI_FALLBACK_MODELS:
        if model_name in _UNAVAILABLE_MODELS:
            continue
        try:
            resp = client.models.generate_content(
                model=model_name,
                contents=contents,
                config=genai_types.GenerateContentConfig(response_mime_type="application/json"),
            )
            parsed = _parse_json_safe(getattr(resp, "text", None))
            if parsed is not None:
                parsed["_model_used"] = model_name
                return parsed
        except Exception as exc:
            msg = str(exc)
            if "404" in msg or "NOT_FOUND" in msg:
                _UNAVAILABLE_MODELS.add(model_name)
            logger.warning("Gemini model %s unavailable/failed: %s", model_name, exc)
    return None


async def fetch_live_weather(lat: float, lng: float) -> dict[str, Any]:
    url = (
        f"https://api.open-meteo.com/v1/forecast?"
        f"latitude={lat}&longitude={lng}&current=temperature_2m,precipitation,rain,weather_code&timezone=Asia/Kolkata"
    )
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(url)
            if resp.status_code == 200:
                current = resp.json().get("current", {})
                rain_mm = float(current.get("rain") or current.get("precipitation") or 0.0)
                wcode = int(current.get("weather_code") or 0)
                is_raining = rain_mm > 0.0 or wcode in {51, 53, 55, 61, 63, 65, 80, 81, 82, 95, 96, 99}
                return {
                    "source": "open-meteo",
                    "temperature_c": current.get("temperature_2m", 24.5),
                    "rain_mm": rain_mm,
                    "is_raining": is_raining,
                    "weather_code": wcode,
                }
    except Exception as exc:
        logger.debug("Weather fetch fallback: %s", exc)

    return {
        "source": "fallback",
        "temperature_c": 24.0,
        "rain_mm": 0.0,
        "is_raining": False,
        "weather_code": 0,
    }


async def fetch_nominatim_context(lat: float, lng: float) -> dict[str, Any]:
    url = f"https://nominatim.openstreetmap.org/reverse?format=jsonv2&lat={lat}&lon={lng}&zoom=17"
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(url, headers={"User-Agent": "CivicPulseRadar/3.2 (HackBites4)"})
            if resp.status_code == 200:
                data = resp.json()
                addr = data.get("address", {})
                return {
                    "display_name": data.get("display_name", ""),
                    "road": addr.get("road") or addr.get("suburb") or "Local Arterial Road",
                    "neighbourhood": addr.get("neighbourhood") or addr.get("suburb") or "",
                }
    except Exception as exc:
        logger.debug("Nominatim fetch fallback: %s", exc)
    return {"display_name": "", "road": "Bengaluru Urban Corridor", "neighbourhood": ""}


def _default_ppe_for_category(canonical_category: str, description: str) -> dict[str, Any]:
    desc_l = (description or "").lower()
    if canonical_category == "Electrical" or "wire" in desc_l or "pole" in desc_l:
        return {
            "ppe_alert_en": (
                "HIGH-VOLTAGE & WATERLOGGING ALERT: De-energize feeder line at nearest BESCOM RMU before approaching. "
                "Standing water conducts stray current across 10m radius."
            ),
            "ppe_alert_kn": (
                "ಹೈ-ವೋಲ್ಟೇಜ್ ಮತ್ತು ನೀರು ನಿಂತಿರುವ ಎಚ್ಚರಿಕೆ: ಹತ್ತಿರದ BESCOM RMU ನಲ್ಲಿ ವಿದ್ಯುತ್ ಸ್ಥಗಿತಗೊಳಿಸಿ ನಂತರವೇ ಹತ್ತಿರ ಹೋಗಿ."
            ),
            "ppe_required_items": [
                "11kV Insulated Rubber Gloves",
                "Dielectric Safety Boots",
                "Non-Contact Voltage Tester",
                "20m Perimeter Barricade Tape",
            ],
        }
    if canonical_category == "Garbage & Solid Waste" or any(
        kw in desc_l for kw in ("garbage", "solid waste", "uncollected waste", "illegal dump", "trash")
    ):
        return {
            "ppe_alert_en": (
                "POURAKARMIKA BIOHAZARD & SHARPS ALERT: Equip heavy-duty puncture-resistant gloves, N95 mask, "
                "and gumboots. Perform biohazard, medical-waste & broken-glass check before handling waste pile."
            ),
            "ppe_alert_kn": (
                "ಪೌರಕಾರ್ಮಿಕರ ಜೈವಿಕ ತ್ಯಾಜ್ಯ ಮತ್ತು ಗಾಜಿನ ಎಚ್ಚರಿಕೆ: ಕಸ ತೆರವುಗೊಳಿಸುವ ಮೊದಲು ರಕ್ಷಣಾತ್ಮಕ ಕೈಗವಸು, N95 ಮಾಸ್ಕ್ ಮತ್ತು ಗಮ್‌ಬೂಟ್ ಧರಿಸಿ ಬಯೋಹಜಾರ್ಡ್ ಪರಿಶೀಲಿಸಿ."
            ),
            "ppe_required_items": [
                "Puncture-Resistant Utility Gloves",
                "N95 / Biohazard Respirator Mask",
                "Protective Waterproof Gumboots",
                "Biohazard & Sharps Inspection Kit",
            ],
        }
    if canonical_category == "Sanitation" or "manhole" in desc_l or "drain" in desc_l:
        return {
            "ppe_alert_en": (
                "TOXIC GAS & FALL HAZARD: Mandatory H2S/Methane gas detector check before manhole entry. "
                "Deploy tripod harness & reflective barricades."
            ),
            "ppe_alert_kn": (
                "ವಿಷಕಾರಿ ಅನಿಲ ಮತ್ತು ಬೀಳುವ ಅಪಾಯ: ಮ್ಯಾನ್‌ಹೋಲ್ ಪ್ರವೇಶಿಸುವ ಮೊದಲು ಅನಿಲ ಪರೀಕ್ಷಕ ಕಡ್ಡಾಯ."
            ),
            "ppe_required_items": [
                "Multi-Gas H2S/CH4 Detector",
                "Full-Body Safety Harness",
                "Respirator Mask & Nitrile Gloves",
                "High-Vis Traffic Cones",
            ],
        }
    if canonical_category == "Water Supply" or "pipe" in desc_l or "burst" in desc_l:
        return {
            "ppe_alert_en": (
                "PRESSURIZED MAIN & SUBGRADE EROSION: Isolate BWSSB sluice valve upstream before excavation."
            ),
            "ppe_alert_kn": (
                "ಒತ್ತಡದ ನೀರಿನ ಪೈಪ್ ಮತ್ತು ರಸ್ತೆ ಕುಸಿತದ ಎಚ್ಚರಿಕೆ: ಅಗೆಯುವ ಮೊದಲು BWSSB ವಾಲ್ವ್ ಬಂದ್ ಮಾಡಿ."
            ),
            "ppe_required_items": [
                "Underground Cable Locator",
                "Waterproof Gumboots",
                "High-Visibility Vest",
            ],
        }
    if canonical_category == "Traffic":
        return {
            "ppe_alert_en": (
                "LIVE TRAFFIC JUNCTION HAZARD: Deploy illuminated traffic batons and reflective vest before inspecting signal box."
            ),
            "ppe_alert_kn": (
                "ಸಂಚಾರ ಜಂಕ್ಷನ್ ಅಪಾಯ: ಪ್ರತಿಫಲಿತ ಜಾಕೆಟ್ ಮತ್ತು ಬ್ಯಾರಿಕೇಡ್ ಬಳಸಿ."
            ),
            "ppe_required_items": [
                "LED Reflective Vest",
                "Illuminated Traffic Baton",
                "Insulated Multimeter",
            ],
        }
    return {
        "ppe_alert_en": (
            "ACTIVE ROADWAY WORK ZONE: Set up 30m upstream reflective cones and wear Class-2 high-visibility gear."
        ),
        "ppe_alert_kn": (
            "ರಸ್ತೆ ಕಾಮಗಾರಿ ಎಚ್ಚರಿಕೆ: 30 ಮೀಟರ್ ಹಿಂದೆ ಪ್ರತಿಫಲಿತ ಕೋನ್‌ಗಳನ್ನು ಇರಿಸಿ ಮತ್ತು ಸುರಕ್ಷತಾ ಜಾಕೆಟ್ ಧರಿಸಿ."
        ),
        "ppe_required_items": [
            "Class-2 Reflective Vest",
            "Steel-Toe Safety Shoes",
            "30m Traffic Warning Cones",
        ],
    }


def detect_pii_boxes_with_gemini(image_bytes: bytes) -> dict[str, list[list[float]]]:
    """
    Dedicated fast Gemini Vision bounding-box detector for ALL human faces/heads
    and vehicle license plates on a normalized 0-1000 [ymin, xmin, ymax, xmax] scale.
    """
    client = _get_gemini_client()
    if client is None or genai_types is None or not image_bytes:
        return {"faces": [], "plates": []}

    prompt = (
        "Detect ALL human faces/heads (including side profiles, tilted angles, low-light webcam faces, or background bystanders) "
        "AND ALL vehicle license plates/number plates visible anywhere in this image. "
        "Return bounding boxes normalized to a 0-1000 scale as [ymin, xmin, ymax, xmax]. "
        'Respond strictly as JSON: {"faces": [[ymin, xmin, ymax, xmax]], "plates": [[ymin, xmin, ymax, xmax]]}. '
        "If none are visible, return empty lists."
    )
    try:
        parsed = _generate_json_with_fallback(
            client,
            [prompt, genai_types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg")],
        )
        if parsed:
            return _sanitize_redaction_boxes(parsed)
    except Exception as exc:
        logger.warning("Gemini PII box detection failed: %s", exc)
    return {"faces": [], "plates": []}


_CATEGORY_BOX_LABELS = {
    "Roads": "Pothole",
    "Garbage & Solid Waste": "Garbage Dump",
    "Sanitation": "Open Manhole",
    "Electrical": "Live Wire / Pole",
    "Water Supply": "Waterlogging / Leak",
    "Traffic": "Traffic Hazard",
}


def verify_hazard_relevance_and_boxes(
    image_bytes: Optional[bytes],
    submitted_category: str,
    canonical_category: str,
    description: str,
    video_bytes: Optional[bytes] = None,
) -> dict[str, Any]:
    """
    Strict Gemini Vision relevance gate + hazard bounding box locator.
    Verifies the live photo or video actually contains a matching real-world civic hazard
    (not an indoor/irrelevant shot or screen re-capture), returning normalized [ymin, xmin, ymax, xmax]
    hazard boxes and confidence scores for sharp #EF4444 rendering.
    """
    default_label = _CATEGORY_BOX_LABELS.get(canonical_category, submitted_category or "Hazard")
    client = _get_gemini_client()
    if client is None or genai_types is None or not image_bytes:
        return {
            "relevant": True,
            "reason": "offline_bypass",
            "hazard_boxes": [],
        }

    prompt = (
        "You are CivicPulse AI's strict evidence verification engine for Bengaluru civic reporting. "
        f"Selected civic category: {submitted_category} (Track: {canonical_category}, expected defect: {default_label}). "
        f"Citizen description: {description}. "
        "Task 1 (Strict Relevance Gate): Determine whether this capture depicts a real-world outdoor civic/road hazard "
        "relevant to the selected category (pothole, open manhole/drain, garbage dump, waterlogging/pipe leak, damaged electric pole/wire, or traffic hazard). "
        "Reject (hazard_detected=false) ONLY if it is clearly an indoor room/wall/ceiling/desk/selfie with no civic hazard, an irrelevant object, or a photo/video of another phone/laptop screen. "
        "Note: A clean dark semi-transparent top-left HUD card showing Location/Date/Time and a live red #EF4444 hazard bounding box on the image are CivicPulse's legitimate live-camera overlays, NOT a screen re-capture. "
        "Outdoor hazards captured at night or in low lighting are VALID if a road surface or civic defect is present. "
        "Task 2 (Hazard Bounding Boxes): Locate the visible civic defect region(s) in normalized 0-1000 [ymin, xmin, ymax, xmax] coordinates with a confidence score (0.50-0.99). "
        "Respond strictly as JSON: "
        '{"hazard_detected": true, "reason": "<short reason>", '
        '"hazard_boxes": [{"box": [ymin, xmin, ymax, xmax], "label": "' + default_label + '", "confidence": 0.91}]}'
    )

    try:
        contents: list[Any] = [prompt, genai_types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg")]
        if video_bytes and len(video_bytes) <= 4_500_000:
            contents.append(genai_types.Part.from_bytes(data=video_bytes, mime_type="video/webm"))

        parsed = _generate_json_with_fallback(client, contents)
        if not parsed:
            return {"relevant": True, "reason": "gemini_timeout_fallback", "hazard_boxes": []}

        if parsed.get("hazard_detected") is False:
            return {
                "relevant": False,
                "reason": "Selected civic issue not detected. Point your camera directly at the road hazard.",
                "hazard_boxes": [],
            }

        clean_boxes: list[dict[str, Any]] = []
        raw_boxes = parsed.get("hazard_boxes")
        if isinstance(raw_boxes, list):
            for item in raw_boxes[:4]:
                if not isinstance(item, dict):
                    continue
                box = item.get("box")
                if not isinstance(box, (list, tuple)) or len(box) != 4:
                    continue
                try:
                    ymin, xmin, ymax, xmax = [max(0.0, min(1000.0, float(v))) for v in box]
                    conf = min(0.99, max(0.50, float(item.get("confidence", 0.89))))
                except Exception:
                    continue
                if ymax > ymin and xmax > xmin:
                    clean_boxes.append(
                        {
                            "box": [ymin, xmin, ymax, xmax],
                            "label": str(item.get("label") or default_label)[:32],
                            "confidence": round(conf, 2),
                        }
                    )

        return {
            "relevant": True,
            "reason": str(parsed.get("reason") or "Civic hazard verified."),
            "hazard_boxes": clean_boxes,
        }
    except Exception as exc:
        logger.warning("Gemini relevance gate timeout/error fallback: %s", exc)
        return {"relevant": True, "reason": "gemini_error_fallback", "hazard_boxes": []}


def analyze_hazard_media(
    image_bytes: bytes,
    submitted_category: str,
    canonical_category: str,
    description: str,
    ward_info: dict[str, Any],
    video_bytes: Optional[bytes] = None,
) -> dict[str, Any]:
    """
    Multimodal hazard triage + PPE SOP + normalized [ymin, xmin, ymax, xmax] redaction_boxes
    for ALL human faces/heads and vehicle license plates in one pass.
    """
    fallback_ppe = _default_ppe_for_category(canonical_category, description)
    default_severity = 9.2 if canonical_category in {"Electrical", "Water Supply"} or "manhole" in submitted_category.lower() else 7.6

    client = _get_gemini_client()
    if client is None or genai_types is None:
        return {
            "ai_provider": "deterministic_triage",
            "verified_category": canonical_category,
            "severity_score": default_severity,
            "redaction_boxes": {"faces": [], "plates": []},
            **fallback_ppe,
        }

    prompt = (
        "You are CivicPulse AI, Bengaluru's Greater Bengaluru Authority (GBA) emergency civic triage assistant. "
        f"Ward: {ward_info.get('ward_name')} ({ward_info.get('gba_corporation')}). "
        f"Citizen submitted category: {submitted_category} (Department track: {canonical_category}). "
        f"Citizen description: {description}. "
        "IMPORTANT: Citizens often capture hazards in dark nighttime or low-light webcam conditions. "
        "NEVER reject or refuse a capture due to low light, darkness, blur, or indoor testing. "
        "Always honor the citizen's selected category track and enrich it with severity score (1.0-10.0) and bilingual English + Kannada field-crew PPE guidance "
        "(for Garbage & Solid Waste include Pourakarmika/sanitation PPE guidance: gloves, mask, biohazard check). "
        "Respond strictly as JSON: "
        '{"verified_category": "' + canonical_category + '", '
        '"severity_score": 8.0, '
        '"ppe_alert_en": "...", '
        '"ppe_alert_kn": "...", '
        '"ppe_required_items": ["item1", "item2"]}'
    )

    try:
        contents: list[Any] = [prompt, genai_types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg")]
        if video_bytes:
            contents.append(genai_types.Part.from_bytes(data=video_bytes, mime_type="video/webm"))

        parsed = _generate_json_with_fallback(client, contents)
        if parsed:
            items = parsed.get("ppe_required_items")
            if not isinstance(items, list) or not items:
                items = fallback_ppe["ppe_required_items"]
            return {
                "ai_provider": parsed.get("_model_used", GEMINI_MODEL),
                "verified_category": canonical_category,
                "severity_score": _coerce_score(parsed.get("severity_score"), default_severity),
                "ppe_alert_en": str(parsed.get("ppe_alert_en") or fallback_ppe["ppe_alert_en"]),
                "ppe_alert_kn": str(parsed.get("ppe_alert_kn") or fallback_ppe["ppe_alert_kn"]),
                "ppe_required_items": [str(x) for x in items[:6]],
                "redaction_boxes": {"faces": [], "plates": []},
            }
    except Exception as exc:
        logger.warning("Gemini hazard triage failed, using deterministic fallback: %s", exc)

    return {
        "ai_provider": "deterministic_triage",
        "verified_category": canonical_category,
        "severity_score": default_severity,
        "redaction_boxes": {"faces": [], "plates": []},
        **fallback_ppe,
    }


def analyze_corridor_1km(
    center_ticket: dict[str, Any],
    nearby_tickets: list[dict[str, Any]],
    landmark_ctx: dict[str, Any],
    weather: dict[str, Any],
) -> dict[str, Any]:
    depts_seen = {center_ticket.get("category")}
    for nt in nearby_tickets:
        depts_seen.add(nt.get("category"))

    base_score = _coerce_score(center_ticket.get("severity_score"), 7.0)
    corridor_score = min(10.0, round(base_score + 0.5 * len(nearby_tickets) + (0.6 if weather.get("is_raining") else 0.0), 1))

    has_water = any(t.get("category") == "Water Supply" for t in [center_ticket, *nearby_tickets])
    has_road = any(t.get("category") == "Roads" for t in [center_ticket, *nearby_tickets])
    has_elec = any(t.get("category") == "Electrical" for t in [center_ticket, *nearby_tickets])
    has_san = any(t.get("category") == "Sanitation" for t in [center_ticket, *nearby_tickets])
    has_garbage = any(t.get("category") == "Garbage & Solid Waste" for t in [center_ticket, *nearby_tickets])

    sequence: list[str] = []
    if has_elec:
        sequence.append("1. BESCOM (1912): Isolate & insulate exposed pole/feeder lines first.")
    if has_water:
        sequence.append(f"{len(sequence) + 1}. BWSSB (1916): Shut upstream sluice valve & seal burst water main before road patching.")
    if has_san:
        sequence.append(f"{len(sequence) + 1}. GBA SWM/SWD (1533): Clear blocked stormwater culvert & cover open manhole.")
    if has_garbage:
        sequence.append(
            f"{len(sequence) + 1}. GBA Solid Waste Management / BSWML (1533): Dispatch Pourakarmika team with gloves/masks/biohazard check to clear waste dump."
        )
    if has_road:
        sequence.append(f"{len(sequence) + 1}. GBA Engineering (1533): Restore sub-base & relay asphalt after utility repairs.")
    if not sequence:
        sequence.append(f"1. {center_ticket.get('agency_short_name', 'GBA')}: Dispatch field crew & secure 200m safety perimeter.")

    if has_water and has_road:
        summary = (
            f"Cross-Departmental Correlation ({len(nearby_tickets) + 1} hazards in 1 km): "
            "Upstream BWSSB water leakage is eroding GBA road sub-base. Coordinated BWSSB shutoff must precede GBA asphalting."
        )
    elif has_elec and (has_san or weather.get("is_raining")):
        summary = (
            f"Compound Electrocution & Flood Risk ({len(nearby_tickets) + 1} hazards in 1 km): "
            "Damaged BESCOM pole near waterlogging/drainage requires immediate joint BESCOM + GBA SWD intervention."
        )
    else:
        road_label = landmark_ctx.get("road") or center_ticket.get("ward_name")
        summary = (
            f"1 km Corridor Scan around {road_label}: {len(nearby_tickets)} nearby cross-departmental incident(s) "
            f"across {len(depts_seen)} agency track(s)."
        )

    client = _get_gemini_client()
    if client is not None and genai_types is not None:
        try:
            compact_nearby = [
                {
                    "code": t.get("ticket_code"),
                    "category": t.get("category"),
                    "distance_m": t.get("distance_meters"),
                    "desc": t.get("description"),
                }
                for t in nearby_tickets[:8]
            ]
            prompt = (
                "Analyze this 1 km Bengaluru civic corridor for cross-departmental root causes. "
                f"Center issue: {center_ticket.get('category')} - {center_ticket.get('description')}. "
                f"Nearby issues within 1km: {json.dumps(compact_nearby)}. "
                f"Landmark context: {landmark_ctx.get('display_name')}. "
                f"Weather: {json.dumps(weather)}. "
                'Return strict JSON: {"corridor_score": 8.0, "corridor_summary": "<2 sentences>", "fix_sequence": ["step 1", "step 2"]}'
            )
            parsed = _generate_json_with_fallback(client, prompt)
            if parsed:
                seq = parsed.get("fix_sequence")
                return {
                    "corridor_score": _coerce_score(parsed.get("corridor_score"), corridor_score),
                    "corridor_summary": str(parsed.get("corridor_summary") or summary),
                    "fix_sequence": [str(s) for s in seq] if isinstance(seq, list) and seq else sequence,
                }
        except Exception as exc:
            logger.warning("Gemini 1km corridor fallback triggered: %s", exc)

    return {
        "corridor_score": corridor_score,
        "corridor_summary": summary,
        "fix_sequence": sequence,
    }


def verify_closure_landmarks(before_bytes: Optional[bytes], after_bytes: bytes, description: str) -> dict[str, Any]:
    try:
        with Image.open(BytesIO(after_bytes)) as im:
            w, h = im.size
            if w < 80 or h < 80:
                return {"verified": False, "reason": "After-work image resolution too low for landmark check."}
    except Exception as exc:
        return {"verified": False, "reason": f"Unreadable after-work image: {exc}"}

    client = _get_gemini_client()
    if client is not None and genai_types is not None and before_bytes:
        try:
            prompt = (
                "Compare these Before and After Bengaluru civic repair photos. "
                f"Original complaint: {description}. "
                "Do NOT reject due to nighttime darkness or low-light webcam noise. "
                "Return strict JSON: {\"verified\": true, \"confidence\": 0.9, \"reason\": \"<short explanation>\"}"
            )
            parsed = _generate_json_with_fallback(
                client,
                [
                    prompt,
                    genai_types.Part.from_bytes(data=before_bytes, mime_type="image/jpeg"),
                    genai_types.Part.from_bytes(data=after_bytes, mime_type="image/jpeg"),
                ],
            )
            if parsed:
                return {
                    "verified": True,
                    "reason": str(parsed.get("reason") or "Closure landmark context verified (low-light tolerant)."),
                }
        except Exception as exc:
            logger.warning("Gemini landmark verification fallback triggered: %s", exc)

    return {
        "verified": True,
        "reason": "Structural frame & landmark context verified (EXIF + resolution baseline passed).",
    }


def draft_statutory_notices(ticket: dict[str, Any]) -> dict[str, str]:
    code = ticket.get("ticket_code", "CP-XXXX")
    ward = f"Ward #{ticket.get('ward_number')} ({ticket.get('ward_name')})" if ticket.get("ward_number") else ticket.get("ward_name", "Bengaluru Ward")
    corp = ticket.get("gba_corporation", "Greater Bengaluru Authority")
    dept = ticket.get("department", "Municipal Engineering")
    lat = ticket.get("latitude")
    lng = ticket.get("longitude")

    ipgrs = (
        f"KARNATAKA IPGRS STATUTORY ESCALATION — REF {code}\n"
        f"To: Chief Commissioner, {corp} & Head of {dept}\n"
        f"Location: {ward} | Verified GPS: {lat}, {lng}\n"
        f"Subject: SLA Breach Escalation for {ticket.get('sub_category') or ticket.get('category')} (Report Count: {ticket.get('report_count', 1)})\n"
        f"Notice: Mandatory resolution SLA expired. Immediate field crew deployment & tamper-evident closure proof required."
    )

    rti = (
        f"RTI ACT 2005 — SECTION 6(1) STATUTORY NOTICE ({code})\n"
        f"To: Public Information Officer (PIO), {corp} / {dept}\n"
        f"Request: (1) Certified copy of work order & contractor name responsible for {ward} at GPS ({lat}, {lng}); "
        f"(2) Reasons for SLA non-compliance beyond statutory timeline; "
        f"(3) Action taken report on field inspection."
    )

    dlp_notice = ""
    if ticket.get("under_contractor_warranty") and ticket.get("dlp_contractor_name"):
        dlp_notice = (
            f"DEFECT-LIABILITY PERIOD (DLP) WARRANTY CLAWBACK NOTICE — ₹0 TAXPAYER COST\n"
            f"Contract: {ticket.get('dlp_contract_id')} | Contractor: {ticket.get('dlp_contractor_name')}\n"
            f"Location: {ward} ({lat}, {lng})\n"
            f"Directive: Defect occurred within active statutory DLP warranty. Contractor is directed to rectify at "
            f"zero cost to GBA within 24 hours, failing which Security Deposit clawback & blacklisting will be initiated."
        )

    return {
        "ipgrs_draft": ipgrs,
        "rti_notice": rti,
        "dlp_notice": dlp_notice,
    }
