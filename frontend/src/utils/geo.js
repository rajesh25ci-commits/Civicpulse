export const RR_NAGAR_LAT = 12.9255;
export const RR_NAGAR_LNG = 77.5186;

const TOKEN_KEY = 'civicpulse_access_token';
const USER_KEY = 'civicpulse_auth_user';

export function getAuthToken() {
  return localStorage.getItem(TOKEN_KEY) || '';
}

export function getStoredUser() {
  try {
    const raw = localStorage.getItem(USER_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

export function setAuthSession(authResponse) {
  localStorage.setItem(TOKEN_KEY, authResponse.access_token);
  const userObj = {
    user_id: authResponse.user_id,
    role: authResponse.role,
    anonymous_alias: authResponse.anonymous_alias,
    department: authResponse.department,
    gba_corporation: authResponse.gba_corporation,
  };
  localStorage.setItem(USER_KEY, JSON.stringify(userObj));
  return userObj;
}

export function clearAuthSession() {
  localStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(USER_KEY);
}

export function haversineMeters(lat1, lng1, lat2, lng2) {
  const R = 6371000;
  const toRad = (deg) => (deg * Math.PI) / 180;
  const dLat = toRad(lat2 - lat1);
  const dLng = toRad(lng2 - lng1);
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLng / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(a));
}

export function formatIstParts(date = new Date()) {
  const fmt = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Kolkata',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  });
  const parts = Object.fromEntries(fmt.formatToParts(date).map((p) => [p.type, p.value]));
  return {
    display: `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}:${parts.second} IST`,
    exifDate: `${parts.year}:${parts.month}:${parts.day}`,
    exifDateTime: `${parts.year}:${parts.month}:${parts.day} ${parts.hour}:${parts.minute}:${parts.second}`,
  };
}

export function formatSlaCountdown(isoDeadline) {
  const target = Date.parse(isoDeadline);
  if (Number.isNaN(target)) return { text: '--:--:--', breached: false, urgent: false };
  const diff = Math.floor((target - Date.now()) / 1000);
  if (diff <= 0) {
    const abs = Math.abs(diff);
    const h = Math.floor(abs / 3600);
    const m = Math.floor((abs % 3600) / 60);
    return {
      text: `BREACHED +${String(h).padStart(2, '0')}h ${String(m).padStart(2, '0')}m`,
      breached: true,
      urgent: true,
    };
  }
  const h = Math.floor(diff / 3600);
  const m = Math.floor((diff % 3600) / 60);
  const s = diff % 60;
  return {
    text: `${String(h).padStart(2, '0')}h ${String(m).padStart(2, '0')}m ${String(s).padStart(2, '0')}s`,
    breached: false,
    urgent: diff < 7200,
  };
}

export function formatShortDate(isoStr) {
  if (!isoStr) return '';
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return isoStr;
  return d.toLocaleString('en-IN', {
    day: '2-digit',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
  });
}

export async function apiRequest(path, options = {}) {
  const isFormData = options.body instanceof FormData;
  const token = getAuthToken();
  const headers = {
    ...(isFormData ? {} : { 'Content-Type': 'application/json' }),
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...(options.headers || {}),
  };

  const resp = await fetch(path, { ...options, headers });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    if (resp.status === 401 && !path.startsWith('/api/auth/')) {
      clearAuthSession();
    }
    throw new Error(data.detail || `Request failed (${resp.status})`);
  }
  return data;
}
