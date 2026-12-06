import React, { useCallback, useEffect, useState } from 'react';
import AuthLanding from './components/AuthLanding';
import CitizenPortalView from './components/CitizenPortalView';
import AuthorityPortalView from './components/AuthorityPortalView';
import AuditDrawer from './components/AuditDrawer';
import { apiRequest, clearAuthSession, getAuthToken, getStoredUser } from './utils/geo';

export default function App() {
  const [user, setUser] = useState(() => (getAuthToken() ? getStoredUser() : null));
  const [drawerTicket, setDrawerTicket] = useState(null);
  const [auditLogs, setAuditLogs] = useState([]);
  const [chainValid, setChainValid] = useState(true);
  const [refreshTrigger, setRefreshTrigger] = useState(0);
  const [toasts, setToasts] = useState([]);

  const addToast = useCallback((message, type = 'info') => {
    const id = `${Date.now()}_${Math.random()}`;
    setToasts((prev) => [...prev, { id, message, type }]);
    setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 3600);
  }, []);

  // Verify persisted session token on startup + enforce RBAC portal URL lock
  useEffect(() => {
    const token = getAuthToken();
    if (!token) return;
    apiRequest('/api/auth/me')
      .then((me) => setUser(me))
      .catch(() => {
        clearAuthSession();
        setUser(null);
      });
  }, []);

  useEffect(() => {
    if (user?.role === 'CITIZEN' && window.location.pathname.startsWith('/authority')) {
      window.history.replaceState(null, '', '/');
      addToast('Citizen accounts are restricted to the Citizen Portal.', 'warning');
    }
  }, [user?.role, addToast]);

  const openAuditDrawer = useCallback(async (ticket) => {
    setDrawerTicket(ticket);
    try {
      const res = await apiRequest(`/api/audit-logs?ticket_id=${ticket.id}`);
      setAuditLogs(res.audit_logs || []);
      setChainValid(Boolean(res.chain_valid));
    } catch {
      // fallback handled by drawer
    }
  }, []);

  const handleSignOut = () => {
    clearAuthSession();
    setDrawerTicket(null);
    setUser(null);
    addToast('Signed out cleanly.', 'info');
  };

  return (
    <>
      {!user ? (
        <AuthLanding onAuthSuccess={(u) => setUser(u)} onToast={addToast} />
      ) : user.role === 'AUTHORITY' ? (
        <AuthorityPortalView
          user={user}
          onSignOut={handleSignOut}
          onToast={addToast}
          onOpenAuditDrawer={openAuditDrawer}
          refreshTrigger={refreshTrigger}
        />
      ) : (
        <CitizenPortalView
          user={user}
          onSignOut={handleSignOut}
          onToast={addToast}
          onOpenAuditDrawer={openAuditDrawer}
          refreshTrigger={refreshTrigger}
        />
      )}

      <AuditDrawer
        ticket={drawerTicket}
        user={user}
        globalAuditLogs={auditLogs}
        chainValid={chainValid}
        onClose={() => setDrawerTicket(null)}
        onToast={addToast}
        onMediaChanged={(updatedTicket) => {
          if (updatedTicket) setDrawerTicket(updatedTicket);
          setRefreshTrigger((k) => k + 1);
        }}
        onTicketDeleted={() => {
          setDrawerTicket(null);
          setRefreshTrigger((k) => k + 1);
        }}
      />

      {/* Global Toast Host */}
      <div className="fixed bottom-5 right-5 z-50 flex flex-col gap-2 max-w-sm w-full pointer-events-none px-4 sm:px-0">
        {toasts.map((toast) => (
          <div
            key={toast.id}
            className={`pointer-events-auto rounded-xl border px-4 py-3 text-xs sm:text-sm font-semibold shadow-lg ${
              toast.type === 'success'
                ? 'bg-emerald-900 text-white border-emerald-700'
                : toast.type === 'error'
                ? 'bg-red-900 text-white border-red-700'
                : toast.type === 'warning'
                ? 'bg-amber-500 text-slate-950 border-amber-600'
                : 'bg-slate-900 text-white border-slate-700'
            }`}
          >
            {toast.message}
          </div>
        ))}
      </div>
    </>
  );
}
