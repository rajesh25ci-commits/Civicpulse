import React, { useState } from 'react';
import { apiRequest, setAuthSession } from '../utils/geo';

const DEPARTMENTS = [
  'GBA Engineering',
  'GBA Solid Waste Management (BSWML)',
  'GBA Solid Waste & SWD',
  'BESCOM',
  'BWSSB',
  'Traffic Police',
];

const GBA_CORPORATIONS = [
  'Bengaluru West City Corporation',
  'Bengaluru Central City Corporation',
  'Bengaluru East City Corporation',
  'Bengaluru North City Corporation',
  'Bengaluru South City Corporation',
];

export default function AuthLanding({ onAuthSuccess, onToast }) {
  const [selectedRole, setSelectedRole] = useState('CITIZEN'); // 'CITIZEN' | 'AUTHORITY'
  const [mode, setMode] = useState('login'); // 'login' | 'register'
  const [fullName, setFullName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [department, setDepartment] = useState('BESCOM');
  const [gbaCorporation, setGbaCorporation] = useState('Bengaluru West City Corporation');
  const [loading, setLoading] = useState(false);

  const handleSubmit = async (e) => {
    e.preventDefault();
    setLoading(true);
    try {
      const endpoint = mode === 'login' ? '/api/auth/login' : '/api/auth/register';
      const payload =
        mode === 'login'
          ? { email, password }
          : {
              full_name: fullName,
              email,
              password,
              role: selectedRole,
              department: selectedRole === 'AUTHORITY' ? department : null,
              gba_corporation: gbaCorporation,
            };

      const res = await apiRequest(endpoint, {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      const userObj = setAuthSession(res);
      onToast(
        `Signed in as ${userObj.anonymous_alias} (${userObj.role})`,
        'success'
      );
      onAuthSuccess(userObj);
    } catch (err) {
      onToast(err.message, 'error');
    } finally {
      setLoading(false);
    }
  };

  const handleDemoLogin = async (demoEmail, demoPassword, roleLabel) => {
    setLoading(true);
    try {
      const res = await apiRequest('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({ email: demoEmail, password: demoPassword }),
      });
      const userObj = setAuthSession(res);
      onToast(`Demo ${roleLabel} session started (${userObj.anonymous_alias})`, 'success');
      onAuthSuccess(userObj);
    } catch (err) {
      onToast(err.message, 'error');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="min-h-screen bg-gradient-to-br from-slate-950 via-[#1E3A8A] to-slate-900 flex flex-col justify-between">
      {/* Top Brand Bar */}
      <header className="max-w-7xl w-full mx-auto px-4 sm:px-6 lg:px-8 py-5 flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3 text-white">
          <div className="w-11 h-11 rounded-xl bg-gradient-to-br from-amber-400 via-blue-500 to-indigo-900 p-0.5 shadow-lg">
            <div className="w-full h-full bg-[#1E3A8A] rounded-[10px] flex items-center justify-center text-lg font-extrabold">
              <span>C</span>
              <span className="text-amber-400">P</span>
            </div>
          </div>
          <div>
            <h1 className="text-xl font-extrabold tracking-tight">CivicPulse Radar</h1>
            <p className="text-xs text-blue-200">
              Greater Bengaluru Authority (369 Wards • 5 City Corporations)
            </p>
          </div>
        </div>
        <span className="px-3 py-1 rounded-full bg-blue-950/70 border border-blue-700 text-xs font-bold text-amber-300">
          HackBites 4.0 • Zero-Trace Privacy &amp; SLA Engine
        </span>
      </header>

      {/* Main Two-Column Auth Hero */}
      <main className="max-w-6xl w-full mx-auto px-4 sm:px-6 lg:px-8 py-6 grid grid-cols-1 lg:grid-cols-12 gap-8 items-center">
        {/* Left Value Prop + Role Selection Cards */}
        <div className="lg:col-span-6 text-white space-y-6">
          <div className="space-y-3">
            <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full bg-emerald-500/20 border border-emerald-400/40 text-emerald-300 text-xs font-extrabold">
              🛡️ Role-Separated Access &amp; Backend Map Isolation
            </span>
            <h2 className="text-3xl sm:text-4xl font-extrabold tracking-tight leading-tight">
              Tamper-Evident Civic Reporting &amp; Frontline Protection
            </h2>
            <p className="text-sm text-blue-100 leading-relaxed">
              Citizens report live geo-tagged hazards within a strict 1 km personal shield under anonymous
              whistleblower aliases—while GBA &amp; utility officers coordinate city-wide dispatch, PPE safety gates,
              and 4-point closure proofs.
            </p>
          </div>

          {/* Role Picker Cards */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5">
            <button
              type="button"
              onClick={() => setSelectedRole('CITIZEN')}
              className={`text-left rounded-2xl p-4 border-2 transition-all ${
                selectedRole === 'CITIZEN'
                  ? 'bg-white text-slate-900 border-amber-400 shadow-xl'
                  : 'bg-blue-950/50 text-white border-blue-800 hover:border-blue-600'
              }`}
            >
              <div className="flex items-center justify-between">
                <span className="text-2xl">🛡️</span>
                {selectedRole === 'CITIZEN' && (
                  <span className="px-2 py-0.5 rounded-full bg-[#1E3A8A] text-white text-[10px] font-extrabold">
                    SELECTED
                  </span>
                )}
              </div>
              <div className="text-base font-extrabold mt-2">I am a Citizen</div>
              <p className={`text-xs mt-1 ${selectedRole === 'CITIZEN' ? 'text-slate-600' : 'text-blue-200'}`}>
                OpenCV face/plate blurring, anonymous Citizen #XXXX identity, and Personal 1 km Live Map.
              </p>
            </button>

            <button
              type="button"
              onClick={() => setSelectedRole('AUTHORITY')}
              className={`text-left rounded-2xl p-4 border-2 transition-all ${
                selectedRole === 'AUTHORITY'
                  ? 'bg-white text-slate-900 border-amber-400 shadow-xl'
                  : 'bg-blue-950/50 text-white border-blue-800 hover:border-blue-600'
              }`}
            >
              <div className="flex items-center justify-between">
                <span className="text-2xl">🏛️</span>
                {selectedRole === 'AUTHORITY' && (
                  <span className="px-2 py-0.5 rounded-full bg-[#1E3A8A] text-white text-[10px] font-extrabold">
                    SELECTED
                  </span>
                )}
              </div>
              <div className="text-base font-extrabold mt-2">I am a Department Authority</div>
              <p className={`text-xs mt-1 ${selectedRole === 'AUTHORITY' ? 'text-slate-600' : 'text-blue-200'}`}>
                City-wide 369-ward radar, PPE safety gate, 30m closure proof &amp; IPGRS/RTI drafts.
              </p>
            </button>
          </div>

          {/* Discreet 1-Click Stage Demo Logins */}
          <div className="pt-2 flex flex-wrap items-center gap-2.5">
            <span className="text-xs text-blue-200 font-semibold">Stage Quick-Access:</span>
            <button
              type="button"
              disabled={loading}
              onClick={() => handleDemoLogin('citizen@civicpulse.in', 'demo123', 'Citizen')}
              className="px-3.5 py-2 rounded-xl bg-amber-400 hover:bg-amber-300 text-slate-950 text-xs font-extrabold shadow"
            >
              ⚡ Demo Citizen Login
            </button>
            <button
              type="button"
              disabled={loading}
              onClick={() => handleDemoLogin('officer@bescom.gov.in', 'demo123', 'Authority')}
              className="px-3.5 py-2 rounded-xl bg-emerald-400 hover:bg-emerald-300 text-slate-950 text-xs font-extrabold shadow"
            >
              ⚡ Demo Authority Login
            </button>
          </div>
        </div>

        {/* Right: Sign In / Create Account Card */}
        <div className="lg:col-span-6">
          <div className="bg-white rounded-3xl shadow-2xl border border-slate-200 overflow-hidden">
            <div className="px-6 py-4 bg-slate-50 border-b border-slate-200 flex items-center justify-between">
              <div>
                <div className="text-xs font-bold uppercase tracking-wider text-[#1E3A8A]">
                  {selectedRole === 'CITIZEN' ? 'Citizen Whistleblower Portal' : 'Department Authority Portal'}
                </div>
                <h3 className="text-lg font-extrabold text-slate-900">
                  {mode === 'login' ? 'Sign In to Continue' : 'Create Verified Account'}
                </h3>
              </div>
              <div className="inline-flex rounded-xl bg-slate-200 p-1 text-xs font-bold">
                <button
                  type="button"
                  onClick={() => setMode('login')}
                  className={`px-3 py-1.5 rounded-lg ${
                    mode === 'login' ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600'
                  }`}
                >
                  Sign In
                </button>
                <button
                  type="button"
                  onClick={() => setMode('register')}
                  className={`px-3 py-1.5 rounded-lg ${
                    mode === 'register' ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600'
                  }`}
                >
                  Create Account
                </button>
              </div>
            </div>

            <form onSubmit={handleSubmit} className="p-6 space-y-4">
              {mode === 'register' && (
                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    Full Name {selectedRole === 'CITIZEN' && <span className="text-emerald-700">(Kept strictly private)</span>}
                  </label>
                  <input
                    type="text"
                    required
                    value={fullName}
                    onChange={(e) => setFullName(e.target.value)}
                    placeholder={selectedRole === 'CITIZEN' ? 'e.g., Priya Nair' : 'e.g., AE Suresh Babu'}
                    className="w-full rounded-xl border border-slate-300 px-3.5 py-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-[#1E3A8A]"
                  />
                </div>
              )}

              <div>
                <label className="block text-xs font-bold text-slate-700 mb-1">Email Address</label>
                <input
                  type="email"
                  required
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder={selectedRole === 'CITIZEN' ? 'citizen@civicpulse.in' : 'officer@bescom.gov.in'}
                  className="w-full rounded-xl border border-slate-300 px-3.5 py-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-[#1E3A8A]"
                />
              </div>

              <div>
                <label className="block text-xs font-bold text-slate-700 mb-1">Password</label>
                <input
                  type="password"
                  required
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="••••••••"
                  className="w-full rounded-xl border border-slate-300 px-3.5 py-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-[#1E3A8A]"
                />
              </div>

              {mode === 'register' && selectedRole === 'AUTHORITY' && (
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div>
                    <label className="block text-xs font-bold text-slate-700 mb-1">Department</label>
                    <select
                      value={department}
                      onChange={(e) => setDepartment(e.target.value)}
                      className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2.5 text-xs font-semibold"
                    >
                      {DEPARTMENTS.map((d) => (
                        <option key={d} value={d}>
                          {d}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label className="block text-xs font-bold text-slate-700 mb-1">GBA Corporation</label>
                    <select
                      value={gbaCorporation}
                      onChange={(e) => setGbaCorporation(e.target.value)}
                      className="w-full rounded-xl border border-slate-300 bg-white px-3 py-2.5 text-xs font-semibold"
                    >
                      {GBA_CORPORATIONS.map((c) => (
                        <option key={c} value={c}>
                          {c}
                        </option>
                      ))}
                    </select>
                  </div>
                </div>
              )}

              {mode === 'register' && selectedRole === 'CITIZEN' && (
                <div className="rounded-xl bg-emerald-50 border border-emerald-200 p-3 text-xs text-emerald-900">
                  <strong>Privacy Guarantee:</strong> Your real name and email are never exposed to municipal
                  officials. You will receive an auto-generated <strong>Citizen #XXXX</strong> pseudonym.
                </div>
              )}

              <button
                type="submit"
                disabled={loading}
                className="w-full py-3 rounded-xl bg-[#1E3A8A] hover:bg-blue-900 disabled:opacity-60 text-white font-extrabold text-sm shadow-md transition-all"
              >
                {loading
                  ? 'Authenticating...'
                  : mode === 'login'
                  ? 'Sign In'
                  : `Create ${selectedRole === 'CITIZEN' ? 'Anonymous Citizen' : 'Authority'} Account`}
              </button>
            </form>
          </div>
        </div>
      </main>

      <footer className="max-w-7xl w-full mx-auto px-4 sm:px-6 lg:px-8 py-4 text-center text-xs text-blue-200/80">
        Demo Credentials — Citizen: citizen@civicpulse.in / demo123 • Authority: officer@bescom.gov.in / demo123
      </footer>
    </div>
  );
}
