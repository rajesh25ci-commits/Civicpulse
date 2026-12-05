import React, { useCallback, useEffect, useRef, useState } from 'react';
import L from 'leaflet';
import GeoCameraCapture from './GeoCameraCapture';
import { createRoadSignDivIcon, MapSignboardLegend, STATUS_STYLES } from './RoadSignIcon';
import { apiRequest, formatShortDate, formatSlaCountdown, RR_NAGAR_LAT, RR_NAGAR_LNG } from '../utils/geo';

const DEPT_FILTERS = ['ALL', 'Roads', 'Garbage & Solid Waste', 'Sanitation', 'Electrical', 'Water Supply', 'Traffic'];

export default function AuthorityPortalView({ user, onSignOut, onToast, onOpenAuditDrawer, refreshTrigger = 0 }) {
  const [tickets, setTickets] = useState([]);
  const [leaderboard, setLeaderboard] = useState([]);
  const [chainValid, setChainValid] = useState(true);
  const [deptFilter, setDeptFilter] = useState('ALL');
  const [statusFilter, setStatusFilter] = useState('ALL');
  const [selectedTicketId, setSelectedTicketId] = useState(null);

  const [closureTargetTicket, setClosureTargetTicket] = useState(null);
  const [closureProofs, setClosureProofs] = useState({});
  const [purgeOnClosure, setPurgeOnClosure] = useState({});
  const [notes, setNotes] = useState({});
  const [noticeModalTicket, setNoticeModalTicket] = useState(null);
  const [mediaBusyId, setMediaBusyId] = useState(null);
  const [, setTick] = useState(0);

  const mapRef = useRef(null);
  const mapInstanceRef = useRef(null);
  const wardsLayerRef = useRef(null);
  const corridorLayerRef = useRef(null);
  const markersLayerRef = useRef(null);

  useEffect(() => {
    const id = setInterval(() => setTick((t) => t + 1), 1000);
    return () => clearInterval(id);
  }, []);

  const refreshAll = useCallback(
    async ({ silent = false } = {}) => {
      try {
        const [tRes, bRes] = await Promise.all([
          apiRequest('/api/tickets'),
          apiRequest('/api/bootstrap'),
        ]);
        const list = tRes.tickets || [];
        setTickets(list);
        setLeaderboard(bRes.leaderboard || []);
        setChainValid(Boolean(bRes.chain_valid));
        setSelectedTicketId((prev) => {
          if (prev && list.some((t) => t.id === prev)) return prev;
          return list[0]?.id || null;
        });
      } catch (err) {
        if (!silent) onToast(err.message, 'error');
      }
    },
    [onToast]
  );

  useEffect(() => {
    refreshAll();
  }, [refreshAll, refreshTrigger]);

  // 3-second real-time auto-sync so live Citizen submissions appear without manual reload
  useEffect(() => {
    const pollId = setInterval(() => {
      refreshAll({ silent: true });
    }, 3000);
    return () => clearInterval(pollId);
  }, [refreshAll]);

  const filteredTickets = tickets.filter((t) => {
    if (deptFilter !== 'ALL' && t.category !== deptFilter) return false;
    if (statusFilter !== 'ALL' && t.status !== statusFilter) return false;
    return true;
  });

  const selectedTicket = tickets.find((t) => t.id === selectedTicketId) || tickets[0] || null;

  // Initialize Full City-Wide GBA Map
  useEffect(() => {
    if (!mapRef.current || mapInstanceRef.current) return;
    const map = L.map(mapRef.current, {
      center: [RR_NAGAR_LAT, RR_NAGAR_LNG],
      zoom: 13,
    });
    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
      attribution: '&copy; OpenStreetMap contributors',
      maxZoom: 19,
    }).addTo(map);

    wardsLayerRef.current = L.layerGroup().addTo(map);
    corridorLayerRef.current = L.layerGroup().addTo(map);
    markersLayerRef.current = L.layerGroup().addTo(map);
    mapInstanceRef.current = map;

    apiRequest('/api/radar/wards')
      .then((geojson) => {
        if (!mapInstanceRef.current) return;
        L.geoJSON(geojson, {
          style: {
            color: '#1E3A8A',
            weight: 1.0,
            opacity: 0.45,
            fillColor: '#3B82F6',
            fillOpacity: 0.03,
          },
          onEachFeature: (feat, layer) => {
            const p = feat?.properties || {};
            if (p.ward_name) {
              layer.bindTooltip(`Ward #${p.ward_id || ''} ${p.ward_name} (${p.Corporation || ''} GBA)`, {
                sticky: true,
              });
            }
          },
        }).addTo(wardsLayerRef.current);
      })
      .catch(() => {});

    return () => {
      map.remove();
      mapInstanceRef.current = null;
    };
  }, []);

  // Render All City-Wide Tickets & 1 km Corridor Ring
  useEffect(() => {
    const map = mapInstanceRef.current;
    if (!map || !markersLayerRef.current || !corridorLayerRef.current) return;

    markersLayerRef.current.clearLayers();
    corridorLayerRef.current.clearLayers();

    if (selectedTicket) {
      L.circle([selectedTicket.latitude, selectedTicket.longitude], {
        radius: 1000,
        color: '#4F46E5',
        weight: 2,
        dashArray: '6 5',
        fillColor: '#6366F1',
        fillOpacity: 0.06,
      }).addTo(corridorLayerRef.current);
    }

    filteredTickets.forEach((t) => {
      if (['OPEN', 'UNDER_CONSTRUCTION', 'ESCALATED'].includes(t.status)) {
        const ringColor = t.status === 'UNDER_CONSTRUCTION' ? '#D97706' : '#DC2626';
        L.circle([t.latitude, t.longitude], {
          radius: 200,
          color: ringColor,
          weight: 1.2,
          opacity: 0.6,
          fillColor: ringColor,
          fillOpacity: 0.09,
        }).addTo(markersLayerRef.current);
      }

      const icon = createRoadSignDivIcon(t.category, t.status);
      const marker = L.marker([t.latitude, t.longitude], { icon });
      marker.on('click', () => setSelectedTicketId(t.id));
      marker.bindPopup(`
        <div style="min-width:230px;font-family:Inter,sans-serif;">
          <strong style="color:#1E3A8A;">${t.ticket_code}</strong> • <strong>${t.status}</strong><br/>
          <div style="font-weight:800;margin-top:2px;">${t.category} — ${t.sub_category}</div>
          <div style="font-size:11px;color:#1E3A8A;">${t.gba_corporation} • Ward #${t.ward_number || '--'} ${t.ward_name}</div>
          <div style="font-size:11px;color:#475569;margin-top:2px;">Anonymous Reporter: ${t.reporter_alias}</div>
        </div>
      `);
      marker.addTo(markersLayerRef.current);
    });
  }, [filteredTickets, selectedTicket?.id]);

  const confirmPpe = async (ticketId) => {
    try {
      const res = await apiRequest(`/api/tickets/${ticketId}/confirm-ppe`, { method: 'POST' });
      await refreshAll();
      onToast(res.message, 'success');
    } catch (err) {
      onToast(err.message, 'error');
    }
  };

  const startWork = async (ticketId) => {
    try {
      const res = await apiRequest(`/api/tickets/${ticketId}/start-work`, { method: 'POST' });
      await refreshAll();
      onToast(res.message, 'info');
    } catch (err) {
      onToast(err.message, 'error');
    }
  };

  const submitClosure = async (ticket) => {
    const cap = closureProofs[ticket.id];
    if (!cap || !cap.file) {
      setClosureTargetTicket(ticket);
      return;
    }
    try {
      const fd = new FormData();
      fd.append('latitude', String(cap.lat));
      fd.append('longitude', String(cap.lng));
      fd.append('capture_mode', cap.captureMode);
      fd.append('capture_nonce', cap.captureNonce);
      fd.append('resolution_note', notes[ticket.id] || '');
      fd.append('purge_media', purgeOnClosure[ticket.id] ? 'true' : 'false');
      fd.append('media', cap.file, cap.file.name);

      const res = await apiRequest(`/api/tickets/${ticket.id}/resolve`, { method: 'POST', body: fd });
      setClosureProofs((prev) => {
        const next = { ...prev };
        delete next[ticket.id];
        return next;
      });
      await refreshAll();
      onToast(res.message, 'success');
    } catch (err) {
      onToast(err.message, 'error');
    }
  };

  const finalizeSolved = async (ticketId, purgeMedia = false) => {
    try {
      const res = await apiRequest(`/api/tickets/${ticketId}/finalize`, {
        method: 'POST',
        body: JSON.stringify({ purge_media: purgeMedia }),
      });
      await refreshAll();
      onToast(res.message, 'success');
    } catch (err) {
      onToast(err.message, 'error');
    }
  };

  const purgeSolvedMedia = async (ticketId) => {
    setMediaBusyId(ticketId);
    try {
      const res = await apiRequest(`/api/tickets/${ticketId}/media`, { method: 'DELETE' });
      await refreshAll();
      onToast(res.message, 'success');
    } catch (err) {
      onToast(err.message, 'error');
    } finally {
      setMediaBusyId(null);
    }
  };

  const activeWorkQueue = filteredTickets.filter((t) =>
    ['ESCALATED', 'OPEN', 'UNDER_CONSTRUCTION'].includes(t.status)
  );
  const probationQueue = filteredTickets.filter((t) => t.status === 'PROVISIONAL_FIX');
  const solvedQueue = filteredTickets.filter((t) => t.status === 'SOLVED');

  return (
    <div className="min-h-screen flex flex-col bg-slate-50">
      {closureTargetTicket && (
        <GeoCameraCapture
          mode="AUTHORITY_CLOSURE"
          category={closureTargetTicket.category}
          targetLat={Number(closureTargetTicket.latitude)}
          targetLng={Number(closureTargetTicket.longitude)}
          onCapture={(res) => {
            setClosureProofs((prev) => ({ ...prev, [closureTargetTicket.id]: res }));
            setClosureTargetTicket(null);
            onToast(`Closure proof captured (${res.captureNonce})!`, 'success');
          }}
          onClose={() => setClosureTargetTicket(null)}
        />
      )}

      {noticeModalTicket && (
        <div className="fixed inset-0 z-50 bg-slate-950/75 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="bg-white rounded-2xl max-w-2xl w-full shadow-2xl border border-slate-200 overflow-hidden">
            <div className="px-5 py-3.5 bg-[#1E3A8A] text-white flex items-center justify-between">
              <h3 className="text-sm font-extrabold">📜 Statutory Notices — {noticeModalTicket.ticket_code}</h3>
              <button type="button" onClick={() => setNoticeModalTicket(null)} className="px-2.5 py-1 rounded bg-blue-950 text-xs font-bold">
                ✕ Close
              </button>
            </div>
            <div className="p-5 space-y-4 max-h-[75vh] overflow-y-auto text-xs">
              {noticeModalTicket.dlp_notice && (
                <pre className="whitespace-pre-wrap p-3 rounded-xl bg-amber-50 border border-amber-300 font-mono-timer text-[11px]">
                  {noticeModalTicket.dlp_notice}
                </pre>
              )}
              {noticeModalTicket.ipgrs_draft && (
                <pre className="whitespace-pre-wrap p-3 rounded-xl bg-rose-50 border border-rose-300 font-mono-timer text-[11px]">
                  {noticeModalTicket.ipgrs_draft}
                </pre>
              )}
              {noticeModalTicket.rti_notice && (
                <pre className="whitespace-pre-wrap p-3 rounded-xl bg-slate-100 border border-slate-300 font-mono-timer text-[11px]">
                  {noticeModalTicket.rti_notice}
                </pre>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Authority-Only Top Header */}
      <header className="sticky top-0 z-40 bg-[#1E3A8A] text-white shadow-lg border-b border-blue-800">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-3 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-xl bg-amber-400 text-[#1E3A8A] flex items-center justify-center font-black text-lg">
              CP
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-lg font-extrabold">CivicPulse Radar — Authority Command</h1>
                <span className="px-2 py-0.5 rounded-full bg-amber-400 text-slate-950 text-[10px] font-extrabold">
                  {user.department || 'GBA Authority'}
                </span>
              </div>
              <p className="text-xs text-blue-200">
                {user.gba_corporation} • City-Wide 369-Ward Access • SHA-256 Ledger: {chainValid ? 'VERIFIED' : 'CHECK'}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2.5">
            <span className="px-3 py-1 rounded-lg bg-blue-950/60 border border-blue-700 text-xs font-bold text-emerald-300">
              {tickets.length} City-Wide Tickets
            </span>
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
        {/* Full City-Wide GBA Live Radar Map */}
        <section className="bg-white rounded-2xl border border-slate-200 shadow-sm overflow-hidden">
          <div className="px-5 py-3.5 bg-slate-50 border-b border-slate-200 space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-base font-extrabold text-slate-900">
                  Full City-Wide GBA Live Radar ({filteredTickets.length} / {tickets.length} Tickets)
                </h2>
                <p className="text-xs text-slate-500">
                  Displays all wards &amp; departments • Citizen personal PII (full_name/email) strictly redacted
                </p>
              </div>
              {selectedTicket && (
                <button
                  type="button"
                  onClick={() => onOpenAuditDrawer(selectedTicket)}
                  className="px-3 py-1.5 rounded-lg bg-[#1E3A8A] text-white text-xs font-bold"
                >
                  🔍 Open {selectedTicket.ticket_code} Audit &amp; 1km Scan
                </button>
              )}
            </div>

            {/* Department & Status Filter Chips */}
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[11px] font-bold text-slate-500 mr-1">Dept:</span>
              {DEPT_FILTERS.map((d) => (
                <button
                  key={d}
                  type="button"
                  onClick={() => setDeptFilter(d)}
                  className={`px-2.5 py-1 rounded-full text-[11px] font-bold ${
                    deptFilter === d ? 'bg-[#1E3A8A] text-white' : 'bg-white border border-slate-300 text-slate-700'
                  }`}
                >
                  {d}
                </button>
              ))}
              <span className="text-[11px] font-bold text-slate-500 ml-2 mr-1">Status:</span>
              {['ALL', ...Object.keys(STATUS_STYLES)].map((st) => (
                <button
                  key={st}
                  type="button"
                  onClick={() => setStatusFilter(st)}
                  className={`px-2.5 py-1 rounded-full text-[11px] font-bold ${
                    statusFilter === st ? 'bg-amber-500 text-slate-950' : 'bg-white border border-slate-300 text-slate-700'
                  }`}
                >
                  {st}
                </button>
              ))}
            </div>
          </div>

          <div ref={mapRef} className="w-full h-[420px] z-10 bg-slate-100" />
          <div className="p-3 bg-slate-50 border-t border-slate-200">
            <MapSignboardLegend />
          </div>
        </section>

        {/* Department Work Queue + PPE Safety Gate + 30m Closure */}
        <section className="space-y-4">
          <div className="flex items-center justify-between">
            <h3 className="text-lg font-extrabold text-slate-900">
              Department Work Queue ({activeWorkQueue.length} Active)
            </h3>
          </div>

          {activeWorkQueue.map((t) => {
            const sla = formatSlaCountdown(t.sla_deadline);
            const cap = closureProofs[t.id];
            return (
              <div key={t.id} className="bg-white rounded-2xl border border-slate-200 shadow-sm p-5 space-y-4">
                <div className="flex flex-col lg:flex-row lg:items-start justify-between gap-4">
                  <div className="space-y-1.5 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono-timer text-xs font-extrabold px-2.5 py-1 rounded-lg bg-[#1E3A8A] text-white">
                        {t.ticket_code}
                      </span>
                      <span className="text-sm font-extrabold text-slate-900">
                        {t.category} — {t.sub_category}
                      </span>
                      <span className="px-2.5 py-0.5 rounded-full text-xs font-extrabold bg-slate-100 text-slate-800">
                        {t.status}
                      </span>
                      <span className="text-xs font-semibold text-slate-500">Reporter: {t.reporter_alias}</span>
                      {t.under_contractor_warranty && (
                        <span className="px-2 py-0.5 rounded-full text-[11px] font-extrabold bg-amber-100 text-amber-900">
                          UNDER CONTRACTOR WARRANTY — ₹0 TAXPAYER COST
                        </span>
                      )}
                      {t.chronic_rework_flag && (
                        <span className="px-2 py-0.5 rounded-full text-[11px] font-extrabold bg-rose-100 text-rose-800">
                          CHRONIC REWORK DEFECT
                        </span>
                      )}
                    </div>
                    <p className="text-xs sm:text-sm text-slate-700">{t.description}</p>
                    <div className="flex flex-wrap gap-3 text-xs text-slate-500">
                      <span className="font-semibold text-[#1E3A8A]">{t.gba_corporation} • Ward #{t.ward_number || '--'} {t.ward_name}</span>
                      <span>• {t.department} ({t.helpline})</span>
                      <span className="font-mono-timer">📍 {t.latitude}, {t.longitude}</span>
                    </div>
                  </div>

                  {!t.media_purged &&
                    (t.media_type === 'video' &&
                    t.media_url &&
                    (t.media_url.endsWith('.mp4') || t.media_url.endsWith('.webm')) ? (
                      <video
                        src={t.media_url}
                        poster={t.before_image_url || t.before_photo_url}
                        controls
                        muted
                        playsInline
                        preload="metadata"
                        className="w-40 h-28 object-cover rounded-xl border border-emerald-300 bg-black"
                      />
                    ) : (
                      (t.before_image_url || t.before_photo_url) && (
                        <img src={t.before_image_url || t.before_photo_url} alt="Redacted Hazard" className="w-32 h-24 object-cover rounded-xl border border-emerald-300" />
                      )
                    ))}

                  <div className="text-left lg:text-right space-y-1 flex-shrink-0">
                    <div className="text-[10px] uppercase font-bold text-slate-400">Fixed-Anchor SLA</div>
                    <div className={`font-mono-timer text-base font-extrabold ${sla.breached ? 'text-rose-600' : 'text-slate-800'}`}>
                      {sla.text}
                    </div>
                    <div className="flex lg:justify-end gap-2 pt-1">
                      <button
                        type="button"
                        onClick={() => onOpenAuditDrawer(t)}
                        className="px-2.5 py-1 rounded bg-blue-50 text-[#1E3A8A] text-[11px] font-bold"
                      >
                        🔗 Audit Trail
                      </button>
                      {(t.ipgrs_draft || t.rti_notice || t.dlp_notice) && (
                        <button
                          type="button"
                          onClick={() => setNoticeModalTicket(t)}
                          className="px-2.5 py-1 rounded bg-slate-900 text-amber-300 text-[11px] font-bold"
                        >
                          📜 Notices
                        </button>
                      )}
                    </div>
                  </div>
                </div>

                {/* Bilingual Field Worker Live-Hazard PPE Safety Gate */}
                <div className={`rounded-xl border p-3.5 space-y-2 ${t.ppe_confirmed_by_crew ? 'bg-emerald-50/60 border-emerald-300' : 'bg-amber-50 border-amber-400'}`}>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-xs font-extrabold text-amber-900">
                      ⚠️ FIELD WORKER LIVE-HAZARD PPE BRIEFING (EN / ಕನ್ನಡ)
                    </span>
                    {t.ppe_confirmed_by_crew ? (
                      <span className="px-2.5 py-0.5 rounded-full bg-emerald-600 text-white text-[11px] font-extrabold">
                        ✅ PPE Confirmed ({formatShortDate(t.ppe_confirmed_at)})
                      </span>
                    ) : (
                      <button
                        type="button"
                        onClick={() => confirmPpe(t.id)}
                        className="px-3.5 py-1.5 rounded-lg bg-amber-500 hover:bg-amber-600 text-slate-950 text-xs font-extrabold"
                      >
                        🦺 Confirm Hazard Read &amp; Mandatory PPE Equipped
                      </button>
                    )}
                  </div>
                  <p className="text-xs font-semibold text-slate-800">{t.ppe_alert_en}</p>
                  <p className="text-xs font-semibold text-slate-700">{t.ppe_alert_kn}</p>
                </div>

                {/* Crew Actions */}
                <div className="bg-slate-50 rounded-xl border border-slate-200 p-3 flex flex-col lg:flex-row lg:items-center justify-between gap-3">
                  <div className="flex flex-wrap items-center gap-2 flex-1">
                    {t.status !== 'UNDER_CONSTRUCTION' && (
                      <button
                        type="button"
                        disabled={!t.ppe_confirmed_by_crew}
                        onClick={() => startWork(t.id)}
                        className="px-3 py-2 rounded-lg bg-amber-500 disabled:bg-slate-200 disabled:text-slate-400 text-slate-950 text-xs font-extrabold"
                      >
                        🚧 Mark Under Construction
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={!t.ppe_confirmed_by_crew}
                      onClick={() => setClosureTargetTicket(t)}
                      className="px-3 py-2 rounded-lg bg-[#1E3A8A] disabled:bg-slate-200 disabled:text-slate-400 text-white text-xs font-extrabold"
                    >
                      📸 {cap ? 'Retake Closure Proof' : 'Capture Live Closure Proof (30m)'}
                    </button>
                    {cap && (
                      <span className="text-[11px] font-bold text-emerald-700">
                        EXIF Ready ({cap.captureNonce})
                      </span>
                    )}
                    <input
                      type="text"
                      value={notes[t.id] || ''}
                      onChange={(e) => setNotes((p) => ({ ...p, [t.id]: e.target.value }))}
                      placeholder="Closure note..."
                      className="flex-1 min-w-[160px] rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs"
                    />
                  </div>
                  <div className="flex flex-wrap items-center gap-3">
                    <label className="inline-flex items-center gap-1.5 cursor-pointer text-[11px] font-bold text-slate-700 select-none">
                      <input
                        type="checkbox"
                        checked={Boolean(purgeOnClosure[t.id])}
                        onChange={(e) => setPurgeOnClosure((p) => ({ ...p, [t.id]: e.target.checked }))}
                        className="w-3.5 h-3.5 accent-rose-600 rounded cursor-pointer"
                      />
                      <span>Purge Media Now (Privacy Shield)</span>
                    </label>
                    <button
                      type="button"
                      disabled={!t.ppe_confirmed_by_crew || !cap}
                      onClick={() => submitClosure(t)}
                      className="px-4 py-2 rounded-xl bg-emerald-600 disabled:bg-slate-200 disabled:text-slate-400 text-white text-xs font-extrabold"
                    >
                      ✅ Submit 4-Point Proof (72h Probation)
                    </button>
                  </div>
                </div>
              </div>
            );
          })}
        </section>

        {/* 72h Probation Graduation Queue */}
        {probationQueue.length > 0 && (
          <section className="bg-white rounded-2xl border border-blue-200 shadow-sm overflow-hidden">
            <div className="px-6 py-3.5 bg-blue-50 border-b border-blue-200 font-extrabold text-sm text-[#1E3A8A]">
              ⏳ Provisional Fixes Under 72h Citizen Probation ({probationQueue.length})
            </div>
            <div className="divide-y divide-slate-100">
              {probationQueue.map((t) => (
                <div key={t.id} className="px-6 py-3 flex flex-wrap items-center justify-between gap-2 text-xs">
                  <div className="flex flex-wrap items-center gap-2">
                    <span>
                      <strong className="font-mono-timer text-[#1E3A8A]">{t.ticket_code}</strong> • {t.sub_category} ({t.probation_hours_remaining}h left)
                    </span>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    {!t.media_purged && (t.before_image_url || t.before_photo_url || t.after_media_url) && (
                      <button
                        type="button"
                        disabled={mediaBusyId === t.id}
                        onClick={() => purgeSolvedMedia(t.id)}
                        className="px-3 py-1.5 rounded-lg bg-rose-50 hover:bg-rose-100 text-rose-700 border border-rose-200 font-bold"
                      >
                        🗑️ Delete Solved Media (Privacy Purge)
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => finalizeSolved(t.id, false)}
                      className="px-3 py-1.5 rounded-lg bg-emerald-600 text-white font-bold"
                    >
                      ✅ Graduate to SOLVED
                    </button>
                    {!t.media_purged && (
                      <button
                        type="button"
                        onClick={() => finalizeSolved(t.id, true)}
                        className="px-3 py-1.5 rounded-lg bg-slate-900 text-amber-300 font-bold"
                      >
                        ✅ SOLVED + Purge Media Now
                      </button>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </section>
        )}

        {/* Solved Tickets — Post-Resolution Privacy Media Purge */}
        {solvedQueue.length > 0 && (
          <section className="bg-white rounded-2xl border border-emerald-200 shadow-sm overflow-hidden">
            <div className="px-6 py-3.5 bg-emerald-50 border-b border-emerald-200 font-extrabold text-sm text-emerald-900">
              ✅ Verified Solved Tickets &amp; Post-Resolution Media Purge ({solvedQueue.length})
            </div>
            <div className="divide-y divide-slate-100">
              {solvedQueue.map((t) => (
                <div key={t.id} className="px-6 py-3.5 flex flex-wrap items-center justify-between gap-3 text-xs">
                  <div className="space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <strong className="font-mono-timer text-[#1E3A8A]">{t.ticket_code}</strong>
                      <span className="font-bold text-slate-800">{t.category} — {t.sub_category}</span>
                      <span className="text-slate-500">Ward #{t.ward_number || '--'} {t.ward_name}</span>
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => onOpenAuditDrawer(t)}
                      className="px-2.5 py-1.5 rounded-lg bg-blue-50 text-[#1E3A8A] font-bold"
                    >
                      🔗 Audit Trail
                    </button>
                    {!t.media_purged && (t.before_image_url || t.before_photo_url || t.after_media_url) && (
                      <button
                        type="button"
                        disabled={mediaBusyId === t.id}
                        onClick={() => purgeSolvedMedia(t.id)}
                        className="px-3 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-700 text-white font-bold shadow-sm"
                      >
                        🗑️ Delete Solved Media (Privacy Purge)
                      </button>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </section>
        )}

        {/* Ward Accountability Leaderboard */}
        <section className="bg-white rounded-2xl border border-slate-200 shadow-sm overflow-hidden">
          <div className="px-6 py-4 bg-slate-50 border-b border-slate-200 font-extrabold text-base text-slate-900">
            Ward Accountability Leaderboard (City-Wide)
          </div>
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-slate-200 text-sm">
              <thead className="bg-slate-50 text-xs uppercase text-slate-500">
                <tr>
                  <th className="px-5 py-3 text-left font-bold">Rank</th>
                  <th className="px-5 py-3 text-left font-bold">GBA Ward</th>
                  <th className="px-5 py-3 text-center font-bold">Total</th>
                  <th className="px-5 py-3 text-center font-bold">Open</th>
                  <th className="px-5 py-3 text-center font-bold">Escalated</th>
                  <th className="px-5 py-3 text-center font-bold">Probation/Solved</th>
                  <th className="px-5 py-3 text-left font-bold">Resolution Rate</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 bg-white">
                {leaderboard.map((row, idx) => (
                  <tr key={row.ward_name}>
                    <td className="px-5 py-3 font-mono-timer font-bold">#{idx + 1}</td>
                    <td className="px-5 py-3">
                      <div className="font-bold">{row.ward_number ? `#${row.ward_number} ` : ''}{row.ward_name}</div>
                      <div className="text-[11px] text-slate-500">{row.gba_corporation}</div>
                    </td>
                    <td className="px-5 py-3 text-center">{row.total_issues}</td>
                    <td className="px-5 py-3 text-center text-red-600 font-bold">{row.open_issues}</td>
                    <td className="px-5 py-3 text-center text-rose-700 font-bold">{row.escalated_issues}</td>
                    <td className="px-5 py-3 text-center text-emerald-600 font-bold">{row.provisional_issues + row.solved_issues}</td>
                    <td className="px-5 py-3 font-bold">{row.resolution_rate}% ({row.grade})</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </main>
    </div>
  );
}
