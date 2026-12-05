import React, { useCallback, useEffect, useRef, useState } from 'react';
import L from 'leaflet';
import GeoCameraCapture from './GeoCameraCapture';
import { createRoadSignDivIcon, MapSignboardLegend } from './RoadSignIcon';
import {
  apiRequest,
  formatShortDate,
  formatSlaCountdown,
  haversineMeters,
  RR_NAGAR_LAT,
  RR_NAGAR_LNG,
} from '../utils/geo';

const CATEGORY_OPTIONS = [
  { key: 'Roads', label: '🕳️ Roads / Potholes', dept: 'GBA Engineering (1533)' },
  { key: 'Sanitation', label: '🗑️ Sanitation / Open Manhole', dept: 'GBA SWM & SWD (1533)' },
  { key: 'Electrical', label: '⚡ Electrical / Live Wire / Pole', dept: 'BESCOM (1912)' },
  { key: 'Water Supply', label: '💧 Water Pipe Burst / Sewage', dept: 'BWSSB (1916)' },
  { key: 'Traffic', label: '🚦 Traffic Signal / Blockage', dept: 'Traffic Police (1095)' },
];

const COMMUTER_WAYPOINTS = [
  [12.9272, 77.5179],
  [12.9261, 77.5192],
  [12.9255, 77.5186],
  [12.9245, 77.5174],
  [12.9239, 77.5197],
];

export default function CitizenPortalView({ user, onSignOut, onToast, onOpenAuditDrawer }) {
  const [userPos, setUserPos] = useState({ lat: RR_NAGAR_LAT, lng: RR_NAGAR_LNG, label: 'RR Nagar Stage GPS' });
  const [tickets, setTickets] = useState([]);
  const [weather, setWeather] = useState(null);
  const [chainValid, setChainValid] = useState(true);

  const [category, setCategory] = useState('Roads');
  const [description, setDescription] = useState('');
  const [capture, setCapture] = useState(null);
  const [showCamera, setShowCamera] = useState(false);
  const [jurisdiction, setJurisdiction] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const [lastSubmitResult, setLastSubmitResult] = useState(null);
  const [listening, setListening] = useState(false);

  // Commuter Night/Rain Radar
  const [nightRainSim, setNightRainSim] = useState(false);
  const [commuterSimActive, setCommuterSimActive] = useState(false);
  const [waypointIdx, setWaypointIdx] = useState(0);
  const [commuterAlert, setCommuterAlert] = useState(null);
  const lastSpokenRef = useRef('');
  const [, setTick] = useState(0);

  const mapRef = useRef(null);
  const mapInstanceRef = useRef(null);
  const wardsLayerRef = useRef(null);
  const shieldLayerRef = useRef(null);
  const markersLayerRef = useRef(null);
  const commuterLayerRef = useRef(null);

  const activeAlertRadius = nightRainSim || weather?.is_raining ? 150 : 80;

  useEffect(() => {
    const id = setInterval(() => setTick((t) => t + 1), 1000);
    return () => clearInterval(id);
  }, []);

  const refreshTickets = useCallback(async () => {
    try {
      const [ticketRes, bootRes] = await Promise.all([
        apiRequest(`/api/tickets?lat=${userPos.lat}&lng=${userPos.lng}`),
        apiRequest(`/api/bootstrap?lat=${userPos.lat}&lng=${userPos.lng}`),
      ]);
      setTickets(ticketRes.tickets || []);
      setWeather(bootRes.weather || null);
      setChainValid(Boolean(bootRes.chain_valid));
    } catch (err) {
      onToast(err.message, 'error');
    }
  }, [userPos.lat, userPos.lng, onToast]);

  useEffect(() => {
    refreshTickets();
  }, [refreshTickets]);

  // Attempt live GPS on mount, keeping RR Nagar fallback for indoor demos
  const detectLiveGps = () => {
    if (!navigator.geolocation) {
      onToast('Geolocation unavailable — using RR Nagar coordinates.', 'info');
      return;
    }
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        setUserPos({
          lat: Number(pos.coords.latitude.toFixed(6)),
          lng: Number(pos.coords.longitude.toFixed(6)),
          label: 'Live Device GPS',
        });
        onToast('Personal 1 km radar centered on your live GPS!', 'success');
      },
      () => {
        setUserPos({ lat: RR_NAGAR_LAT, lng: RR_NAGAR_LNG, label: 'RR Nagar Stage GPS' });
        onToast('GPS denied — centered on RR Nagar (12.9255, 77.5186)', 'info');
      },
      { enableHighAccuracy: true, timeout: 6000 }
    );
  };

  // Live GBA Jurisdiction Preview
  const previewLat = capture ? capture.lat : userPos.lat;
  const previewLng = capture ? capture.lng : userPos.lng;
  useEffect(() => {
    let active = true;
    const params = new URLSearchParams({
      lat: String(previewLat),
      lng: String(previewLng),
      category,
    });
    apiRequest(`/api/jurisdiction?${params.toString()}`)
      .then((res) => {
        if (active) setJurisdiction(res);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [previewLat, previewLng, category]);

  // Initialize Personal 1 km Leaflet Map
  useEffect(() => {
    if (!mapRef.current || mapInstanceRef.current) return;
    const map = L.map(mapRef.current, {
      center: [userPos.lat, userPos.lng],
      zoom: 15,
    });
    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
      attribution: '&copy; OpenStreetMap contributors',
      maxZoom: 19,
    }).addTo(map);

    wardsLayerRef.current = L.layerGroup().addTo(map);
    shieldLayerRef.current = L.layerGroup().addTo(map);
    markersLayerRef.current = L.layerGroup().addTo(map);
    commuterLayerRef.current = L.layerGroup().addTo(map);
    mapInstanceRef.current = map;

    apiRequest('/api/radar/wards')
      .then((geojson) => {
        if (!mapInstanceRef.current) return;
        L.geoJSON(geojson, {
          style: {
            color: '#1E3A8A',
            weight: 1.0,
            opacity: 0.4,
            fillColor: '#3B82F6',
            fillOpacity: 0.02,
          },
        }).addTo(wardsLayerRef.current);
      })
      .catch(() => {});

    return () => {
      map.remove();
      mapInstanceRef.current = null;
    };
  }, []);

  // Update 1,000m (1 km) Radius Circle & Citizen's Own Tickets Only
  useEffect(() => {
    const map = mapInstanceRef.current;
    if (!map || !shieldLayerRef.current || !markersLayerRef.current) return;

    shieldLayerRef.current.clearLayers();
    markersLayerRef.current.clearLayers();

    map.setView([userPos.lat, userPos.lng], 15, { animate: true });

    // Visible 1,000m (1 km) Personal Radius Circle
    L.circle([userPos.lat, userPos.lng], {
      radius: 1000,
      color: '#1E3A8A',
      weight: 2.2,
      dashArray: '6 5',
      fillColor: '#3B82F6',
      fillOpacity: 0.07,
    }).addTo(shieldLayerRef.current);

    const userDot = L.divIcon({
      className: 'road-sign-marker',
      html: '<div style="width:16px;height:16px;border-radius:999px;background:#1E3A8A;border:3px solid #fff;box-shadow:0 0 8px rgba(30,58,138,0.8);"></div>',
      iconSize: [16, 16],
      iconAnchor: [8, 8],
    });
    L.marker([userPos.lat, userPos.lng], { icon: userDot })
      .bindTooltip(`Your Location (${userPos.label}) • 1 km Personal Shield`)
      .addTo(shieldLayerRef.current);

    tickets.forEach((t) => {
      const icon = createRoadSignDivIcon(t.category, t.status);
      const marker = L.marker([t.latitude, t.longitude], { icon });
      marker.on('click', () => onOpenAuditDrawer(t));
      marker.bindPopup(`
        <div style="min-width:220px;font-family:Inter,sans-serif;">
          <strong style="color:#1E3A8A;">${t.ticket_code}</strong> • <strong>${t.status}</strong><br/>
          <div style="font-weight:700;margin-top:2px;">${t.category} — ${t.sub_category}</div>
          <div style="font-size:11px;color:#475569;margin-top:2px;">${t.description}</div>
          <div style="font-size:11px;color:#059669;font-weight:700;margin-top:4px;">${t.distance_meters ?? '--'}m away • ${t.reporter_alias}</div>
        </div>
      `);
      marker.addTo(markersLayerRef.current);
    });
  }, [tickets, userPos]);

  // Commuter Proximity Radar Simulator
  useEffect(() => {
    if (!commuterSimActive) {
      if (commuterLayerRef.current) commuterLayerRef.current.clearLayers();
      setCommuterAlert(null);
      lastSpokenRef.current = '';
      return;
    }
    const timer = setInterval(() => {
      setWaypointIdx((idx) => (idx + 1) % COMMUTER_WAYPOINTS.length);
    }, 2300);
    return () => clearInterval(timer);
  }, [commuterSimActive]);

  useEffect(() => {
    if (!commuterSimActive || !commuterLayerRef.current || !mapInstanceRef.current) return;
    const [clat, clng] = COMMUTER_WAYPOINTS[waypointIdx];
    commuterLayerRef.current.clearLayers();

    L.circle([clat, clng], {
      radius: activeAlertRadius,
      color: nightRainSim || weather?.is_raining ? '#F59E0B' : '#0EA5E9',
      weight: 2,
      fillColor: nightRainSim || weather?.is_raining ? '#F59E0B' : '#0EA5E9',
      fillOpacity: 0.18,
    }).addTo(commuterLayerRef.current);

    const carIcon = L.divIcon({
      className: 'road-sign-marker',
      html: '<div style="font-size:22px;">🚘</div>',
      iconSize: [26, 26],
      iconAnchor: [13, 13],
    });
    L.marker([clat, clng], { icon: carIcon }).addTo(commuterLayerRef.current);

    const hazards = tickets.filter((t) =>
      ['OPEN', 'UNDER_CONSTRUCTION', 'ESCALATED'].includes(t.status)
    );
    let nearest = null;
    let nearestDist = Infinity;
    for (const h of hazards) {
      const d = haversineMeters(clat, clng, Number(h.latitude), Number(h.longitude));
      if (d <= activeAlertRadius && d < nearestDist) {
        nearestDist = d;
        nearest = h;
      }
    }

    if (nearest) {
      const msg = `Hazard ahead! ${nearest.sub_category} ${Math.round(nearestDist)} meters away.`;
      setCommuterAlert({ ticket: nearest, distance: Math.round(nearestDist), message: msg });
      if (lastSpokenRef.current !== nearest.ticket_code && window.speechSynthesis) {
        lastSpokenRef.current = nearest.ticket_code;
        window.speechSynthesis.cancel();
        window.speechSynthesis.speak(new SpeechSynthesisUtterance(msg));
      }
    } else {
      setCommuterAlert(null);
    }
  }, [commuterSimActive, waypointIdx, activeAlertRadius, tickets]);

  const handleVoiceDictate = () => {
    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!SpeechRec) {
      onToast('Web Speech dictation unsupported here — please type below.', 'info');
      return;
    }
    const rec = new SpeechRec();
    rec.lang = 'en-IN';
    setListening(true);
    rec.onresult = (ev) => {
      const txt = ev.results[0][0].transcript;
      setDescription((prev) => (prev ? `${prev} ${txt}` : txt));
    };
    rec.onend = () => setListening(false);
    rec.start();
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!capture || !capture.file) {
      onToast('Live camera capture required. Launching GeoCameraCapture...', 'warning');
      setShowCamera(true);
      return;
    }
    setSubmitting(true);
    try {
      const fd = new FormData();
      fd.append('category', category);
      fd.append('description', description.trim());
      fd.append('latitude', String(capture.lat));
      fd.append('longitude', String(capture.lng));
      fd.append('capture_mode', capture.captureMode);
      fd.append('capture_nonce', capture.captureNonce);
      fd.append('media', capture.file, capture.file.name);

      const res = await apiRequest('/api/tickets', { method: 'POST', body: fd });
      setLastSubmitResult(res);
      setDescription('');
      setCapture(null);
      setUserPos({ lat: res.ticket.latitude, lng: res.ticket.longitude, label: 'Report Pin GPS' });
      await refreshTickets();
      onToast(res.message, 'success');
    } catch (err) {
      onToast(err.message, 'error');
    } finally {
      setSubmitting(false);
    }
  };

  const handleVetoReopen = async (ticketId) => {
    try {
      const res = await apiRequest(`/api/tickets/${ticketId}/reopen`, {
        method: 'POST',
        body: JSON.stringify({ reason: 'Citizen veto during 72h probation' }),
      });
      await refreshTickets();
      onToast(res.message, 'warning');
    } catch (err) {
      onToast(err.message, 'error');
    }
  };

  return (
    <div className="min-h-screen flex flex-col bg-slate-50">
      {showCamera && (
        <GeoCameraCapture
          mode="CITIZEN_REPORT"
          category={category}
          onCapture={(res) => {
            setCapture(res);
            setShowCamera(false);
            onToast(`Live capture locked (${res.captureNonce})`, 'success');
          }}
          onClose={() => setShowCamera(false)}
        />
      )}

      {/* Citizen-Only Top Header */}
      <header className="sticky top-0 z-40 bg-[#1E3A8A] text-white shadow-lg border-b border-blue-800">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-3 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-xl bg-amber-400 text-[#1E3A8A] flex items-center justify-center font-black text-lg">
              CP
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-lg font-extrabold">CivicPulse Radar — Citizen Portal</h1>
                <span className="px-2 py-0.5 rounded-full bg-emerald-500/20 border border-emerald-400/50 text-emerald-200 text-[10px] font-bold">
                  Personal 1 km Shield
                </span>
              </div>
              <p className="text-xs text-blue-200">
                Anonymous Identity: <strong className="text-amber-300">{user.anonymous_alias}</strong> • SHA-256 Chain: {chainValid ? 'VERIFIED' : 'CHECK'}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2.5">
            <button
              type="button"
              onClick={detectLiveGps}
              className="px-3 py-1.5 rounded-lg bg-blue-950/70 border border-blue-700 hover:bg-blue-900 text-xs font-bold"
            >
              📍 Use Live GPS
            </button>
            <button
              type="button"
              onClick={() => setUserPos({ lat: RR_NAGAR_LAT, lng: RR_NAGAR_LNG, label: 'RR Nagar Stage GPS' })}
              className="px-3 py-1.5 rounded-lg bg-blue-950/70 border border-blue-700 hover:bg-blue-900 text-xs font-bold"
            >
              🎯 RR Nagar GPS
            </button>
            <button
              type="button"
              onClick={onSignOut}
              className="px-3.5 py-1.5 rounded-lg bg-white text-[#1E3A8A] hover:bg-amber-300 text-xs font-extrabold shadow-sm"
            >
              Sign Out
            </button>
          </div>
        </div>
      </header>

      <main className="flex-1 max-w-7xl w-full mx-auto px-4 sm:px-6 lg:px-8 py-6 space-y-6">
        {commuterAlert && (
          <div className="rounded-2xl bg-gradient-to-r from-red-700 to-amber-600 text-white p-4 shadow-lg flex items-center justify-between gap-3 animate-pulse">
            <div className="flex items-center gap-3">
              <span className="text-2xl">🔊</span>
              <div>
                <div className="text-[11px] font-extrabold uppercase text-amber-200">
                  Commuter Proximity Alert ({activeAlertRadius}m {nightRainSim ? 'Night/Rain' : 'Day'} Shield)
                </div>
                <div className="text-sm font-extrabold">{commuterAlert.message}</div>
              </div>
            </div>
            <span className="font-mono-timer text-xs font-bold bg-slate-950/60 px-3 py-1 rounded-full">
              {commuterAlert.ticket.ticket_code} • {commuterAlert.distance}m
            </span>
          </div>
        )}

        {/* Personal 1 km Live Map */}
        <section className="bg-white rounded-2xl border border-slate-200 shadow-sm overflow-hidden">
          <div className="px-5 py-3.5 bg-slate-50 border-b border-slate-200 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-base font-extrabold text-slate-900">
                My Personal 1 km Live Map ({tickets.length} of your tickets within 1,000m)
              </h2>
              <p className="text-xs text-slate-500">
                Backend-enforced privacy: only reports submitted by {user.anonymous_alias} within 1 km of ({userPos.lat.toFixed(4)}, {userPos.lng.toFixed(4)}) are shown.
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                onClick={() => setNightRainSim((v) => !v)}
                className={`px-3 py-1.5 rounded-xl text-xs font-bold border ${
                  nightRainSim ? 'bg-amber-400 text-slate-950 border-amber-500' : 'bg-white text-slate-700 border-slate-300'
                }`}
              >
                🌧️ {nightRainSim ? 'Night/Rain 150m ON' : 'Night/Rain 150m'}
              </button>
              <button
                type="button"
                onClick={() => setCommuterSimActive((v) => !v)}
                className={`px-3 py-1.5 rounded-xl text-xs font-extrabold ${
                  commuterSimActive ? 'bg-red-600 text-white' : 'bg-emerald-500 text-slate-950'
                }`}
              >
                {commuterSimActive ? '⏹️ Stop Commuter Radar' : '🚘 Simulate Commuter Radar'}
              </button>
            </div>
          </div>

          <div ref={mapRef} className="w-full h-[360px] z-10 bg-slate-100" />

          <div className="p-3 bg-slate-50 border-t border-slate-200">
            <MapSignboardLegend />
          </div>
        </section>

        {/* Reporter Form + Personal Ticket Feed */}
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
          <div className="lg:col-span-7 space-y-5">
            <form onSubmit={handleSubmit} className="bg-white rounded-2xl border border-slate-200 shadow-sm overflow-hidden">
              <div className="bg-gradient-to-r from-[#1E3A8A] to-blue-800 px-6 py-4 text-white flex items-center justify-between">
                <div>
                  <h3 className="text-base font-extrabold">📸 Report Live Civic Hazard</h3>
                  <p className="text-xs text-blue-100">
                    Strict Live Camera Only (Photo / 5–10s Video) • OpenCV PII Blurring • Anonymous {user.anonymous_alias}
                  </p>
                </div>
              </div>

              <div className="p-6 space-y-5">
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                  {CATEGORY_OPTIONS.map((opt) => (
                    <button
                      key={opt.key}
                      type="button"
                      onClick={() => setCategory(opt.key)}
                      className={`px-3.5 py-2.5 rounded-xl text-left transition-all ${
                        category === opt.key
                          ? 'border-2 border-[#1E3A8A] bg-blue-50 text-[#1E3A8A] font-extrabold'
                          : 'border border-slate-200 bg-white text-slate-700 font-semibold'
                      }`}
                    >
                      <div className="text-xs">{opt.label}</div>
                      <div className="text-[10px] opacity-75">{opt.dept}</div>
                    </button>
                  ))}
                </div>

                {/* Live Camera Box (Zero Gallery Upload) */}
                <div>
                  <div className="flex items-center justify-between mb-2">
                    <span className="text-sm font-bold text-slate-800">Live Geo-Camera / Video Capture *</span>
                    <span className="text-[10px] font-bold px-2 py-0.5 rounded-full bg-red-50 text-red-700 border border-red-200">
                      Gallery Uploads Prohibited
                    </span>
                  </div>

                  {!capture ? (
                    <div className="border-2 border-dashed border-blue-300 bg-blue-50/40 rounded-xl p-5 text-center space-y-3">
                      <p className="text-xs text-slate-600">
                        Issues single-use 120s cryptographic nonce + binary EXIF GPS + telemetry watermark.
                      </p>
                      <button
                        type="button"
                        onClick={() => setShowCamera(true)}
                        className="px-5 py-2.5 rounded-xl bg-[#1E3A8A] hover:bg-blue-900 text-white text-xs font-extrabold shadow"
                      >
                        📸 Launch Live Geo-Camera
                      </button>
                    </div>
                  ) : (
                    <div className="rounded-xl border border-emerald-300 bg-emerald-50/40 p-3.5 flex flex-col sm:flex-row gap-3 items-start">
                      {capture.mediaType === 'video' ? (
                        <video src={capture.previewUrl} controls className="w-full sm:w-44 h-28 rounded-lg bg-black object-cover" />
                      ) : (
                        <img src={capture.previewUrl} alt="Live capture" className="w-full sm:w-44 h-28 rounded-lg object-cover border border-emerald-300" />
                      )}
                      <div className="flex-1 text-xs space-y-1">
                        <div className="font-extrabold text-emerald-800">{capture.captureMode} • {capture.captureNonce}</div>
                        <div className="font-mono-timer text-slate-800">{capture.lat.toFixed(6)}, {capture.lng.toFixed(6)} (±{capture.accuracy}m)</div>
                        <div className="text-slate-600">{capture.capturedAt}</div>
                        <div className="pt-1 flex gap-2">
                          <button type="button" onClick={() => setShowCamera(true)} className="px-3 py-1 rounded bg-[#1E3A8A] text-white text-[11px] font-bold">
                            Retake
                          </button>
                          <button type="button" onClick={() => setCapture(null)} className="px-3 py-1 rounded bg-white border text-slate-700 text-[11px] font-bold">
                            Clear
                          </button>
                        </div>
                      </div>
                    </div>
                  )}
                </div>

                <div>
                  <div className="flex items-center justify-between mb-1.5">
                    <label className="text-sm font-bold text-slate-800">Description *</label>
                    <button
                      type="button"
                      onClick={handleVoiceDictate}
                      className="text-xs font-bold px-2.5 py-1 rounded-lg bg-blue-50 text-[#1E3A8A] border border-blue-200"
                    >
                      🎙️ {listening ? 'Listening...' : 'Voice Note'}
                    </button>
                  </div>
                  <textarea
                    rows={3}
                    required
                    value={description}
                    onChange={(e) => setDescription(e.target.value)}
                    placeholder="Describe the hazard & landmark..."
                    className="w-full rounded-xl border border-slate-300 px-3.5 py-2.5 text-sm"
                  />
                </div>

                {jurisdiction && (
                  <div className="rounded-xl bg-slate-50 border border-blue-200 p-3.5 text-xs space-y-1">
                    <div className="flex items-center justify-between font-extrabold text-[#1E3A8A]">
                      <span>🏛️ {jurisdiction.gba_corporation}</span>
                      <span>Ward #{jurisdiction.ward_number || '--'} {jurisdiction.ward_name}</span>
                    </div>
                    <div className="text-slate-700">
                      <strong>Agency:</strong> {jurisdiction.department} • Helpline: {jurisdiction.circle_helpline || jurisdiction.helpline}
                    </div>
                  </div>
                )}

                <button
                  type="submit"
                  disabled={submitting}
                  className="w-full py-3 rounded-xl bg-[#1E3A8A] hover:bg-blue-900 text-white font-extrabold text-sm shadow-md"
                >
                  {submitting ? 'Redacting PII & Analyzing 1 km Corridor...' : '🛡️ Submit Anonymous Geo-Verified Hazard'}
                </button>
              </div>
            </form>

            {lastSubmitResult && (
              <div className="bg-white rounded-2xl border border-emerald-300 p-4 space-y-2 text-xs">
                <div className="font-extrabold text-emerald-800">
                  ✅ {lastSubmitResult.ticket.ticket_code} Filed Anonymously • Faces Blurred: {lastSubmitResult.redaction?.faces_blurred ?? 0} • Plates Blurred: {lastSubmitResult.redaction?.plates_blurred ?? 0}
                </div>
                <p className="text-slate-700">{lastSubmitResult.ticket.corridor_summary}</p>
              </div>
            )}
          </div>

          {/* Citizen's Own Tickets Within 1 km */}
          <div className="lg:col-span-5 bg-white rounded-2xl border border-slate-200 shadow-sm overflow-hidden">
            <div className="px-5 py-4 bg-slate-50 border-b border-slate-200 flex items-center justify-between">
              <div>
                <h3 className="text-base font-bold text-slate-900">My Reported Tickets (≤ 1 km)</h3>
                <p className="text-xs text-slate-500">Unresettable SLA clocks &amp; 72h Probation Veto</p>
              </div>
              <span className="px-2.5 py-0.5 rounded-full bg-blue-100 text-[#1E3A8A] text-xs font-extrabold">
                {tickets.length} Visible
              </span>
            </div>

            <div className="p-4 space-y-3 max-h-[760px] overflow-y-auto">
              {tickets.length === 0 ? (
                <div className="text-xs text-slate-400 text-center py-8">
                  No tickets reported by you within 1 km of this location.
                </div>
              ) : (
                tickets.map((t) => {
                  const sla = formatSlaCountdown(t.sla_deadline);
                  return (
                    <article key={t.id} className="rounded-xl border border-slate-200 p-3.5 space-y-2">
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-mono-timer text-xs font-extrabold text-[#1E3A8A]">
                          {t.ticket_code} • {t.category}
                        </span>
                        <span className="px-2 py-0.5 rounded-full text-[10px] font-extrabold bg-slate-100 text-slate-800">
                          {t.status}
                        </span>
                      </div>
                      <p className="text-xs text-slate-600">{t.description}</p>

                      <div className="flex flex-wrap gap-1 text-[10px] font-bold">
                        {t.live_geo_exif_badge && (
                          <span className="px-2 py-0.5 rounded bg-emerald-100 text-emerald-800">
                            LIVE GEO-CAMERA &amp; EXIF VERIFIED
                          </span>
                        )}
                        {t.under_contractor_warranty && (
                          <span className="px-2 py-0.5 rounded bg-amber-100 text-amber-900">
                            UNDER CONTRACTOR WARRANTY — ₹0 TAXPAYER COST
                          </span>
                        )}
                        {t.chronic_rework_flag && (
                          <span className="px-2 py-0.5 rounded bg-rose-100 text-rose-800">
                            CHRONIC REWORK DEFECT
                          </span>
                        )}
                      </div>

                      {t.before_photo_url && (
                        <div className={`grid ${t.after_media_url ? 'grid-cols-2' : 'grid-cols-1'} gap-2`}>
                          <img src={t.before_photo_url} alt="Before" className="w-full h-24 object-cover rounded-lg border" />
                          {t.after_media_url && (
                            <img src={t.after_media_url} alt="After" className="w-full h-24 object-cover rounded-lg border border-emerald-300" />
                          )}
                        </div>
                      )}

                      <div className="pt-2 border-t border-slate-100 flex items-center justify-between text-[11px]">
                        <span className="text-slate-500">📍 {t.distance_meters}m away • Ward #{t.ward_number}</span>
                        {t.status === 'SOLVED' ? (
                          <span className="text-emerald-700 font-bold">Closed {formatShortDate(t.resolved_at)}</span>
                        ) : t.status === 'PROVISIONAL_FIX' ? (
                          <span className="text-blue-700 font-bold">⏳ {t.probation_hours_remaining}h probation</span>
                        ) : (
                          <span className={`font-mono-timer font-bold ${sla.breached ? 'text-rose-600' : 'text-slate-700'}`}>
                            SLA: {sla.text}
                          </span>
                        )}
                      </div>

                      <div className="flex items-center justify-between gap-2 pt-1">
                        <button
                          type="button"
                          onClick={() => onOpenAuditDrawer(t)}
                          className="text-[11px] font-bold text-[#1E3A8A] hover:underline"
                        >
                          🔍 1 km Risk &amp; SHA-256 Ledger
                        </button>
                        {t.status === 'PROVISIONAL_FIX' && (
                          <button
                            type="button"
                            onClick={() => handleVetoReopen(t.id)}
                            className="px-2.5 py-1 rounded-lg bg-amber-500 hover:bg-amber-600 text-slate-950 text-[11px] font-extrabold"
                          >
                            🔄 Veto &amp; Re-Open (72h)
                          </button>
                        )}
                      </div>
                    </article>
                  );
                })
              )}
            </div>
          </div>
        </div>
      </main>
    </div>
  );
}
