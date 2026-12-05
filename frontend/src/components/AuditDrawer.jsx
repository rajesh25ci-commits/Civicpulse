import React, { useEffect, useState } from 'react';
import { apiRequest, formatShortDate } from '../utils/geo';

export default function AuditDrawer({ ticket, globalAuditLogs, chainValid, onClose }) {
  const [detail, setDetail] = useState(null);

  useEffect(() => {
    if (!ticket) {
      setDetail(null);
      return;
    }
    let active = true;
    apiRequest(`/api/tickets/${ticket.id}`)
      .then((res) => {
        if (active) setDetail(res);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [ticket?.id]);

  if (!ticket) return null;

  const logs = detail?.audit_logs || globalAuditLogs.filter((l) => l.ticket_id === ticket.id);
  const nearby = detail?.nearby_1km_tickets || [];

  return (
    <div className="fixed inset-0 z-50 bg-slate-950/60 backdrop-blur-xs flex justify-end">
      <div className="bg-white w-full max-w-xl h-full shadow-2xl border-l border-slate-200 flex flex-col">
        <div className="px-5 py-4 bg-[#1E3A8A] text-white flex items-center justify-between">
          <div>
            <div className="text-[11px] uppercase tracking-wider text-blue-200 font-bold">
              1 km Corridor Scan &amp; SHA-256 Tamper-Proof Ledger
            </div>
            <h3 className="text-base font-extrabold">
              {ticket.ticket_code} • {ticket.sub_category}
            </h3>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="px-3 py-1.5 rounded-lg bg-blue-950 hover:bg-red-600 text-xs font-bold"
          >
            ✕ Close
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-5 space-y-5 text-xs">
          {/* Badges */}
          <div className="flex flex-wrap gap-1.5 font-bold">
            {ticket.live_geo_exif_badge && (
              <span className="px-2.5 py-1 rounded-full bg-emerald-100 text-emerald-800 border border-emerald-300">
                LIVE GEO-CAMERA &amp; EXIF VERIFIED
              </span>
            )}
            <span className="px-2.5 py-1 rounded-full bg-blue-100 text-[#1E3A8A]">
              {ticket.gba_corporation} • Ward #{ticket.ward_number} {ticket.ward_name}
            </span>
            <span className="px-2.5 py-1 rounded-full bg-slate-100 text-slate-700">
              Anonymous Reporter: {ticket.reporter_alias}
            </span>
          </div>

          {/* 1 km Cross-Departmental Corridor Scan */}
          <div className="rounded-xl border border-indigo-200 bg-indigo-50/50 p-4 space-y-2">
            <div className="flex items-center justify-between">
              <span className="font-extrabold text-[#1E3A8A]">
                📡 1 km Cross-Departmental Neighborhood Hazard Scan
              </span>
              <span className="px-2.5 py-0.5 rounded-full bg-[#1E3A8A] text-white font-mono-timer font-extrabold">
                Corridor Score: {ticket.corridor_score}/10
              </span>
            </div>
            <p className="text-slate-700">{ticket.corridor_summary}</p>
            {(ticket.fix_sequence || []).length > 0 && (
              <div className="bg-white rounded-lg p-3 border border-indigo-100 space-y-1">
                <div className="font-bold text-slate-800">Joint Multi-Agency Fix Sequence:</div>
                {ticket.fix_sequence.map((s, idx) => (
                  <div key={idx} className="text-slate-600">
                    {s}
                  </div>
                ))}
              </div>
            )}
            {nearby.length > 0 && (
              <div className="space-y-1.5 pt-1">
                <div className="font-bold text-slate-700">Connected Hazards Within 1 km ({nearby.length}):</div>
                {nearby.map((n) => (
                  <div key={n.id} className="flex items-center justify-between bg-white px-2.5 py-1.5 rounded-lg border border-slate-200">
                    <span>
                      <strong className="font-mono-timer text-[#1E3A8A]">{n.ticket_code}</strong> • {n.category} ({n.agency_short_name})
                    </span>
                    <span className="font-mono-timer font-bold text-slate-600">{n.distance_meters}m</span>
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Statutory Notices (if DLP or Escalated) */}
          {(ticket.dlp_notice || ticket.ipgrs_draft || ticket.rti_notice) && (
            <div className="rounded-xl border border-amber-300 bg-amber-50/60 p-4 space-y-2">
              <div className="font-extrabold text-amber-900">📜 Auto-Generated Statutory Notices</div>
              {ticket.dlp_notice && (
                <pre className="whitespace-pre-wrap bg-white p-2.5 rounded border border-amber-200 text-[11px] font-mono-timer">
                  {ticket.dlp_notice}
                </pre>
              )}
              {ticket.ipgrs_draft && (
                <pre className="whitespace-pre-wrap bg-white p-2.5 rounded border border-rose-200 text-[11px] font-mono-timer">
                  {ticket.ipgrs_draft}
                </pre>
              )}
              {ticket.rti_notice && (
                <pre className="whitespace-pre-wrap bg-white p-2.5 rounded border border-slate-200 text-[11px] font-mono-timer">
                  {ticket.rti_notice}
                </pre>
              )}
            </div>
          )}

          {/* SHA-256 Tamper-Evident Audit Chain */}
          <div className="space-y-2.5">
            <div className="flex items-center justify-between">
              <h4 className="font-extrabold text-slate-900">🔗 SHA-256 Tamper-Proof Audit Trail</h4>
              <span
                className={`px-2 py-0.5 rounded-full text-[10px] font-extrabold ${
                  chainValid ? 'bg-emerald-100 text-emerald-800' : 'bg-red-100 text-red-700'
                }`}
              >
                {chainValid ? '✓ Cryptographic Chain Valid' : '⚠ Chain Mismatch'}
              </span>
            </div>

            {logs.map((log) => (
              <div key={log.id} className="rounded-xl border border-slate-200 bg-slate-50 p-3 space-y-1">
                <div className="flex items-center justify-between">
                  <span className="font-extrabold text-[#1E3A8A]">{log.event_type}</span>
                  <span className="text-[10px] text-slate-500">{formatShortDate(log.created_at)}</span>
                </div>
                <div className="text-[11px] text-slate-700">Actor: {log.actor_alias}</div>
                <div className="font-mono-timer text-[10px] text-slate-500 break-all">
                  prev: {log.prev_hash.slice(0, 18)}... → hash: {log.current_hash.slice(0, 22)}...
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
