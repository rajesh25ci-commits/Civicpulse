import React, { useEffect, useState } from 'react';
import GeoCameraCapture from './GeoCameraCapture';
import { apiRequest, formatShortDate } from '../utils/geo';

export default function AuditDrawer({
  ticket,
  user,
  globalAuditLogs,
  chainValid,
  onClose,
  onMediaChanged,
  onTicketDeleted,
  onToast,
}) {
  const [detail, setDetail] = useState(null);
  const [showReplaceCamera, setShowReplaceCamera] = useState(false);
  const [mediaBusy, setMediaBusy] = useState(false);

  const reloadDetail = async (ticketId) => {
    try {
      const res = await apiRequest(`/api/tickets/${ticketId}`);
      setDetail(res);
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    if (!ticket) {
      setDetail(null);
      setShowReplaceCamera(false);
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

  const activeTicket = detail?.ticket || ticket;
  const logs = detail?.audit_logs || globalAuditLogs.filter((l) => l.ticket_id === ticket.id);
  const nearby = detail?.nearby_1km_tickets || [];
  const beforeUrl = activeTicket.before_image_url || activeTicket.before_photo_url;
  const isCitizen = user?.role === 'CITIZEN';
  const isAuthority = user?.role === 'AUTHORITY';
  const isResolved = ['PROVISIONAL_FIX', 'SOLVED'].includes(activeTicket.status);
  const hasAnyMedia = Boolean(beforeUrl || activeTicket.after_media_url);

  const handleReplaceCapture = async (cap) => {
    setShowReplaceCamera(false);
    setMediaBusy(true);
    try {
      const fd = new FormData();
      fd.append('latitude', String(cap.lat));
      fd.append('longitude', String(cap.lng));
      fd.append('capture_mode', cap.captureMode);
      fd.append('capture_nonce', cap.captureNonce);
      fd.append('media', cap.file, cap.file.name);
      const res = await apiRequest(`/api/tickets/${activeTicket.id}/media`, { method: 'PUT', body: fd });
      await reloadDetail(activeTicket.id);
      onMediaChanged?.(res.ticket);
      onToast?.(res.message, 'success');
    } catch (err) {
      onToast?.(err.message, 'error');
    } finally {
      setMediaBusy(false);
    }
  };

  const handleDeleteMedia = async () => {
    setMediaBusy(true);
    try {
      const res = await apiRequest(`/api/tickets/${activeTicket.id}/media`, { method: 'DELETE' });
      await reloadDetail(activeTicket.id);
      onMediaChanged?.(res.ticket);
      onToast?.(res.message, 'success');
    } catch (err) {
      onToast?.(err.message, 'error');
    } finally {
      setMediaBusy(false);
    }
  };

  const handleDeleteTicket = async () => {
    if (!window.confirm('Remove this completed ticket from your history?')) return;
    setMediaBusy(true);
    try {
      const res = await apiRequest(`/api/tickets/${activeTicket.id}`, { method: 'DELETE' });
      onToast?.(res.message || 'Completed ticket removed from your history.', 'info');
      onTicketDeleted?.();
    } catch (err) {
      onToast?.(err.message, 'error');
    } finally {
      setMediaBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-slate-950/60 backdrop-blur-xs flex justify-end">
      {showReplaceCamera && (
        <GeoCameraCapture
          mode="CITIZEN_REPORT"
          category={activeTicket.category}
          onCapture={handleReplaceCapture}
          onClose={() => setShowReplaceCamera(false)}
        />
      )}
      <div className="bg-white w-full max-w-xl h-full shadow-2xl border-l border-slate-200 flex flex-col">
        <div className="px-5 py-4 bg-[#1E3A8A] text-white flex items-center justify-between">
          <div>
            <div className="text-[11px] uppercase tracking-wider text-blue-200 font-bold">
              Privacy-Redacted Evidence, 1 km Scan &amp; SHA-256 Ledger
            </div>
            <h3 className="text-base font-extrabold">
              {activeTicket.ticket_code} • {activeTicket.sub_category}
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
            {activeTicket.live_geo_exif_badge && (
              <span className="px-2.5 py-1 rounded-full bg-emerald-100 text-emerald-800 border border-emerald-300">
                LIVE GEO-CAMERA &amp; EXIF VERIFIED
              </span>
            )}
            <span className="px-2.5 py-1 rounded-full bg-blue-100 text-[#1E3A8A]">
              {activeTicket.gba_corporation} • Ward #{activeTicket.ward_number} {activeTicket.ward_name}
            </span>
            <span className="px-2.5 py-1 rounded-full bg-slate-100 text-slate-700">
              Anonymous Reporter: {activeTicket.reporter_alias}
            </span>
          </div>

          {/* Exact Redacted Media Copy + After-Work Proof (renders nothing when media_purged) */}
          {!activeTicket.media_purged && (beforeUrl || activeTicket.after_media_url) && (
            <div className="rounded-xl border-2 border-emerald-400 bg-emerald-50/40 p-3.5 space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-extrabold text-emerald-900">
                  🛡️ SAFE COPY SHARED WITH AUTHORITY
                </span>
                <span className="px-2 py-0.5 rounded-full bg-emerald-600 text-white text-[10px] font-extrabold">
                  PRIVACY VERIFIED
                </span>
              </div>

              <div className="flex flex-wrap gap-1.5 text-[10px] font-bold">
                <span className="px-2 py-0.5 rounded bg-white border border-emerald-200 text-slate-800">
                  Faces Blurred: {activeTicket.faces_blurred_count ?? 0}
                </span>
                <span className="px-2 py-0.5 rounded bg-white border border-emerald-200 text-slate-800">
                  Number Plates Blurred: {activeTicket.plates_blurred_count ?? 0}
                </span>
                <span className="px-2 py-0.5 rounded bg-white border border-emerald-200 text-emerald-800">
                  Device EXIF Stripped
                </span>
              </div>

              <div className={`grid ${activeTicket.after_media_url ? 'grid-cols-2' : 'grid-cols-1'} gap-2.5`}>
                {beforeUrl && (
                  <div className="rounded-lg overflow-hidden border border-emerald-300 bg-white">
                    <div className="px-2 py-1 bg-emerald-100 text-emerald-900 text-[10px] font-extrabold">
                      BEFORE (REDACTED SAFE COPY)
                    </div>
                    {activeTicket.media_type === 'video' &&
                    activeTicket.media_url &&
                    (activeTicket.media_url.endsWith('.mp4') || activeTicket.media_url.endsWith('.webm')) ? (
                      <video
                        src={activeTicket.media_url}
                        poster={beforeUrl}
                        controls
                        muted
                        playsInline
                        preload="metadata"
                        className="w-full h-40 object-cover bg-black"
                      />
                    ) : (
                      <img src={beforeUrl} alt="Redacted Before Proof" className="w-full h-36 object-cover" />
                    )}
                  </div>
                )}

                {activeTicket.after_media_url && (
                  <div className="rounded-lg overflow-hidden border border-blue-300 bg-white">
                    <div className="px-2 py-1 bg-blue-100 text-blue-900 text-[10px] font-extrabold">
                      AFTER-WORK CLOSURE PROOF
                    </div>
                    <img src={activeTicket.after_media_url} alt="Redacted After Proof" className="w-full h-36 object-cover" />
                  </div>
                )}
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                <div className="flex flex-wrap items-center gap-2">
                  {isCitizen && !isResolved && (
                    <button
                      type="button"
                      disabled={mediaBusy}
                      onClick={() => setShowReplaceCamera(true)}
                      className="px-3 py-1.5 rounded-lg bg-[#1E3A8A] hover:bg-blue-900 text-white text-[11px] font-extrabold"
                    >
                      🔄 Retake / Replace Live Capture
                    </button>
                  )}

                  {isCitizen && (activeTicket.status === 'SOLVED' || activeTicket.status === 'RESOLVED') && (
                    <button
                      type="button"
                      disabled={mediaBusy}
                      onClick={handleDeleteTicket}
                      className="px-3 py-1.5 rounded-full bg-white hover:bg-rose-50 text-rose-600 border border-rose-300 text-[11px] font-extrabold"
                    >
                      🗑️ Delete
                    </button>
                  )}

                  {isResolved && hasAnyMedia && (isCitizen || isAuthority) && (
                    <button
                      type="button"
                      disabled={mediaBusy}
                      onClick={handleDeleteMedia}
                      className="px-3 py-1.5 rounded-lg bg-rose-600 hover:bg-rose-700 text-white text-[11px] font-extrabold"
                    >
                      🗑️ Delete Solved Media (Privacy Purge)
                    </button>
                  )}
                </div>

                {beforeUrl && (
                  <a
                    href={beforeUrl}
                    download={`${activeTicket.ticket_code}_safe_redacted.jpg`}
                    className="px-3 py-1.5 rounded-lg bg-emerald-700 hover:bg-emerald-800 text-white text-[11px] font-extrabold shadow-sm"
                  >
                    ⬇️ Download Safe Copy
                  </a>
                )}
              </div>
            </div>
          )}

          {/* 1 km Cross-Departmental Corridor Scan */}
          <div className="rounded-xl border border-indigo-200 bg-indigo-50/50 p-4 space-y-2">
            <div className="flex items-center justify-between">
              <span className="font-extrabold text-[#1E3A8A]">
                📡 1 km Cross-Departmental Neighborhood Hazard Scan
              </span>
              <span className="px-2.5 py-0.5 rounded-full bg-[#1E3A8A] text-white font-mono-timer font-extrabold">
                Corridor Score: {activeTicket.corridor_score}/10
              </span>
            </div>
            <p className="text-slate-700">{activeTicket.corridor_summary}</p>
            {(activeTicket.fix_sequence || []).length > 0 && (
              <div className="bg-white rounded-lg p-3 border border-indigo-100 space-y-1">
                <div className="font-bold text-slate-800">Joint Multi-Agency Fix Sequence:</div>
                {activeTicket.fix_sequence.map((s, idx) => (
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

          {/* Statutory Notices */}
          {(activeTicket.dlp_notice || activeTicket.ipgrs_draft || activeTicket.rti_notice) && (
            <div className="rounded-xl border border-amber-300 bg-amber-50/60 p-4 space-y-2">
              <div className="font-extrabold text-amber-900">📜 Auto-Generated Statutory Notices</div>
              {activeTicket.dlp_notice && (
                <pre className="whitespace-pre-wrap bg-white p-2.5 rounded border border-amber-200 text-[11px] font-mono-timer">
                  {activeTicket.dlp_notice}
                </pre>
              )}
              {activeTicket.ipgrs_draft && (
                <pre className="whitespace-pre-wrap bg-white p-2.5 rounded border border-rose-200 text-[11px] font-mono-timer">
                  {activeTicket.ipgrs_draft}
                </pre>
              )}
              {activeTicket.rti_notice && (
                <pre className="whitespace-pre-wrap bg-white p-2.5 rounded border border-slate-200 text-[11px] font-mono-timer">
                  {activeTicket.rti_notice}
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
