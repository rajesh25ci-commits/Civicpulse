# CivicPulse Radar (HackBites 4.0 — Connectivity Track)

**CivicPulse Radar** is a role-authenticated, tamper-evident civic grievance, predictive public safety, and frontline worker protection platform tailored to Bengaluru's **Greater Bengaluru Authority (GBA)** across its 5 City Corporations and 369 wards.

## Role-Separated Architecture & Privacy Isolation
1. **Authentication Landing Page (`/`):**
   - Users choose **"I am a Citizen"** or **"I am a Department Authority"** to Sign In or Create an Account (backed by `users` table + salted SHA-256 passwords + signed Bearer tokens).
   - Discreet stage-demo quick logins:
     - **Demo Citizen:** `citizen@civicpulse.in` / `demo123` (`Citizen #R7K9`)
     - **Demo Authority:** `officer@bescom.gov.in` / `demo123` (`BESCOM` — Bengaluru West City Corporation)
2. **Citizen Portal (Strict Personal 1 km Map):**
   - `GET /api/tickets?lat=...&lng=...` enforces server-side isolation so Citizens see **only their own reported tickets within 1 km**, never other citizens' reports.
   - Strict Live-Camera-Only capture (`GeoCameraCapture` — zero `<input type="file">`) with single-use 120s nonces, binary EXIF GPS (`piexifjs` + `Pillow`), OpenCV face/license-plate PII blurring, and anonymous `Citizen #XXXX` aliases.
3. **Authority Portal (City-Wide GBA Command):**
   - `GET /api/tickets` returns all city-wide tickets across all 369 GBA wards and departments while stripping citizen `full_name` and `email`.
   - Includes Bilingual Field Worker Live-Hazard PPE Safety Gates, `"Mark Under Construction 🚧"`, 30m Geofenced After-Work Closure Proof, SHA-256 Tamper-Proof Audit Trail, and IPGRS / Section 6 RTI / DLP Warranty Notices.

## Running Locally

```powershell
.\backend\venv\Scripts\uvicorn backend.main:app --host localhost --port 8000 --reload
```

Visit **[http://localhost:8000](http://localhost:8000)**.

## Running Tests

```powershell
.\backend\venv\Scripts\python -m pytest -v
```
