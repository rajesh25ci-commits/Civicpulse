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

  // Two-step Brevo Email OTP verification state
  const [signupStep, setSignupStep] = useState(1); // 1 = Gmail Entry, 2 = OTP Verify + Password Create
  const [otpCode, setOtpCode] = useState('');
  const [otpVerified, setOtpVerified] = useState(false);
  const [otpVerificationToken, setOtpVerificationToken] = useState('');
  const [otpBanner, setOtpBanner] = useState('');
  const [devOtpHint, setDevOtpHint] = useState('');

  const resetSignupOtpState = () => {
    setSignupStep(1);
    setOtpCode('');
    setOtpVerified(false);
    setOtpVerificationToken('');
    setOtpBanner('');
    setDevOtpHint('');
    setPassword('');
  };

  const handleModeSwitch = (nextMode) => {
    setMode(nextMode);
    resetSignupOtpState();
  };

  const handleSendOtp = async () => {
    if (!email.trim() || !fullName.trim()) {
      onToast('Enter your full name and Gmail address first.', 'warning');
      return;
    }
    setLoading(true);
    try {
      const res = await apiRequest('/api/auth/send-otp', {
        method: 'POST',
        body: JSON.stringify({
          email: email.trim(),
          full_name: fullName.trim(),
          role: selectedRole,
        }),
      });
      setSignupStep(2);
      setOtpVerified(false);
      setOtpVerificationToken('');
      setOtpCode('');
      setOtpBanner(res.message || `6-digit OTP sent to ${email.trim()}`);
      setDevOtpHint(res.dev_otp_hint || '');
      onToast(
        res.dev_otp_hint
          ? `Dev OTP issued: ${res.dev_otp_hint}`
          : `Verification OTP sent to ${email.trim()} via Brevo!`,
        'success'
      );
    } catch (err) {
      onToast(err.message, 'error');
    } finally {
      setLoading(false);
    }
  };

  const handleVerifyOtp = async () => {
    if (!otpCode.trim() || otpCode.trim().length !== 6) {
      onToast('Enter the 6-digit verification OTP.', 'warning');
      return;
    }
    setLoading(true);
    try {
      const res = await apiRequest('/api/auth/verify-otp', {
        method: 'POST',
        body: JSON.stringify({
          email: email.trim(),
          otp: otpCode.trim(),
        }),
      });
      setOtpVerified(Boolean(res.verified));
      setOtpVerificationToken(res.otp_verification_token || '');
      setOtpBanner(res.message || 'Email verified! Create your password below.');
      onToast('Email OTP verified! You can now create your password.', 'success');
    } catch (err) {
      onToast(err.message, 'error');
    } finally {
      setLoading(false);
    }
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (mode === 'register' && (!otpVerified || !otpVerificationToken)) {
      onToast('Complete Brevo email OTP verification before creating a password.', 'warning');
      return;
    }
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
              otp_verification_token: otpVerificationToken,
            };

      const res = await apiRequest(endpoint, {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      const userObj = setAuthSession(res);
      onToast(`Signed in as ${userObj.anonymous_alias} (${userObj.role})`, 'success');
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
              🛡️ Role-Separated Access &amp; Brevo Verified Onboarding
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
                  ? 'bg-[#F0FDF4] text-slate-900 border-[#059669] shadow-xl'
                  : 'bg-blue-950/50 text-white border-blue-800 hover:border-emerald-400'
              }`}
            >
              <div className="flex items-center justify-between">
                <span className="text-2xl">🌱</span>
                {selectedRole === 'CITIZEN' && (
                  <span className="px-2 py-0.5 rounded-full bg-[#059669] text-white text-[10px] font-extrabold">
                    SELECTED
                  </span>
                )}
              </div>
              <div className="text-base font-extrabold mt-2">I am a Citizen</div>
              <p className={`text-xs mt-1 ${selectedRole === 'CITIZEN' ? 'text-slate-600' : 'text-blue-200'}`}>
                Emerald &amp; Sky Civic Portal, Zero-PII live camera, anonymous Citizen #XXXX alias &amp; 1 km safety radar.
              </p>
            </button>

            <button
              type="button"
              onClick={() => setSelectedRole('AUTHORITY')}
              className={`text-left rounded-2xl p-4 border-2 transition-all ${
                selectedRole === 'AUTHORITY'
                  ? 'bg-slate-900 text-white border-amber-400 shadow-xl'
                  : 'bg-blue-950/50 text-white border-blue-800 hover:border-amber-400'
              }`}
            >
              <div className="flex items-center justify-between">
                <span className="text-2xl">🏛️</span>
                {selectedRole === 'AUTHORITY' && (
                  <span className="px-2 py-0.5 rounded-full bg-[#D97706] text-slate-950 text-[10px] font-extrabold">
                    SELECTED
                  </span>
                )}
              </div>
              <div className="text-base font-extrabold mt-2">I am a Department Authority</div>
              <p className={`text-xs mt-1 ${selectedRole === 'AUTHORITY' ? 'text-slate-300' : 'text-blue-200'}`}>
                Command-Center Navy &amp; Gold Console, clustered spot cards, PPE safety gate &amp; SLA enforcement.
              </p>
            </button>
          </div>

          {/* Discreet 1-Click Stage Demo Logins + 4-Tier RBAC Presets */}
          <div className="pt-2 space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs text-blue-200 font-semibold">Stage Quick-Access:</span>
              <button
                type="button"
                disabled={loading}
                onClick={() => handleDemoLogin('citizen@civicpulse.in', 'demo123', 'Citizen')}
                className="px-3.5 py-2 rounded-xl bg-[#059669] hover:bg-emerald-500 text-white text-xs font-extrabold shadow"
              >
                ⚡ Demo Citizen Login
              </button>
              <button
                type="button"
                disabled={loading}
                onClick={() => handleDemoLogin('officer@bescom.gov.in', 'demo123', 'Authority (Tier 4)')}
                className="px-3.5 py-2 rounded-xl bg-[#F59E0B] hover:bg-amber-400 text-slate-950 text-xs font-extrabold shadow"
              >
                ⚡ Demo Authority Login
              </button>
            </div>
            <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
              <span className="text-blue-200 font-semibold">GBA RBAC Tiers:</span>
              <button
                type="button"
                disabled={loading}
                onClick={() => handleDemoLogin('je.rrnagar@gba.gov.in', 'demo123', 'Tier 1 JE')}
                className="px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 border border-slate-600 text-slate-100 font-bold"
              >
                T1: JE RR Nagar
              </button>
              <button
                type="button"
                disabled={loading}
                onClick={() => handleDemoLogin('aee.west@gba.gov.in', 'demo123', 'Tier 2 AEE')}
                className="px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 border border-amber-500/60 text-amber-200 font-bold"
              >
                T2: Sub-Div AEE
              </button>
              <button
                type="button"
                disabled={loading}
                onClick={() => handleDemoLogin('jc.west@gba.gov.in', 'demo123', 'Tier 3 JC')}
                className="px-2.5 py-1 rounded-lg bg-slate-800 hover:bg-slate-700 border border-rose-500/60 text-rose-200 font-bold"
              >
                T3: Zonal JC
              </button>
              <button
                type="button"
                disabled={loading}
                onClick={() => handleDemoLogin('commissioner@gba.gov.in', 'demo123', 'Tier 4 Chief')}
                className="px-2.5 py-1 rounded-lg bg-amber-500/20 hover:bg-amber-500/30 border border-amber-400 text-amber-300 font-bold"
              >
                T4: Chief Commissioner
              </button>
            </div>
          </div>
        </div>

        {/* Right: Sign In / Two-Step OTP Create Account Card */}
        <div className="lg:col-span-6">
          <div className="bg-white rounded-3xl shadow-2xl border border-slate-200 overflow-hidden">
            <div className="px-6 py-4 bg-slate-50 border-b border-slate-200 flex items-center justify-between">
              <div>
                <div className="text-xs font-bold uppercase tracking-wider text-[#1E3A8A]">
                  {selectedRole === 'CITIZEN' ? 'Citizen Civic Action Portal' : 'Municipal Command Portal'}
                </div>
                <h3 className="text-lg font-extrabold text-slate-900">
                  {mode === 'login' ? 'Sign In to Continue' : 'Two-Step Verified Signup'}
                </h3>
              </div>
              <div className="inline-flex rounded-xl bg-slate-200 p-1 text-xs font-bold">
                <button
                  type="button"
                  onClick={() => handleModeSwitch('login')}
                  className={`px-3 py-1.5 rounded-lg ${
                    mode === 'login' ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600'
                  }`}
                >
                  Sign In
                </button>
                <button
                  type="button"
                  onClick={() => handleModeSwitch('register')}
                  className={`px-3 py-1.5 rounded-lg ${
                    mode === 'register' ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600'
                  }`}
                >
                  Create Account
                </button>
              </div>
            </div>

            {mode === 'login' ? (
              <form onSubmit={handleSubmit} className="p-6 space-y-4">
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

                <button
                  type="submit"
                  disabled={loading}
                  className={`w-full py-3 rounded-xl disabled:opacity-60 text-white font-extrabold text-sm shadow-md transition-all ${
                    selectedRole === 'CITIZEN'
                      ? 'bg-[#059669] hover:bg-emerald-700'
                      : 'bg-[#1E3A8A] hover:bg-blue-900'
                  }`}
                >
                  {loading ? 'Signing In...' : 'Sign In'}
                </button>
              </form>
            ) : (
              <form onSubmit={handleSubmit} className="p-6 space-y-4">
                {/* Step Indicator */}
                <div className="flex items-center gap-2 text-[11px] font-extrabold">
                  <span
                    className={`px-2.5 py-1 rounded-full ${
                      signupStep === 1
                        ? 'bg-[#1E3A8A] text-white'
                        : 'bg-emerald-100 text-emerald-800'
                    }`}
                  >
                    Step 1: Gmail &amp; Send OTP
                  </span>
                  <span className="text-slate-400">→</span>
                  <span
                    className={`px-2.5 py-1 rounded-full ${
                      signupStep === 2
                        ? otpVerified
                          ? 'bg-emerald-600 text-white'
                          : 'bg-[#1E3A8A] text-white'
                        : 'bg-slate-100 text-slate-500'
                    }`}
                  >
                    Step 2: Verify OTP &amp; Create Password
                  </span>
                </div>

                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    Full Name {selectedRole === 'CITIZEN' && <span className="text-emerald-700">(Kept strictly private)</span>}
                  </label>
                  <input
                    type="text"
                    required
                    disabled={signupStep === 2}
                    value={fullName}
                    onChange={(e) => setFullName(e.target.value)}
                    placeholder={selectedRole === 'CITIZEN' ? 'e.g., Priya Nair' : 'e.g., AE Suresh Babu'}
                    className="w-full rounded-xl border border-slate-300 disabled:bg-slate-100 px-3.5 py-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-[#1E3A8A]"
                  />
                </div>

                <div>
                  <div className="flex items-center justify-between mb-1">
                    <label className="text-xs font-bold text-slate-700">Gmail / Official Email</label>
                    {signupStep === 2 && (
                      <button
                        type="button"
                        onClick={resetSignupOtpState}
                        className="text-[11px] font-bold text-[#0284C7] hover:underline"
                      >
                        Change Email
                      </button>
                    )}
                  </div>
                  <input
                    type="email"
                    required
                    disabled={signupStep === 2}
                    value={email}
                    onChange={(e) => setEmail(e.target.value)}
                    placeholder={selectedRole === 'CITIZEN' ? 'yourname@gmail.com' : 'officer@gba.gov.in'}
                    className="w-full rounded-xl border border-slate-300 disabled:bg-slate-100 px-3.5 py-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-[#1E3A8A]"
                  />
                </div>

                {selectedRole === 'AUTHORITY' && (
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

                {signupStep === 1 ? (
                  <div className="space-y-3">
                    {selectedRole === 'CITIZEN' && (
                      <div className="rounded-xl bg-emerald-50 border border-emerald-200 p-3 text-xs text-emerald-900">
                        <strong>Privacy Guarantee:</strong> Your real name and Gmail stay private. After OTP
                        verification, you receive an anonymous <strong>Citizen #XXXX</strong> pseudonym.
                      </div>
                    )}
                    <button
                      type="button"
                      disabled={loading}
                      onClick={handleSendOtp}
                      className={`w-full py-3 rounded-xl disabled:opacity-60 text-white font-extrabold text-sm shadow-md transition-all ${
                        selectedRole === 'CITIZEN'
                          ? 'bg-[#0284C7] hover:bg-sky-700'
                          : 'bg-[#1E3A8A] hover:bg-blue-900'
                      }`}
                    >
                      {loading ? 'Sending Verification OTP...' : '📧 Send Verification OTP'}
                    </button>
                  </div>
                ) : (
                  <div className="space-y-3.5">
                    {otpBanner && (
                      <div className="rounded-xl bg-sky-50 border border-sky-200 p-3 text-xs text-sky-900 font-semibold">
                        <div>{otpBanner}</div>
                        {devOtpHint && (
                          <div className="mt-1 font-mono-timer text-amber-800 bg-amber-100 px-2 py-1 rounded inline-block">
                            Dev OTP Hint: <strong>{devOtpHint}</strong>
                          </div>
                        )}
                      </div>
                    )}

                    {!otpVerified ? (
                      <div className="space-y-2.5">
                        <label className="block text-xs font-bold text-slate-700">
                          Enter 6-Digit Email OTP (Valid 5 mins)
                        </label>
                        <div className="flex gap-2">
                          <input
                            type="text"
                            maxLength={6}
                            inputMode="numeric"
                            value={otpCode}
                            onChange={(e) => setOtpCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
                            placeholder="123456"
                            className="flex-1 rounded-xl border border-slate-300 px-3.5 py-2.5 text-center font-mono-timer tracking-[0.35em] text-base font-bold focus:outline-none focus:ring-2 focus:ring-[#0284C7]"
                          />
                          <button
                            type="button"
                            disabled={loading || otpCode.length !== 6}
                            onClick={handleVerifyOtp}
                            className="px-4 py-2.5 rounded-xl bg-[#059669] hover:bg-emerald-700 disabled:opacity-50 text-white text-xs font-extrabold"
                          >
                            {loading ? 'Checking...' : '✓ Verify OTP'}
                          </button>
                        </div>
                        <div className="flex items-center justify-between text-[11px] text-slate-500">
                          <span>🔒 Create Password unlocks after OTP confirmation</span>
                          <button
                            type="button"
                            disabled={loading}
                            onClick={handleSendOtp}
                            className="font-bold text-[#0284C7] hover:underline"
                          >
                            Resend OTP
                          </button>
                        </div>
                      </div>
                    ) : (
                      <div className="space-y-3">
                        <div className="px-3 py-2 rounded-xl bg-emerald-50 border border-emerald-300 text-emerald-800 text-xs font-extrabold">
                          🔓 Email Verified — Set Your Account Password
                        </div>
                        <div>
                          <label className="block text-xs font-bold text-slate-700 mb-1">
                            Create Password
                          </label>
                          <input
                            type="password"
                            required
                            minLength={4}
                            value={password}
                            onChange={(e) => setPassword(e.target.value)}
                            placeholder="Minimum 4 characters"
                            className="w-full rounded-xl border-2 border-emerald-400 px-3.5 py-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-emerald-600"
                          />
                        </div>
                        <button
                          type="submit"
                          disabled={loading || password.length < 4}
                          className={`w-full py-3 rounded-xl disabled:opacity-60 text-white font-extrabold text-sm shadow-md transition-all ${
                            selectedRole === 'CITIZEN'
                              ? 'bg-[#059669] hover:bg-emerald-700'
                              : 'bg-[#1E3A8A] hover:bg-blue-900'
                          }`}
                        >
                          {loading
                            ? 'Creating Account...'
                            : `✅ Complete ${selectedRole === 'CITIZEN' ? 'Citizen' : 'Authority'} Signup`}
                        </button>
                      </div>
                    )}
                  </div>
                )}
              </form>
            )}
          </div>
        </div>
      </main>

      <footer className="max-w-7xl w-full mx-auto px-4 sm:px-6 lg:px-8 py-4 text-center text-xs text-blue-200/80">
        Demo Credentials — Citizen: citizen@civicpulse.in / demo123 • Authority: officer@bescom.gov.in / demo123
      </footer>
    </div>
  );
}
