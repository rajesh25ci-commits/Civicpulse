import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import L from 'leaflet';
import GeoCameraCapture from './GeoCameraCapture';
import { createRoadSignDivIcon, MapSignboardLegend, STATUS_STYLES } from './RoadSignIcon';
import { apiRequest, formatShortDate, formatSlaCountdown, RR_NAGAR_LAT, RR_NAGAR_LNG } from '../utils/geo';

const DEPT_FILTERS = ['ALL', 'Roads', 'Garbage & Solid Waste', 'Sanitation', 'Electrical', 'Water Supply', 'Traffic'];

const TIER_DEFINITIONS = [
  { tier: 1, short: 'Tier 1', title: 'Ward Field Engineer', color: 'bg-sky-600' },
  { tier: 2, short: 'Tier 2', title: 'Sub-Division AEE', color: 'bg-amber-500' },
  { tier: 3, short: 'Tier 3', title: 'Zonal Joint Commissioner', color: 'bg-rose-600' },
  { tier: 4, short: 'Tier 4', title: 'GBA Chief Commissioner', color: 'bg-purple-700' },
];

export default function AuthorityPortalView({ user, onSignOut, onToast, onOpenAuditDrawer, refreshTrigger = 0 }) {
  const [tickets, setTickets] = useState([]);
  const [leaderboard, setLeaderboard] = useState([]);
  const [chainValid, setChainValid] = useState(true);
  const [deptFilter, setDeptFilter] = useState('ALL');
  const [statusFilter, setStatusFilter] = useState('ALL');
  const [selectedArea, setSelectedArea] = useState('ALL');
  const [activeTier, setActiveTier] = useState(() => Number(user?.authority_tier || 1));
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [expandedVoterRolls, setExpandedVoterRolls] = useState({});
  const [selectedTicketId, setSelectedTicketId] = useState(null);

  const [closureTargetTicket, setClosureTargetTicket] = useState(null);
  const [closureProofs, setClosureProofs] = useState({});
  const [purgeOnClosure, setPurgeOnClosure] = useState({});
  const [notes, setNotes] = useState({});
  const [noticeModalTicket, setNoticeModalTicket] = useState(null);
  const [mediaBusyId, setMediaBusyId] = useState(null);
  const [activePhotoIdx, setActivePhotoIdx] = useState({});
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

  // 3-second real-time auto-sync so live Citizen submissions & votes appear automatically
  useEffect(() => {
    const pollId = setInterval(() => {
      refreshAll({ silent: true });
    }, 3000);
    return () => clearInterval(pollId);
  }, [refreshAll]);

  const filteredTickets = useMemo(
    () =>
      tickets.filter((t) => {
        if (deptFilter !== 'ALL' && t.category !== deptFilter) return false;
        if (statusFilter !== 'ALL' && t.status !== statusFilter) return false;
        return true;
      }),
    [tickets, deptFilter, statusFilter]
  );

  const unresolvedAll = useMemo(
    () =>
      filteredTickets
        .filter((t) => ['ESCALATED', 'OPEN', 'UNDER_CONSTRUCTION', 'REOPENED_VETO'].includes(t.status))
        .sort((a, b) => {
          const redDiff = (b.high_priority_red ? 1 : 0) - (a.high_priority_red ? 1 : 0);
          if (redDiff !== 0) return redDiff;
          const tierDiff = Number(b.escalation_level || 1) - Number(a.escalation_level || 1);
          if (tierDiff !== 0) return tierDiff;
          return Number(b.vote_count || 1) - Number(a.vote_count || 1);
        }),
    [filteredTickets]
  );

  const completedAll = useMemo(
    () => filteredTickets.filter((t) => ['PROVISIONAL_FIX', 'SOLVED', 'RESOLVED'].includes(t.status)),
    [filteredTickets]
  );

  // Build Area Clusters for Left Floating Sidebar, Area Cards & Tier 4 Accountability Scorecard
  const areaSummaries = useMemo(() => {
    const map = {};
    for (const t of unresolvedAll) {
      const area = t.area_name || 'RR Nagar';
      if (!map[area]) {
        map[area] = {
          areaName: area,
          pendingCount: 0,
          mergedCount: 0,
          singleCount: 0,
          totalVotes: 0,
          redCriticalCount: 0,
          escalatedCount: 0,
        };
      }
      const entry = map[area];
      entry.pendingCount += 1;
      if (Number(t.report_count || 1) > 1 || Number(t.vote_count || 1) > 1) {
        entry.mergedCount += 1;
      } else {
        entry.singleCount += 1;
      }
      entry.totalVotes += Number(t.vote_count || 1);
      if (t.high_priority_red || Number(t.vote_count || 1) > 5) {
        entry.redCriticalCount += 1;
      }
      if (t.status === 'ESCALATED' || Number(t.escalation_level || 1) >= 3) {
        entry.escalatedCount += 1;
      }
    }
    return Object.values(map).sort(
      (a, b) => b.redCriticalCount - a.redCriticalCount || b.totalVotes - a.totalVotes || b.pendingCount - a.pendingCount
    );
  }, [unresolvedAll]);

  // Tier tab badge counts across active unresolved tickets
  const tierBadgeCounts = useMemo(
    () => ({
      1: unresolvedAll.length,
      2: unresolvedAll.filter((t) => Number(t.escalation_level || 1) >= 2).length,
      3: unresolvedAll.filter((t) => Number(t.escalation_level || 1) >= 3).length,
      4: unresolvedAll.filter((t) => Number(t.escalation_level || 1) >= 4).length,
    }),
    [unresolvedAll]
  );

  // Scope workspace pending tickets by selectedArea and activeTier presentation filter
  const visiblePendingQueue = useMemo(() => {
    let list = unresolvedAll;
    if (selectedArea !== 'ALL') {
      list = list.filter((t) => (t.area_name || 'RR Nagar') === selectedArea);
    }
    if (activeTier === 2) {
      const t2 = list.filter((t) => Number(t.escalation_level || 1) >= 2);
      if (t2.length > 0) return t2;
    } else if (activeTier === 3) {
      const t3 = list.filter((t) => Number(t.escalation_level || 1) >= 3);
      if (t3.length > 0) return t3;
    } else if (activeTier === 4) {
      return list;
    }
    return list;
  }, [unresolvedAll, selectedArea, activeTier]);

  const completedGroupedByArea = useMemo(() => {
    const groups = {};
    for (const t of completedAll) {
      const area = t.area_name || 'RR Nagar';
      if (selectedArea !== 'ALL' && area !== selectedArea) continue;
      if (!groups[area]) groups[area] = [];
      groups[area].push(t);
    }
    return Object.entries(groups);
  }, [completedAll, selectedArea]);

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
      if (['OPEN', 'UNDER_CONSTRUCTION', 'ESCALATED', 'REOPENED_VETO'].includes(t.status)) {
        const ringColor = t.high_priority_red
          ? '#DC2626'
          : t.status === 'UNDER_CONSTRUCTION'
          ? '#D97706'
          : '#DC2626';
        L.circle([t.latitude, t.longitude], {
          radius: 200,
          color: ringColor,
          weight: t.high_priority_red ? 2.2 : 1.2,
          opacity: 0.65,
          fillColor: ringColor,
          fillOpacity: t.high_priority_red ? 0.16 : 0.09,
        }).addTo(markersLayerRef.current);
      }

      const icon = createRoadSignDivIcon(t.category, t.high_priority_red ? 'ESCALATED' : t.status);
      const marker = L.marker([t.latitude, t.longitude], { icon });
      marker.on('click', () => setSelectedTicketId(t.id));
      marker.bindPopup(`
        <div style="min-width:230px;font-family:Inter,sans-serif;">
          <strong style="color:#1E3A8A;">${t.ticket_code}</strong> • <strong>${t.status}</strong> • <strong>Tier ${t.escalation_level || 1}</strong><br/>
          <div style="font-weight:800;margin-top:2px;">${t.category} — 📍 ${t.area_name || 'RR Nagar'}</div>
          <div style="font-size:11px;color:#DC2626;font-weight:800;margin-top:2px;">🗳️ ${t.vote_count || 1} Citizen Votes ${t.high_priority_red ? '• 🚩 RED PRIORITY' : ''}</div>
          <div style="font-size:11px;color:#1E3A8A;">${t.gba_corporation} • Ward #${t.ward_number || '--'} ${t.ward_name}</div>
          <div style="font-size:11px;color:#475569;margin-top:2px;">Lead Reporter: ${t.reporter_alias}</div>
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

  const simulateEscalation = async (ticketId) => {
    try {
      const res = await apiRequest(`/api/tickets/${ticketId}/simulate-escalation`, { method: 'POST' });
      await refreshAll();
      onToast(res.message, 'warning');
    } catch (err) {
      onToast(err.message, 'error');
    }
  };

  const runTierPrivilegeAction = async (ticketId, endpoint, toastType = 'warning') => {
    try {
      const res = await apiRequest(`/api/tickets/${ticketId}/${endpoint}`, { method: 'POST' });
      await refreshAll();
      onToast(res.message, toastType);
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

  const criticalCount = unresolvedAll.filter((t) => t.high_priority_red || t.urgency === 'Critical' || t.status === 'ESCALATED').length;
  const totalClusteredCitizenVotes = tickets.reduce((acc, t) => acc + Math.max(1, Number(t.vote_count || 1)), 0);

  return (
    <div className="min-h-screen flex flex-col bg-slate-100">
      {closureTargetTicket && (
        <GeoCameraCapture
          mode="AUTHORITY_CLOSURE"
          category={closureTargetTicket.category}
          targetLat={closureTargetTicket.latitude}
          targetLng={closureTargetTicket.longitude}
          onCapture={(cap) => {
            setClosureProofs((prev) => ({ ...prev, [closureTargetTicket.id]: cap }));
            setClosureTargetTicket(null);
            onToast(`Closure proof captured (${cap.captureNonce})`, 'success');
          }}
          onClose={() => setClosureTargetTicket(null)}
        />
      )}

      {noticeModalTicket && (
        <div className="fixed inset-0 z-50 bg-slate-950/75 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="bg-white rounded-2xl max-w-2xl w-full shadow-2xl border border-slate-200 overflow-hidden">
            <div className="px-5 py-3.5 bg-[#0F172A] text-white flex items-center justify-between border-b-2 border-[#D97706]">
              <h3 className="text-sm font-extrabold">📜 Statutory Notices — {noticeModalTicket.ticket_code}</h3>
              <button type="button" onClick={() => setNoticeModalTicket(null)} className="px-2.5 py-1 rounded bg-slate-800 text-xs font-bold">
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

      {/* Authority-Only Top Header — Command-Center Navy & Gold Theme */}
      <header className="sticky top-0 z-40 bg-[#0F172A] text-white shadow-xl border-b-2 border-[#D97706]">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-3 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-xl bg-gradient-to-br from-[#F59E0B] to-[#D97706] text-[#0F172A] flex items-center justify-center font-black text-lg shadow">
              🏛️
            </div>
            <div>
              <div className="flex flex-wrap items-center gap-2">
                <h1 className="text-lg font-extrabold tracking-tight">CivicPulse Radar</h1>
                <span className="px-2.5 py-0.5 rounded bg-[#1E3A8A] border border-amber-400/70 text-[#F59E0B] text-[11px] font-extrabold uppercase tracking-wide">
                  🏛️ Municipal Command &amp; SLA Enforcement Console
                </span>
                <span className="px-2 py-0.5 rounded bg-[#F59E0B] text-slate-950 text-[10px] font-extrabold">
                  Logged in as Tier {user.authority_tier || 4} • {user.department || 'GBA'}
                </span>
              </div>
              <p className="text-xs text-slate-300">
                {user.gba_corporation} • {user.anonymous_alias} • SHA-256 Ledger: {chainValid ? 'VERIFIED' : 'CHECK'}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2.5">
            <span className="px-3 py-1 rounded-lg bg-[#1E3A8A] border border-amber-400/50 text-xs font-extrabold text-[#F59E0B]">
              {unresolvedAll.length} Pending • {totalClusteredCitizenVotes} Citizen Votes
            </span>
            <button
              type="button"
              onClick={onSignOut}
              className="px-3.5 py-1.5 rounded-lg bg-[#F59E0B] hover:bg-amber-400 text-[#0F172A] text-xs font-extrabold shadow-sm"
            >
              Sign Out
            </button>
          </div>
        </div>

        {/* 4-Tier Authority Role Bar + Demo Tier Switcher */}
        <div className="bg-[#111C35] border-t border-slate-800">
          <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-2 flex flex-wrap items-center justify-between gap-2">
            <span className="text-[11px] font-extrabold uppercase tracking-wider text-amber-300">
              Demo Tier Switcher (Presentation Mode):
            </span>
            <div className="flex flex-wrap items-center gap-1.5">
              {TIER_DEFINITIONS.map((td) => {
                const isSelected = activeTier === td.tier;
                const count = tierBadgeCounts[td.tier] || 0;
                return (
                  <button
                    key={td.tier}
                    type="button"
                    onClick={() => setActiveTier(td.tier)}
                    className={`px-3 py-1.5 rounded-lg text-xs font-extrabold flex items-center gap-2 transition-all border ${
                      isSelected
                        ? 'bg-[#F59E0B] text-[#0F172A] border-amber-300 shadow'
                        : 'bg-[#0F172A] text-slate-200 border-slate-700 hover:border-amber-400'
                    }`}
                  >
                    <span>
                      {td.short}: {td.title}
                    </span>
                    <span
                      className={`px-1.5 py-0.5 rounded-full text-[10px] font-mono-timer font-black ${
                        isSelected
                          ? 'bg-[#0F172A] text-[#F59E0B]'
                          : count > 0 && td.tier >= 3
                          ? 'bg-red-600 text-white'
                          : 'bg-slate-800 text-slate-200'
                      }`}
                    >
                      {count}
                    </span>
                  </button>
                );
              })}
            </div>
          </div>
        </div>
      </header>

      <main className="flex-1 max-w-7xl w-full mx-auto px-4 sm:px-6 lg:px-8 py-6 space-y-6">
        {/* Executive Command Center KPI Strip */}
        <section className="grid grid-cols-2 lg:grid-cols-4 gap-3">
          <div className="bg-[#0F172A] text-white rounded-xl border border-[#1E3A8A] p-3.5 shadow-sm">
            <div className="text-[10px] uppercase tracking-wider font-bold text-slate-400">Active Work Spots</div>
            <div className="font-mono-timer text-2xl font-black text-white mt-0.5">{unresolvedAll.length}</div>
          </div>
          <div className="bg-[#0F172A] text-white rounded-xl border border-[#D97706] p-3.5 shadow-sm">
            <div className="text-[10px] uppercase tracking-wider font-bold text-amber-300">Red Flagged / Escalated</div>
            <div className="font-mono-timer text-2xl font-black text-[#F59E0B] mt-0.5">{criticalCount}</div>
          </div>
          <div className="bg-[#0F172A] text-white rounded-xl border border-[#1E3A8A] p-3.5 shadow-sm">
            <div className="text-[10px] uppercase tracking-wider font-bold text-slate-400">Citizen Voting Polls</div>
            <div className="font-mono-timer text-2xl font-black text-sky-300 mt-0.5">{totalClusteredCitizenVotes}</div>
          </div>
          <div className="bg-[#0F172A] text-white rounded-xl border border-[#1E3A8A] p-3.5 shadow-sm">
            <div className="text-[10px] uppercase tracking-wider font-bold text-slate-400">Completed / Probation</div>
            <div className="font-mono-timer text-2xl font-black text-emerald-400 mt-0.5">{completedAll.length}</div>
          </div>
        </section>

        {/* Full City-Wide GBA Live Radar Map */}
        <section className="bg-white rounded-xl border-2 border-[#1E3A8A]/25 shadow-md overflow-hidden">
          <div className="px-5 py-3.5 bg-[#0F172A] text-white border-b-2 border-[#D97706] space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h2 className="text-base font-extrabold text-white">
                  Full City-Wide GBA Live Radar ({filteredTickets.length} / {tickets.length} Master Spots)
                </h2>
                <p className="text-xs text-slate-300">
                  Spatial 30m clustering + Citizen ID polls • &gt;5 votes triggers 🔴 Red Priority &amp; Tier 3 Payout Freeze
                </p>
              </div>
              {selectedTicket && (
                <button
                  type="button"
                  onClick={() => onOpenAuditDrawer(selectedTicket)}
                  className="px-3 py-1.5 rounded-lg bg-[#D97706] hover:bg-amber-500 text-slate-950 text-xs font-extrabold shadow"
                >
                  🔍 Open {selectedTicket.ticket_code} Audit &amp; 1km Scan
                </button>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[11px] font-bold text-amber-300 mr-1">Dept:</span>
              {DEPT_FILTERS.map((d) => (
                <button
                  key={d}
                  type="button"
                  onClick={() => setDeptFilter(d)}
                  className={`px-2.5 py-1 rounded text-[11px] font-bold ${
                    deptFilter === d
                      ? 'bg-[#D97706] text-slate-950'
                      : 'bg-slate-800 border border-slate-700 text-slate-200 hover:border-amber-400'
                  }`}
                >
                  {d}
                </button>
              ))}
              <span className="text-[11px] font-bold text-amber-300 ml-2 mr-1">Status:</span>
              {['ALL', ...Object.keys(STATUS_STYLES)].map((st) => (
                <button
                  key={st}
                  type="button"
                  onClick={() => setStatusFilter(st)}
                  className={`px-2.5 py-1 rounded text-[11px] font-bold ${
                    statusFilter === st
                      ? 'bg-[#F59E0B] text-slate-950'
                      : 'bg-slate-800 border border-slate-700 text-slate-200 hover:border-amber-400'
                  }`}
                >
                  {st}
                </button>
              ))}
            </div>
          </div>

          <div ref={mapRef} className="w-full h-[380px] z-10 bg-slate-100" />
          <div className="p-3 bg-slate-50 border-t border-slate-200">
            <MapSignboardLegend />
          </div>
        </section>

        {/* Tier 4 City-Wide Area Accountability Scorecard */}
        {activeTier === 4 && areaSummaries.length > 0 && (
          <section className="bg-white rounded-xl border-2 border-purple-500/40 shadow-md overflow-hidden">
            <div className="px-5 py-3 bg-[#0F172A] text-white border-b border-purple-500/50 flex items-center justify-between">
              <h3 className="text-sm font-extrabold text-amber-300">
                🏛️ Tier 4 City-Wide Area Accountability Scorecard
              </h3>
              <span className="text-[11px] text-slate-300">Click any area below to inspect red-flagged clusters</span>
            </div>
            <div className="overflow-x-auto">
              <table className="min-w-full divide-y divide-slate-200 text-xs">
                <thead className="bg-slate-50 text-slate-600 uppercase">
                  <tr>
                    <th className="px-4 py-2.5 text-left font-extrabold">Area</th>
                    <th className="px-4 py-2.5 text-center font-extrabold">Open Clusters</th>
                    <th className="px-4 py-2.5 text-center font-extrabold">Merged / Single</th>
                    <th className="px-4 py-2.5 text-center font-extrabold">Escalated / Frozen</th>
                    <th className="px-4 py-2.5 text-center font-extrabold">🔴 Red (&gt;5 Votes)</th>
                    <th className="px-4 py-2.5 text-center font-extrabold">Total Votes</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 bg-white">
                  {areaSummaries.map((ar) => (
                    <tr
                      key={ar.areaName}
                      onClick={() => setSelectedArea(ar.areaName)}
                      className="cursor-pointer hover:bg-amber-50/60"
                    >
                      <td className="px-4 py-2.5 font-extrabold text-[#1E3A8A]">📍 {ar.areaName}</td>
                      <td className="px-4 py-2.5 text-center font-bold">{ar.pendingCount}</td>
                      <td className="px-4 py-2.5 text-center">
                        {ar.mergedCount} Merged • {ar.singleCount} Single
                      </td>
                      <td className="px-4 py-2.5 text-center text-rose-700 font-bold">{ar.escalatedCount}</td>
                      <td className="px-4 py-2.5 text-center">
                        {ar.redCriticalCount > 0 ? (
                          <span className="px-2 py-0.5 rounded-full bg-red-600 text-white font-black">
                            🚩 {ar.redCriticalCount}
                          </span>
                        ) : (
                          '0'
                        )}
                      </td>
                      <td className="px-4 py-2.5 text-center font-mono-timer font-extrabold">{ar.totalVotes}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        )}

        {/* Two-Column Workspace: Left Floating Area Pending Menu + Right Active Pending Workspace */}
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
          {/* 1. Left Floating Sidebar Menu Bar ("Things to Be Solved — By Area") */}
          <aside className="lg:col-span-3 lg:sticky lg:top-28 bg-[#0F172A] text-white rounded-2xl border-2 border-[#1E3A8A] shadow-xl overflow-hidden">
            <div className="px-4 py-3.5 bg-[#111C35] border-b border-[#D97706]/60 flex items-center justify-between">
              <div>
                <div className="text-[10px] font-extrabold uppercase tracking-wider text-[#F59E0B]">
                  Pending Dispatch Menu
                </div>
                <h3 className="text-sm font-extrabold text-white">Things to Be Solved — By Area</h3>
              </div>
              <button
                type="button"
                onClick={() => setMobileMenuOpen((v) => !v)}
                className="lg:hidden px-2 py-1 rounded bg-slate-800 text-xs font-bold"
              >
                {mobileMenuOpen ? '▲' : '▼'}
              </button>
            </div>

            <div className={`p-3 space-y-1.5 ${mobileMenuOpen ? 'block' : 'hidden lg:block'}`}>
              <button
                type="button"
                onClick={() => setSelectedArea('ALL')}
                className={`w-full text-left px-3 py-2.5 rounded-xl flex items-center justify-between text-xs font-extrabold transition-all ${
                  selectedArea === 'ALL'
                    ? 'bg-[#F59E0B] text-[#0F172A] shadow'
                    : 'bg-slate-900/70 text-slate-200 hover:bg-slate-800 border border-slate-800'
                }`}
              >
                <span>📍 All Pending Areas</span>
                <span
                  className={`px-2 py-0.5 rounded-full font-mono-timer text-[11px] font-black ${
                    selectedArea === 'ALL' ? 'bg-[#0F172A] text-[#F59E0B]' : 'bg-[#1E3A8A] text-white'
                  }`}
                >
                  {unresolvedAll.length}
                </span>
              </button>

              {areaSummaries.length === 0 ? (
                <div className="text-xs text-slate-400 text-center py-4">
                  No unresolved spots in active queue.
                </div>
              ) : (
                areaSummaries.map((ar) => {
                  const isSel = selectedArea === ar.areaName;
                  return (
                    <button
                      key={ar.areaName}
                      type="button"
                      onClick={() => setSelectedArea(ar.areaName)}
                      className={`w-full text-left px-3 py-2.5 rounded-xl flex items-center justify-between gap-2 text-xs font-bold transition-all ${
                        isSel
                          ? 'bg-[#1E3A8A] text-white border-2 border-[#F59E0B] shadow'
                          : 'bg-slate-900/60 text-slate-200 hover:bg-slate-800 border border-slate-800'
                      }`}
                    >
                      <div className="min-w-0 flex items-center gap-2">
                        {ar.redCriticalCount > 0 && (
                          <span
                            title="Contains >5 vote Red-Flagged hazard"
                            className="w-2.5 h-2.5 rounded-full bg-red-500 animate-pulse flex-shrink-0"
                          />
                        )}
                        <div className="truncate">
                          <div className="font-extrabold truncate">📍 {ar.areaName}</div>
                          <div className="text-[10px] text-slate-300">
                            {ar.totalVotes} vote{ar.totalVotes > 1 ? 's' : ''}
                          </div>
                        </div>
                      </div>
                      <span
                        className={`px-2 py-0.5 rounded-full font-mono-timer text-[11px] font-black flex-shrink-0 ${
                          ar.redCriticalCount > 0
                            ? 'bg-red-600 text-white'
                            : isSel
                            ? 'bg-[#F59E0B] text-[#0F172A]'
                            : 'bg-slate-800 text-amber-300'
                        }`}
                      >
                        {ar.pendingCount}
                      </span>
                    </button>
                  );
                })
              )}
            </div>
          </aside>

          {/* 2. Right Main Active Pending Workspace */}
          <div className="lg:col-span-9 space-y-5">
            {/* Area-Tagged Cluster Cards Bar */}
            {areaSummaries.length > 0 && (
              <section className="space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-sm font-extrabold uppercase tracking-wider text-[#0F172A]">
                    📍 Area-Tagged Problem Clusters ({areaSummaries.length})
                  </h3>
                  {selectedArea !== 'ALL' && (
                    <button
                      type="button"
                      onClick={() => setSelectedArea('ALL')}
                      className="px-3 py-1 rounded-lg bg-[#0F172A] text-[#F59E0B] text-xs font-extrabold border border-[#D97706]"
                    >
                      ← All Areas
                    </button>
                  )}
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-3">
                  {areaSummaries.map((ar) => {
                    const isSel = selectedArea === ar.areaName;
                    return (
                      <button
                        key={ar.areaName}
                        type="button"
                        onClick={() => setSelectedArea(isSel ? 'ALL' : ar.areaName)}
                        className={`text-left rounded-xl p-3.5 border-2 transition-all shadow-sm ${
                          ar.redCriticalCount > 0
                            ? isSel
                              ? 'bg-red-50 border-red-600 ring-2 ring-red-400/40'
                              : 'bg-white border-red-400 hover:border-red-600'
                            : isSel
                            ? 'bg-blue-50 border-[#1E3A8A] ring-2 ring-amber-400/40'
                            : 'bg-white border-[#1E3A8A]/25 hover:border-[#1E3A8A]'
                        }`}
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-sm font-black text-[#0F172A]">📍 {ar.areaName}</span>
                          {ar.redCriticalCount > 0 && (
                            <span className="px-2 py-0.5 rounded-full bg-red-600 text-white text-[10px] font-black">
                              🚩 {ar.redCriticalCount} RED CRITICAL
                            </span>
                          )}
                        </div>
                        <div className="mt-2 flex items-center justify-between text-xs text-slate-600">
                          <span>
                            <strong>{ar.pendingCount}</strong> Active ({ar.mergedCount} Merged • {ar.singleCount} Single)
                          </span>
                          <span className="font-mono-timer font-extrabold text-[#1E3A8A]">
                            🗳️ {ar.totalVotes} Votes
                          </span>
                        </div>
                      </button>
                    );
                  })}
                </div>
              </section>
            )}

            {/* Active Unresolved Work Queue */}
            <section className="space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-lg font-extrabold text-slate-900">
                  {selectedArea === 'ALL' ? 'All Pending Areas' : `📍 ${selectedArea} — Pending Work`} ({visiblePendingQueue.length})
                </h3>
                <span className="text-xs font-bold text-[#1E3A8A]">
                  Viewing {TIER_DEFINITIONS.find((d) => d.tier === activeTier)?.short}:{' '}
                  {TIER_DEFINITIONS.find((d) => d.tier === activeTier)?.title}
                </span>
              </div>

              {visiblePendingQueue.length === 0 ? (
                <div className="bg-white rounded-xl border border-slate-200 p-8 text-center text-sm text-slate-500">
                  Zero active pending hazards in this view.
                </div>
              ) : (
                visiblePendingQueue.map((t) => {
                  const sla = formatSlaCountdown(t.sla_deadline);
                  const cap = closureProofs[t.id];
                  const voteCount = Number(t.vote_count || 1);
                  const isRedPriority = Boolean(t.high_priority_red || voteCount > 5);
                  const voterRoll = Array.isArray(t.voter_ids) ? t.voter_ids : [];
                  const rollOpen = Boolean(expandedVoterRolls[t.id]);
                  const evidenceList =
                    Array.isArray(t.evidence_photos) && t.evidence_photos.length > 0
                      ? t.evidence_photos
                      : [t.before_image_url || t.before_photo_url].filter(Boolean);
                  const curIdx = Math.min(activePhotoIdx[t.id] || 0, Math.max(0, evidenceList.length - 1));
                  const activePhotoUrl = evidenceList[curIdx] || t.before_image_url || t.before_photo_url;
                  const votePct = Math.min(100, Math.round((voteCount / 5) * 100));

                  return (
                    <div
                      key={t.id}
                      className={`rounded-xl p-5 space-y-4 shadow-md border-2 ${
                        isRedPriority
                          ? 'bg-red-50/30 border-red-600 ring-2 ring-red-500/25'
                          : 'bg-white border-[#1E3A8A]/25'
                      }`}
                    >
                      <div className="flex flex-col lg:flex-row lg:items-start justify-between gap-4">
                        <div className="space-y-2 flex-1">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="font-mono-timer text-xs font-extrabold px-2.5 py-1 rounded bg-[#0F172A] text-[#F59E0B] border border-[#D97706]">
                              {t.ticket_code}
                            </span>
                            <span className="px-2 py-0.5 rounded bg-sky-100 text-[#1E3A8A] text-xs font-extrabold">
                              📍 {t.area_name || 'RR Nagar'}
                            </span>
                            <span className="text-sm font-extrabold text-slate-900">
                              {t.category} — {t.sub_category}
                            </span>
                            <span className="px-2.5 py-0.5 rounded text-xs font-extrabold bg-[#1E3A8A] text-white">
                              {t.status}
                            </span>
                            <span className="px-2.5 py-0.5 rounded text-xs font-extrabold bg-slate-900 text-amber-300 border border-amber-400/50">
                              Tier {t.escalation_level || 1}
                            </span>

                            {isRedPriority && (
                              <span className="px-2.5 py-0.5 rounded bg-red-600 text-white text-xs font-black shadow">
                                🚩 RED PRIORITY • {voteCount}+ CITIZEN VOTES
                              </span>
                            )}
                            {t.payment_frozen && (
                              <span className="px-2.5 py-0.5 rounded bg-rose-900 text-amber-200 text-xs font-extrabold border border-rose-500">
                                🔒 Contractor Payout Frozen
                              </span>
                            )}
                            {Number(t.report_count || 1) > 1 && (
                              <span className="px-2.5 py-0.5 rounded bg-gradient-to-r from-[#D97706] to-red-600 text-white text-xs font-black">
                                🔥 {t.report_count} Citizens Reported This Spot
                              </span>
                            )}
                          </div>

                          <p className="text-xs sm:text-sm text-slate-700">{t.description}</p>
                          {t.escalation_reason && (
                            <div className="text-[11px] font-bold text-rose-800 bg-rose-50 border border-rose-200 rounded-lg px-2.5 py-1 inline-block">
                              ⚡ {t.escalation_reason}
                            </div>
                          )}

                          <div className="flex flex-wrap gap-3 text-xs text-slate-500">
                            <span className="font-semibold text-[#1E3A8A]">
                              {t.gba_corporation} • Ward #{t.ward_number || '--'} {t.ward_name}
                            </span>
                            <span>• {t.department} ({t.helpline})</span>
                            <span className="font-mono-timer">📍 {t.latitude}, {t.longitude}</span>
                          </div>

                          {/* Citizen Voting Poll Panel */}
                          <div className="rounded-xl bg-slate-50 border border-slate-200 p-3 space-y-2">
                            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                              <span className="font-extrabold text-[#0F172A]">
                                🗳️ Citizen Voting Poll:{' '}
                                <span className={isRedPriority ? 'text-red-600' : 'text-[#1E3A8A]'}>
                                  {isRedPriority
                                    ? `${voteCount} / 5 Critical Threshold Reached (RED)`
                                    : `${voteCount} / 5 Votes`}
                                </span>
                              </span>
                              <button
                                type="button"
                                onClick={() => setExpandedVoterRolls((prev) => ({ ...prev, [t.id]: !rollOpen }))}
                                className="px-2.5 py-0.5 rounded bg-white border border-slate-300 hover:border-[#1E3A8A] text-[11px] font-bold text-[#1E3A8A]"
                              >
                                {rollOpen ? '▲ Hide Citizen Voter Roll' : `▼ Citizen Voter Roll (${voterRoll.length || voteCount})`}
                              </button>
                            </div>
                            <div className="w-full h-2.5 rounded-full bg-slate-200 overflow-hidden">
                              <div
                                style={{ width: `${votePct}%` }}
                                className={`h-full transition-all ${isRedPriority ? 'bg-red-600' : 'bg-[#2563EB]'}`}
                              />
                            </div>
                            {rollOpen && (
                              <div className="pt-1 flex flex-wrap gap-1.5">
                                {(voterRoll.length > 0
                                  ? voterRoll
                                  : [{ citizen_id: t.reporter_alias, voted_at: t.created_at }]
                                ).map((v, vi) => (
                                  <span
                                    key={`${v.citizen_id}_${vi}`}
                                    className="px-2 py-0.5 rounded-full bg-white border border-slate-300 text-[10px] font-mono-timer font-bold text-slate-700"
                                  >
                                    {v.citizen_id} • {formatShortDate(v.voted_at)}
                                  </span>
                                ))}
                              </div>
                            )}
                          </div>

                          {/* Horizontal Thumbnail Gallery strip for Merged Citizen Captures */}
                          {!t.media_purged && evidenceList.length > 0 && (
                            <div className="pt-1 space-y-1">
                              <div className="text-[10px] font-extrabold uppercase tracking-wide text-[#1E3A8A]">
                                📸 Evidence Gallery ({evidenceList.length} Redacted Capture{evidenceList.length > 1 ? 's' : ''})
                              </div>
                              <div className="flex items-center gap-2 overflow-x-auto pb-1">
                                {evidenceList.map((url, idx) => (
                                  <button
                                    key={`${url}_${idx}`}
                                    type="button"
                                    onClick={() => setActivePhotoIdx((prev) => ({ ...prev, [t.id]: idx }))}
                                    className={`flex-shrink-0 w-16 h-12 rounded-lg overflow-hidden border-2 transition-all ${
                                      idx === curIdx
                                        ? 'border-[#D97706] ring-2 ring-amber-400/50 scale-105'
                                        : 'border-slate-300 opacity-80 hover:opacity-100'
                                    }`}
                                  >
                                    <img src={url} alt={`Spot evidence ${idx + 1}`} className="w-full h-full object-cover bg-black" />
                                  </button>
                                ))}
                              </div>
                            </div>
                          )}
                        </div>

                        {!t.media_purged && (activePhotoUrl || t.media_url) && (
                          <div className="w-full sm:w-60 flex-shrink-0 rounded-xl overflow-hidden border-2 border-[#1E3A8A] bg-slate-950 shadow-md">
                            <div className="px-2.5 py-1 bg-[#0F172A] text-[#F59E0B] text-[10px] font-extrabold flex items-center justify-between border-b border-[#D97706]/40">
                              <span>🛡️ Zero-PII + AI Boxes ({curIdx + 1}/{Math.max(1, evidenceList.length)})</span>
                              <span>{t.media_type === 'video' && curIdx === 0 ? '🎥 10s Video' : '📸 Photo'}</span>
                            </div>
                            {t.media_type === 'video' &&
                            curIdx === 0 &&
                            t.media_url &&
                            (t.media_url.endsWith('.mp4') || t.media_url.endsWith('.webm')) ? (
                              <video
                                src={t.media_url}
                                poster={activePhotoUrl}
                                controls
                                muted
                                playsInline
                                preload="metadata"
                                className="w-full h-36 object-contain bg-black"
                              />
                            ) : (
                              <img
                                src={activePhotoUrl}
                                alt="Redacted Hazard Evidence"
                                className="w-full h-36 object-contain bg-black"
                              />
                            )}
                          </div>
                        )}

                        <div className="text-left lg:text-right space-y-1.5 flex-shrink-0">
                          <div className="text-[10px] uppercase font-bold text-[#D97706]">Official Fixed-Anchor SLA</div>
                          <div
                            className={`font-mono-timer text-base font-black px-2.5 py-1 rounded bg-[#0F172A] inline-block border ${
                              sla.breached ? 'text-rose-400 border-rose-500' : 'text-[#F59E0B] border-[#D97706]'
                            }`}
                          >
                            {sla.text}
                          </div>
                          <div className="flex flex-wrap lg:justify-end gap-1.5 pt-1">
                            <button
                              type="button"
                              onClick={() => onOpenAuditDrawer(t)}
                              className="px-2.5 py-1 rounded bg-[#1E3A8A] text-white hover:bg-blue-900 text-[11px] font-bold"
                            >
                              🔗 Audit Trail
                            </button>
                            <button
                              type="button"
                              onClick={() => simulateEscalation(t.id)}
                              className="px-2.5 py-1 rounded bg-amber-500 hover:bg-amber-400 text-slate-950 text-[11px] font-extrabold"
                            >
                              ⚡ Fast-Forward SLA / Escalate Tier
                            </button>
                            {(t.ipgrs_draft || t.rti_notice || t.dlp_notice) && (
                              <button
                                type="button"
                                onClick={() => setNoticeModalTicket(t)}
                                className="px-2.5 py-1 rounded bg-[#0F172A] text-[#F59E0B] border border-[#D97706] text-[11px] font-bold"
                              >
                                📜 Notices
                              </button>
                            )}
                          </div>
                        </div>
                      </div>

                      {/* Bilingual Field Worker Live-Hazard PPE Safety Gate */}
                      <div
                        className={`rounded-xl border p-3.5 space-y-2 ${
                          t.ppe_confirmed_by_crew ? 'bg-emerald-50/60 border-emerald-300' : 'bg-amber-50 border-amber-400'
                        }`}
                      >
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

                      {/* Tier-Specific Command & Field Execution Controls */}
                      <div className="bg-slate-50 rounded-xl border border-slate-200 p-3 flex flex-col gap-3">
                        <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3">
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
                              className="flex-1 min-w-[150px] rounded-lg border border-slate-300 bg-white px-3 py-2 text-xs"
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
                              <span>Purge Media Now</span>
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

                        {/* Tier 2 / Tier 3 / Tier 4 Privileged Governance Actions */}
                        {activeTier >= 2 && (
                          <div className="pt-2 border-t border-slate-200 flex flex-wrap items-center gap-2">
                            {activeTier >= 2 && (
                              <button
                                type="button"
                                onClick={() => runTierPrivilegeAction(t.id, 'aee-warning', 'warning')}
                                className="px-3 py-1.5 rounded-lg bg-amber-100 hover:bg-amber-200 border border-amber-400 text-amber-950 text-xs font-extrabold"
                              >
                                {t.aee_warning_issued
                                  ? '✅ AEE Warning Issued'
                                  : '🚨 Dispatch Backup Crew / Issue AEE Warning'}
                              </button>
                            )}
                            {activeTier >= 3 && (
                              <button
                                type="button"
                                onClick={() => runTierPrivilegeAction(t.id, 'zonal-show-cause', 'error')}
                                className="px-3 py-1.5 rounded-lg bg-rose-100 hover:bg-rose-200 border border-rose-400 text-rose-950 text-xs font-extrabold"
                              >
                                {t.zonal_show_cause_issued
                                  ? '✅ Zonal Show-Cause Issued'
                                  : '⚖️ Issue Zonal Show-Cause Order'}
                              </button>
                            )}
                            {activeTier === 4 && (
                              <button
                                type="button"
                                onClick={() => runTierPrivilegeAction(t.id, 'blacklist-contractor', 'error')}
                                className="px-3 py-1.5 rounded-lg bg-purple-900 hover:bg-purple-800 text-white text-xs font-extrabold"
                              >
                                {t.contractor_blacklist_flagged
                                  ? '⛔ Blacklist Flagged'
                                  : '⛔ Flag Contractor for Blacklist'}
                              </button>
                            )}
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })
              )}
            </section>
          </div>
        </div>

        {/* 3. Bottom Section ("Area-Wise Completion History") */}
        <section className="bg-white rounded-2xl border-2 border-[#1E3A8A]/25 shadow-md overflow-hidden">
          <div className="px-6 py-4 bg-[#0F172A] text-white border-b-2 border-emerald-500 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-base font-extrabold text-white">
                ✅ Completion History by Area ({completedAll.length} Probation / Solved)
              </h3>
              <p className="text-xs text-slate-300">
                {selectedArea === 'ALL'
                  ? 'Showing completed & 72h probation repairs grouped across all areas'
                  : `Showing completed & 72h probation history for 📍 ${selectedArea}`}
              </p>
            </div>
            {selectedArea !== 'ALL' && (
              <button
                type="button"
                onClick={() => setSelectedArea('ALL')}
                className="px-3 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 text-amber-300 text-xs font-bold border border-slate-600"
              >
                Show All Areas
              </button>
            )}
          </div>

          {completedGroupedByArea.length === 0 ? (
            <div className="p-6 text-center text-xs text-slate-500">
              No completed or 72h provisional repairs logged for this area yet.
            </div>
          ) : (
            <div className="p-5 space-y-5">
              {completedGroupedByArea.map(([areaName, items]) => (
                <div key={areaName} className="rounded-xl border border-slate-200 overflow-hidden">
                  <div className="px-4 py-2.5 bg-slate-100 border-b border-slate-200 flex items-center justify-between">
                    <span className="text-xs font-extrabold text-[#0F172A]">
                      📍 {areaName} Completed &amp; Probation History ({items.length})
                    </span>
                    <span className="text-[11px] font-bold text-emerald-700">SHA-256 Anchored</span>
                  </div>
                  <div className="divide-y divide-slate-100">
                    {items.map((t) => (
                      <div key={t.id} className="px-4 py-3 flex flex-wrap items-center justify-between gap-3 text-xs">
                        <div className="space-y-0.5">
                          <div className="flex flex-wrap items-center gap-2">
                            <strong className="font-mono-timer text-[#1E3A8A]">{t.ticket_code}</strong>
                            <span className="font-bold text-slate-800">
                              {t.category} — {t.sub_category}
                            </span>
                            <span className="px-2 py-0.5 rounded bg-sky-100 text-[#1E3A8A] text-[10px] font-extrabold">
                              📍 {t.area_name || areaName}
                            </span>
                            <span
                              className={`px-2 py-0.5 rounded text-[10px] font-extrabold ${
                                t.status === 'SOLVED'
                                  ? 'bg-emerald-100 text-emerald-800'
                                  : 'bg-blue-100 text-blue-800'
                              }`}
                            >
                              {t.status}
                            </span>
                          </div>
                          <div className="text-[11px] text-slate-500">
                            {t.status === 'SOLVED'
                              ? `Solved: ${formatShortDate(t.resolved_at)}`
                              : `Provisional 72h Probation (${t.probation_hours_remaining}h left)`}{' '}
                            • SLA Adhered • 🔒 SHA-256 Verified
                          </div>
                        </div>

                        <div className="flex flex-wrap items-center gap-2">
                          <button
                            type="button"
                            onClick={() => onOpenAuditDrawer(t)}
                            className="px-2.5 py-1 rounded bg-blue-50 text-[#1E3A8A] font-bold"
                          >
                            🔗 Audit Trail
                          </button>
                          {t.status === 'PROVISIONAL_FIX' && (
                            <>
                              <button
                                type="button"
                                onClick={() => finalizeSolved(t.id, false)}
                                className="px-2.5 py-1 rounded bg-emerald-600 text-white font-bold"
                              >
                                ✅ Graduate to SOLVED
                              </button>
                              {!t.media_purged && (
                                <button
                                  type="button"
                                  onClick={() => finalizeSolved(t.id, true)}
                                  className="px-2.5 py-1 rounded bg-slate-900 text-amber-300 font-bold"
                                >
                                  ✅ SOLVED + Purge Media
                                </button>
                              )}
                            </>
                          )}
                          {!t.media_purged && (t.before_image_url || t.before_photo_url || t.after_media_url) && (
                            <button
                              type="button"
                              disabled={mediaBusyId === t.id}
                              onClick={() => purgeSolvedMedia(t.id)}
                              className="px-2.5 py-1 rounded bg-rose-50 hover:bg-rose-100 text-rose-700 border border-rose-200 font-bold"
                            >
                              🗑️ Purge Media
                            </button>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>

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
