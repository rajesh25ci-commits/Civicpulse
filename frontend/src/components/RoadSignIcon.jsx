import React, { useState } from 'react';
import L from 'leaflet';

export const STATUS_STYLES = {
  OPEN: {
    label: 'OPEN (Active Hazard)',
    border: '#DC2626',
    fill: '#FEF2F2',
    badge: '!',
    badgeBg: '#DC2626',
    animClass: 'sign-pulse-open',
  },
  UNDER_CONSTRUCTION: {
    label: 'UNDER CONSTRUCTION (Crew On-Site)',
    border: '#D97706',
    fill: '#FFFBEB',
    badge: '🚧',
    badgeBg: '#D97706',
    animClass: '',
  },
  PROVISIONAL_FIX: {
    label: 'PROVISIONAL FIX (72h Probation)',
    border: '#2563EB',
    fill: '#EFF6FF',
    badge: '⏳',
    badgeBg: '#2563EB',
    animClass: '',
  },
  ESCALATED: {
    label: 'ESCALATED (SLA Breached)',
    border: '#BE123C',
    fill: '#FFF1F2',
    badge: '🚨',
    badgeBg: '#BE123C',
    animClass: 'sign-flash-escalated',
  },
  SOLVED: {
    label: 'SOLVED (Verified Closed)',
    border: '#16A34A',
    fill: '#F0FDF4',
    badge: '✅',
    badgeBg: '#16A34A',
    animClass: '',
  },
};

function getCategoryPictogramSvg(category, strokeColor) {
  switch (category) {
    case 'Electrical':
      // High-voltage lightning bolt / pole pictogram
      return `<path d="M22 12L15 21h5l-2 9 7-9h-5l2-9z" fill="${strokeColor}" />`;
    case 'Water Supply':
      // Burst pipe / water droplet pictogram
      return `<path d="M20 12c-3.5 5-6 8-6 11a6 6 0 0 0 12 0c0-3-2.5-6-6-11z" fill="${strokeColor}" />`;
    case 'Garbage & Solid Waste':
      // Trash-bin & waste-pile pictogram
      return `<rect x="15" y="18" width="10" height="11" rx="1.5" fill="none" stroke="${strokeColor}" stroke-width="2"/><path d="M13.5 18h13M17.5 18v-2h5v2M18 21v5M22 21v5" stroke="${strokeColor}" stroke-width="1.8" stroke-linecap="round"/>`;
    case 'Sanitation':
      // Drain grate / manhole pictogram
      return `<circle cx="20" cy="21" r="6.5" fill="none" stroke="${strokeColor}" stroke-width="2.2"/><path d="M15.5 21h9M20 16.5v9" stroke="${strokeColor}" stroke-width="2"/>`;
    case 'Traffic':
      // Traffic signal pictogram
      return `<rect x="16" y="12" width="8" height="17" rx="2.5" fill="${strokeColor}"/><circle cx="20" cy="16" r="1.4" fill="#FCA5A5"/><circle cx="20" cy="20.5" r="1.4" fill="#FDE047"/><circle cx="20" cy="25" r="1.4" fill="#86EFAC"/>`;
    case 'Roads':
    default:
      // Road dip / pothole pictogram
      return `<path d="M11 24h4c1.2 2.4 3 3.5 5 3.5s3.8-1.1 5-3.5h4" fill="none" stroke="${strokeColor}" stroke-width="2.5" stroke-linecap="round"/><path d="M14 17h12" stroke="${strokeColor}" stroke-width="2" stroke-dasharray="3 2"/>`;
  }
}

export function createRoadSignDivIcon(category, status) {
  const st = STATUS_STYLES[status] || STATUS_STYLES.OPEN;
  const pictogram = getCategoryPictogramSvg(category, st.border);

  const html = `
    <div class="relative ${st.animClass}" style="width:42px;height:46px;">
      <svg width="42" height="46" viewBox="0 0 40 44" xmlns="http://www.w3.org/2000/svg">
        <path d="M20 2 L37 33 L3 33 Z" fill="${st.fill}" stroke="${st.border}" stroke-width="3.2" stroke-linejoin="round"/>
        ${pictogram}
        <path d="M20 33 L20 42" stroke="#334155" stroke-width="3" stroke-linecap="round"/>
      </svg>
      <span style="position:absolute;top:-5px;right:-4px;min-width:17px;height:17px;padding:0 3px;border-radius:999px;background:${st.badgeBg};color:#fff;font-size:10px;font-weight:800;display:flex;align-items:center;justify-content:center;border:1.5px solid #fff;box-shadow:0 1px 4px rgba(0,0,0,.35);">
        ${st.badge}
      </span>
    </div>
  `;

  return L.divIcon({
    className: 'road-sign-marker',
    html,
    iconSize: [42, 46],
    iconAnchor: [21, 44],
    popupAnchor: [0, -38],
  });
}

export function MapSignboardLegend() {
  const [collapsed, setCollapsed] = useState(false);

  return (
    <div className="bg-white/95 backdrop-blur rounded-xl border border-slate-200 shadow-sm p-3 text-xs">
      <div className="flex items-center justify-between gap-2">
        <span className="font-extrabold text-slate-900">Real-World Road-Sign Legend</span>
        <button
          type="button"
          onClick={() => setCollapsed((v) => !v)}
          className="text-[11px] font-bold text-[#1E3A8A] hover:underline"
        >
          {collapsed ? 'Show' : 'Collapse'}
        </button>
      </div>
      {!collapsed && (
        <div className="mt-2.5 space-y-2">
          <div className="grid grid-cols-2 sm:grid-cols-5 gap-2">
            {Object.entries(STATUS_STYLES).map(([key, st]) => (
              <div key={key} className="flex items-center gap-1.5 bg-slate-50 px-2 py-1.5 rounded-lg border border-slate-200">
                <span
                  className="w-5 h-5 rounded-full flex items-center justify-center text-[10px] text-white font-bold flex-shrink-0"
                  style={{ backgroundColor: st.badgeBg }}
                >
                  {st.badge}
                </span>
                <span className="text-[11px] font-semibold text-slate-700 leading-tight">{st.label}</span>
              </div>
            ))}
          </div>
          <div className="flex flex-wrap items-center gap-2 pt-1 border-t border-slate-200 text-[11px] font-semibold text-slate-700">
            <span className="font-bold text-slate-500">Sign Pictograms:</span>
            <span className="px-2 py-0.5 rounded bg-slate-100 border border-slate-200">🕳️ Roads</span>
            <span className="px-2 py-0.5 rounded bg-amber-50 border border-amber-300 text-amber-900 font-bold">🗑️ Garbage &amp; Solid Waste</span>
            <span className="px-2 py-0.5 rounded bg-slate-100 border border-slate-200">🌊 Storm Drain / SWD</span>
            <span className="px-2 py-0.5 rounded bg-slate-100 border border-slate-200">⚡ Electrical</span>
            <span className="px-2 py-0.5 rounded bg-slate-100 border border-slate-200">💧 Water / Sewage</span>
            <span className="px-2 py-0.5 rounded bg-slate-100 border border-slate-200">🚦 Traffic</span>
          </div>
        </div>
      )}
    </div>
  );
}
