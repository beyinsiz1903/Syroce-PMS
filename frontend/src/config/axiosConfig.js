import { errorMessage } from '../utils/errorMessage';
/**
 * Axios Configuration — Centralized HTTP client setup.
 * Configures base URL, interceptors, and error handling.
 */
import axios from "axios";
import { installAxiosCache, clearAxiosCache } from "@/lib/axios-cache";
import { installAxiosResilience } from "@/lib/httpResilience";
import {
  ADMIN_TENANT_CONTEXT_KEY,
  isAdminTenantContextActive,
  restoreOriginTenantContext,
} from "@/lib/adminTenantContext";
import { clearAuthScopedSessionStorage } from "@/lib/authSessionScope";
import { navigateInternal } from "@/lib/appNavigation";
import { promptForCashShift } from "@/lib/cashShiftPrompt";
import { recordSessionEvent } from "@/lib/sessionTelemetry";
import { presentFrontdeskResponse, preserveFrontdeskSourceUpdate, storedPresentationTenant } from "@/lib/frontdeskPresentation";

const RAW_BACKEND_URL = import.meta.env.VITE_BACKEND_URL || "/api";
const BACKEND_URL = RAW_BACKEND_URL.endsWith("/api")
  ? RAW_BACKEND_URL
  : RAW_BACKEND_URL.replace(/\/+$/, "") + "/api";

axios.defaults.baseURL = BACKEND_URL;
axios.defaults.timeout = 30000;
axios.defaults.withCredentials = true;

// Global GET dedupe + 1.5sn micro-cache. Aynı endpoint'in art arda
// (sayfa geçişi, paralel bileşenler, KPI/Layout overlap) çağrılmasında
// tek backend hit'e indirir. Mutation sonrası otomatik invalidate.
installAxiosCache(axios);
// İdempotent okuma isteklerinde merkezi transient retry. 429 yanıtında
// Retry-After'a uyar; 408/425/502/503/504 ve ağ kesintilerinde jitter'lı
// exponential backoff uygular. GET dedupe adapter'ı retry dalgalarını da
// tek backend isteğinde birleştirir.
installAxiosResilience(axios);

// Request interceptor — token injection + cache headers
axios.interceptors.request.use(
  (config) => {
    config._frontdeskPresentationTenant = storedPresentationTenant();
    const url = config.url || "";
    if (url.startsWith("/public/room-qr/")) {
      config._noCache = true;
      config._skipAuthRetry = true;
      config.withCredentials = false;
      delete config.headers.Authorization;
      delete config.headers.authorization;
      return config;
    }
    const isPublicAuthEndpoint =
      url.includes("/auth/login") ||
      url.includes("/auth/register") ||
      url.includes("/auth/forgot-password") ||
      url.includes("/auth/reset-password");

    if (!config.headers) {
      config.headers = {};
    }

    if (config._cookieAuthOnly) {
      // Axios has already merged its per-tab defaults here. A stale bearer
      // must not mask the current HttpOnly cookie during identity recovery.
      delete config.headers.Authorization;
      delete config.headers.authorization;
    } else if (!isPublicAuthEndpoint) {
      // Legacy token fallback - in cookie-auth era this is mostly unused
      // but kept briefly for migration. We no longer write it on login.
      const token = localStorage.getItem("token");
      // A request retried after refresh already carries the freshly minted
      // access token.  Old deployments persisted the legacy token in local
      // storage; blindly assigning it here used to replace that fresh header
      // and made a successful refresh look like a second 401/logout.
      // Keep the legacy value strictly as a fallback while migration clients
      // still exist.
      if (token && !config.headers.Authorization && !config.headers.authorization) {
        config.headers.Authorization = `Bearer ${token}`;
      }
    } else {
      if (config.headers.Authorization) {
        delete config.headers.Authorization;
      }
    }

    if (config.method === "get") {
      config.headers["Cache-Control"] = config._noCache ? "no-cache, no-store" : "max-age=60";
      if (config._noCache) config.headers.Pragma = "no-cache";
    }

    // --- SIMULATION INTERCEPTOR ---
    // If we are in interactive training mode, intercept all POST/PUT/DELETE requests
    // to prevent mutating real hotel data. Return a fake 200 OK and broadcast the action.
    if (sessionStorage.getItem("simulation_active") && config.method !== "get") {
       config.adapter = function (config) {
         return new Promise((resolve) => {
            // Dispatch event for SimulationContext to track progress
            let parsedData = {};
            try { if (config.data) parsedData = JSON.parse(config.data); } catch(e) { parsedData = config.data; }
            window.dispatchEvent(new CustomEvent('simulation_action', { 
               detail: { method: config.method, url: config.url, data: parsedData } 
            }));
            
            // Resolve with fake success to keep the UI happy
            resolve({ 
              data: { message: "Simulated success", id: 9999, success: true }, 
              status: 200, 
              statusText: 'OK', 
              headers: {}, 
              config, 
              request: {} 
            });
         });
       };
    }
    // -------------------------------

    return preserveFrontdeskSourceUpdate(config);
  },
  (error) => Promise.reject(error)
);

// ─── Silent refresh state ─────────────────────────────────────────────
// Aynı anda gelen birden çok 401, tek bir refresh isteği bekler;
// başarılıysa hepsi yeni token ile retry edilir.
let _refreshInFlight = null;
const ACTIVE_SESSION_REFRESH_AFTER_MS = 90 * 60 * 1000;
const _isRefreshableUrl = (url = "") =>
  !url.includes("/auth/login") &&
  !url.includes("/auth/refresh-token") &&
  !url.includes("/auth/register") &&
  !url.includes("/auth/forgot-password") &&
  !url.includes("/auth/reset-password");
const _isIdentityRead = (config) =>
  (config.method || "get").toLowerCase() === "get" &&
  (config.url || "").split("?")[0] === "/auth/me";

function _hardLogout() {
  recordSessionEvent("expired");
  localStorage.removeItem("token");
  localStorage.removeItem("token_ts");
  localStorage.removeItem("refresh_token");
  localStorage.removeItem("user");
  localStorage.removeItem("tenant");
  localStorage.removeItem("modules");
  localStorage.removeItem("entitlements");
  localStorage.removeItem(ADMIN_TENANT_CONTEXT_KEY);
  // Eski oturum cache'i yeni kullanıcıya sızmasın.
  clearAxiosCache();
  clearAuthScopedSessionStorage();
  delete axios.defaults.headers.common["Authorization"];
  if (window.location.pathname !== "/auth" && window.location.pathname !== "/") {
    navigateInternal("/auth", { replace: true });
  }
}

/**
 * A 401 from a business endpoint does not necessarily mean the login session
 * is invalid (for example an operation PIN may be rejected with 401).  Token
 * rotation can also race across browser tabs.  Before deleting a session,
 * confirm it against the canonical identity endpoint with cache/retry/auth
 * interception disabled so only a fresh server response is trusted.
 */
export async function verifyActiveSession() {
  const verification = await _verifyActiveSessionState();
  return verification.active;
}

// A failed identity request is not automatically proof that the session has
// ended.  During a deploy, a brief network interruption, or a proxy timeout,
// `/auth/me` can be unreachable while the browser still has a valid signed-in
// session.  Only the identity endpoint's own 401 is definitive; every other
// failure must preserve local state and let the next retry decide.
async function _verifyActiveSessionState(cookieOnly = false) {
  const staleBearer = axios.defaults.headers.common.Authorization;
  const staleRefresh = localStorage.getItem("refresh_token");
  const staleLegacy = localStorage.getItem("token");
  try {
    const response = await axios.get("/auth/me", {
      _skipAuthRetry: true,
      _skipRetry: true,
      _noCache: true,
      ...(cookieOnly ? { _cookieAuthOnly: true } : {}),
    });
    if (cookieOnly) {
      // Keep subsequent requests on the recovered cookie session. Do not
      // overwrite credentials another refresh completed during this read.
      if (axios.defaults.headers.common.Authorization === staleBearer) {
        delete axios.defaults.headers.common.Authorization;
      }
      if (localStorage.getItem("refresh_token") === staleRefresh) localStorage.removeItem("refresh_token");
      if (localStorage.getItem("token") === staleLegacy) localStorage.removeItem("token");
    }
    return { active: true, definitive: false, response };
  } catch (error) {
    // Another tab may already have rotated the shared cookies while this
    // tab still has an expired access token in axios.defaults. Only retry
    // authentication, never the rejected business operation, with cookies.
    if (!cookieOnly && error?.response?.status === 401) {
      return _verifyActiveSessionState(true);
    }
    return {
      active: false,
      definitive: error?.response?.status === 401,
    };
  }
}

// Refresh sonucu üç durumdan biri:
//   { token: string }  — başarılı, retry yapılır
//   { transient: true } — geçici servis/ağ hatası; oturum SİLİNMEZ, istek reddedilir
//   { invalid: true }  — 401/400; refresh token gerçekten ölmüş, hard logout
async function _rotateRefreshToken(retryCount = 0) {
  const refreshToken = localStorage.getItem("refresh_token");
  const userAtStart = localStorage.getItem("user");
  const wasAdminTenantContext = isAdminTenantContextActive();
  
  try {
    const r = await axios.post(
      "/auth/refresh-token",
      refreshToken ? { refresh_token: refreshToken } : {},
      { _skipAuthRetry: true },
    );
    // A sign-in/out elsewhere can complete while the network request runs.
    // Its identity and credentials belong to that newer session.
    if (localStorage.getItem("user") !== userAtStart) return { transient: true };
    const newAccess = r?.data?.access_token;
    const newRefresh = r?.data?.refresh_token;
    if (!newAccess) return { invalid: true };

    axios.defaults.headers.common["Authorization"] = `Bearer ${newAccess}`;
    localStorage.setItem("token_ts", String(Date.now()));

    if (newRefresh) localStorage.setItem("refresh_token", newRefresh);

    if (window.navigator.webdriver || import.meta.env.DEV) {
      localStorage.setItem("token", newAccess);
    }

    // The long-lived refresh token belongs to the real superadmin tenant,
    // never to the short-lived hotel workspace. If that workspace expires,
    // restore the matching origin UI snapshot before navigating back; this
    // prevents an origin API session from being displayed under a stale
    // target-hotel header.
    if (wasAdminTenantContext && restoreOriginTenantContext()) {
      navigateInternal("/admin/tenants", { replace: true });
      return { contextRestored: true };
    }

    recordSessionEvent("refresh");
    return { token: newAccess };
  } catch (err) {
    if (localStorage.getItem("user") !== userAtStart) return { transient: true };
    const status = err?.response?.status;
    // FIX: Cross-tab race condition.
    // If Tab 1 refreshes the token, it updates localStorage.
    // If Tab 2 sends a concurrent refresh with the old token, backend returns 401 (Replay rejected).
    // Tab 2 should check if the refresh token in localStorage has changed, and if so, retry with the new one.
    if (status === 401) {
      const currentRefresh = localStorage.getItem("refresh_token");
      if (currentRefresh && currentRefresh !== refreshToken && retryCount < 2) {
        console.warn("Refresh token was rotated by another tab. Retrying refresh...");
        // Stay inside the origin lock when retrying a token rotated by an
        // older tab that does not participate in the lock protocol yet.
        return _rotateRefreshToken(retryCount + 1);
      }
    }
    if (status === 400 || status === 401) return { invalid: true };
    return { transient: true };
  }
}

async function _attemptRefresh() {
  if (_refreshInFlight) return _refreshInFlight;

  const userAtStart = localStorage.getItem("user");
  const rotate = () => {
    // A queued old tab must not rotate credentials belonging to an account
    // that was explicitly logged in elsewhere while it waited for the lock.
    if (localStorage.getItem("user") !== userAtStart) return { transient: true };
    return _rotateRefreshToken();
  };
  // Module-local single-flight is insufficient: every browser tab has its
  // own module instance but shares the single-use refresh token. Re-read the
  // token inside this browser-origin lock, after the previous tab persisted
  // its replacement. No tokens or identity data are placed in the lock name.
  const locks = typeof navigator !== "undefined" ? navigator.locks : null;
  const pending = locks?.request
    ? locks.request("syroce:session-refresh", rotate)
    : Promise.resolve().then(rotate);
  _refreshInFlight = pending;

  try {
    return await pending;
  } finally {
    if (_refreshInFlight === pending) _refreshInFlight = null;
  }
}

export function shouldRefreshActiveSession(now = Date.now()) {
  const sessionStartedAt = Number(localStorage.getItem("token_ts"));
  return Boolean(
    localStorage.getItem("user") &&
    Number.isFinite(sessionStartedAt) &&
    sessionStartedAt > 0 &&
    now - sessionStartedAt >= ACTIVE_SESSION_REFRESH_AFTER_MS
  );
}

export async function keepActiveSessionAlive() {
  if (!shouldRefreshActiveSession()) return { skipped: true };

  const result = await _attemptRefresh();
  if (result?.token) return { refreshed: true };
  if (result?.contextRestored) return { contextRestored: true };
  if (result?.transient) return { transient: true };

  const verification = await _verifyActiveSessionState();
  if (verification.active) return { sessionRecovered: true };
  if (!verification.definitive) return { transient: true };

  _hardLogout();
  return { invalid: true };
}

// Response interceptor — 401 handling + Pydantic error normalization
axios.interceptors.response.use(
  (response) => presentFrontdeskResponse(response),
  async (error) => {
    const original = error.config || {};
    if (
      error.response?.status === 401 &&
      !original._skipAuthRetry &&
      !original._retried &&
      _isRefreshableUrl(original.url || "")
    ) {
      original._retried = true;
      const result = await _attemptRefresh();
      if (result?.token) {
        original.headers = original.headers || {};
        // Always set the new token on the retried request.
        // axios.defaults.headers.common["Authorization"] was already updated
        // by _attemptRefresh, so subsequent calls are also covered.
        original.headers.Authorization = `Bearer ${result.token}`;
        return axios(original);
      }
      if (result?.contextRestored) {
        // A super-admin's short-lived tenant workspace has expired, but the
        // long-lived origin session was successfully refreshed and restored.
        // Preserve that distinction for App's bootstrapping catch block: the
        // triggering 401 must not be interpreted as a full account logout.
        error._sessionContextRestored = true;
        return Promise.reject(error);
      }
      if (result?.transient) {
        // The original response is still 401. App bootstrap must not mistake
        // this inconclusive refresh/network failure for a definitive logout.
        error._sessionVerificationTransient = true;
        console.warn("Refresh transient failure (5xx/network); session preserved");
        return Promise.reject(error);
      }
      const verification = await _verifyActiveSessionState();
      if (verification.active) {
        // Complete only a stale identity read with the actual fresh /auth/me
        // response. App's normal identity/tenant guards still run; never turn
        // a rejected business operation (PIN/payment/etc.) into a success.
        if (_isIdentityRead(original)) return verification.response;
        console.warn("401 response was operation-specific; active session preserved. URL:", original.url);
        return Promise.reject(error);
      }
      if (!verification.definitive) {
        // App's startup request is itself a 401.  Mark it explicitly so its
        // catch block keeps the last verified identity instead of treating an
        // inconclusive retry as a real logout.
        error._sessionVerificationTransient = true;
        console.warn("401 response could not be verified due to a transient identity check; session preserved. URL:", original.url);
        return Promise.reject(error);
      }
      console.warn("401 Unauthorized - refresh failed, clearing session. URL:", original.url);
      _hardLogout();
    } else if (error.response?.status === 401 && !original._skipAuthRetry) {
      // A retried business request may still reject an operation-level
      // credential (PIN, one-time action token, provider auth, etc.). Only the
      // canonical identity endpoint is allowed to decide that the user session
      // itself is invalid.
      const verification = await _verifyActiveSessionState();
      if (verification.active && _isIdentityRead(original)) return verification.response;
      if (verification.definitive) {
        console.warn("401 Unauthorized after retry and session verification - clearing session. URL:", original.url);
        _hardLogout();
      } else if (!verification.active) {
        error._sessionVerificationTransient = true;
        console.warn("401 Unauthorized after retry could not be verified; session preserved. URL:", original.url);
      } else {
        console.warn("401 Unauthorized after retry; active session preserved. URL:", original.url);
      }
    }
    promptForCashShift(error);
    if (error.response?.data?.detail) {
      const detail = error.response.data.detail;
      // Yapılandırılmış iş hatası nesnesinden insan-okunur metin türet.
      // Legacy çağrılar `e.response?.data?.detail || e.message` veya
      // `'İşlem Hatası: ' + detail` paterniyle tüketiyor; toString override sayesinde
      // hem nesne korunur hem string concat'te '[object Object]' çıkmaz.
      const humanize = (d) =>
        d?.error || d?.message || d?.msg || (d?.code ? `İşlem engellendi (${d.code})` : "İşlem başarısız");
      const wrapStructured = (d) => {
        Object.defineProperty(d, "toString", {
          value: () => humanize(d),
          enumerable: false,
          configurable: true,
        });
        return d;
      };
      if (Array.isArray(detail)) {
        const hasStructured = detail.some(
          (d) => typeof d === "object" && d !== null && d.code,
        );
        if (hasStructured) {
          // Code'lu yapılandırılmış nesneleri içeren array'i koru, çağıran
          // handler ilk elemanı kendi mantığıyla işlesin.
          detail.forEach((d) => {
            if (typeof d === "object" && d !== null) wrapStructured(d);
          });
        } else {
          error.response.data.detail = detail
            .map((d) => (typeof d === "object" && d !== null ? (typeof d.msg === "string" ? errorMessage(d) : JSON.stringify(d)) : d))
            .join("; ");
        }
      } else if (typeof detail === "object" && detail !== null) {
        // Pydantic tek-hata nesnesi ({msg, type, loc}) ve `code` yoksa string'e çevir.
        // Yapılandırılmış iş hatası nesneleri ({code, run, ...}) dokunulmadan
        // bırakılır; toString override ile legacy concat çağrıları korunur.
        if (typeof detail.msg === "string" && !detail.code) {
          error.response.data.detail = errorMessage(detail);
        } else {
          wrapStructured(detail);
        }
      }
    }
    return Promise.reject(error);
  }
);

export { BACKEND_URL };
export default axios;
