"use strict";

importScripts("pms-origin.js", "jandarma-soap.js", "egm-kbs.js", "police-agent.js");

// Syroce KBS Gonderici - arka plan servis worker'i (Manifest V3).
//
// Gorev: PMS sayfasindan gelen KBS payload'ini secili makama (Polis/Emniyet
// veya Jandarma) ait uca, resepsiyon bilgisayarinin tarayicisi/IP'si uzerinden
// POST eder. KBS yonlendirmesi otelin kayitli adresine gore Polis ya da
// Jandarma sistemine gider; her iki makam icin ayri profil tanimlanabilir.
//
// Guvenlik ilkeleri:
// - Sayfadan ASLA bir URL kabul edilmez. Uc, yalnizca eklenti ayarlarindan
//   (chrome.storage) okunur ve host'unun secili makamin izinli alan adi
//   (Polis -> *.egm.gov.tr, Jandarma -> *.jandarma.gov.tr) oldugu zorunlu
//   kilinir.
// - Yalnizca kendi content script'lerimizden gelen mesajlar islenir.
// - Payload sahte basari URETMEZ: test modu acik degilse ve uc
//   yapilandirilmamissa fail-closed (gonderim yok, hata doner).
// - Misafir PII kalici saklanmaz / console'a yazilmaz.

const AUTHORITIES = ["polis", "jandarma"];
const DEFAULT_AUTHORITY = "polis";
const AUTHORITY_HOSTS = {
  polis: { exact: "egm.gov.tr", suffix: ".egm.gov.tr" },
  jandarma: { exact: "jandarma.gov.tr", suffix: ".jandarma.gov.tr" },
};
const DEFAULT_REFERENCE_KEYS = [
  "kbs_reference", "reference", "reference_no", "referans", "ref", "id"
];
const SEND_TIMEOUT_MS = 30000;
const JANDARMA_SOAP_ENDPOINT = "https://vatandas.jandarma.gov.tr/KBS_Tesis_Servis/SrvShsYtkTml.svc";
const JANDARMA_SESSION_PASSWORD_KEY = "jandarmaWebServicePassword";
const JANDARMA_PERSISTENT_PASSWORD_KEY = "jandarmaPersistentWebServicePassword";

function randHex(n) {
  const a = new Uint8Array(n);
  crypto.getRandomValues(a);
  return Array.from(a, (b) => b.toString(16).padStart(2, "0"))
    .join("")
    .slice(0, n)
    .toUpperCase();
}

function normalizeAuthority(a) {
  return AUTHORITIES.includes(a) ? a : DEFAULT_AUTHORITY;
}

function normalizeProfile(cfg) {
  const c = cfg && typeof cfg === "object" ? cfg : {};
  return {
    mode: c.mode || "test", // test | egm-session | jandarma-soap | cookie | token
    endpoint: (c.endpoint || "").trim(),
    token: (c.token || "").trim(),
    requestFormat: c.requestFormat || "json", // json | form
    fieldMap: c.fieldMap && typeof c.fieldMap === "object" ? c.fieldMap : null,
    referenceKeys:
      Array.isArray(c.referenceKeys) && c.referenceKeys.length
        ? c.referenceKeys
        : DEFAULT_REFERENCE_KEYS,
    referenceRegex: (c.referenceRegex || "").trim(),
    userTc: (c.userTc || "").trim(),
    facilityCode: (c.facilityCode || "").trim(),
    liveConfirmed: c.liveConfirmed === true,
    countryMap: c.countryMap && typeof c.countryMap === "object" ? c.countryMap : null,
  };
}

async function getAllConfig() {
  const { kbsConfig } = await chrome.storage.local.get("kbsConfig");
  const raw = kbsConfig || {};
  // Yeni bicim: { polis: {...}, jandarma: {...} }.
  // Eski (tek profil) bicim duz alanlar tasir (mode/endpoint...) -> Polis
  // profiline tasinir (geriye uyumluluk).
  const isLegacyFlat =
    !raw.polis && !raw.jandarma && ("mode" in raw || "endpoint" in raw);
  const out = {};
  for (const a of AUTHORITIES) {
    if (isLegacyFlat && a === DEFAULT_AUTHORITY) out[a] = normalizeProfile(raw);
    else out[a] = normalizeProfile(raw[a]);
  }
  return out;
}

async function getProfile(authority) {
  const all = await getAllConfig();
  return all[normalizeAuthority(authority)];
}

async function getJandarmaWebServicePassword() {
  const session = await chrome.storage.session.get(JANDARMA_SESSION_PASSWORD_KEY);
  if (session[JANDARMA_SESSION_PASSWORD_KEY]) return session[JANDARMA_SESSION_PASSWORD_KEY];
  // Persistent storage is opt-in from the extension's options page.  It is
  // intentionally device-local and never sent to Syroce; it is only placed in
  // the official Jandarma SOAP request when a notification is dispatched.
  const local = await chrome.storage.local.get(JANDARMA_PERSISTENT_PASSWORD_KEY);
  return local[JANDARMA_PERSISTENT_PASSWORD_KEY] || "";
}

async function getInstallId() {
  let { kbsInstallId } = await chrome.storage.local.get("kbsInstallId");
  if (!kbsInstallId) {
    kbsInstallId = randHex(16);
    await chrome.storage.local.set({ kbsInstallId });
  }
  return kbsInstallId;
}

function isAllowedHost(hostname, authority) {
  const rule = AUTHORITY_HOSTS[normalizeAuthority(authority)];
  return hostname === rule.exact || hostname.endsWith(rule.suffix);
}

function configState(profile, hasSessionPassword = false) {
  if (profile.mode === "test") return "test";
  if (profile.mode === "egm-session") return "configured";
  if (profile.mode === "jandarma-soap") {
    if (!profile.liveConfirmed) return "confirmation_required";
    if (!/^\d{11}$/.test(profile.userTc) || !/^\d{1,19}$/.test(profile.facilityCode)) return "unconfigured";
    if (profile.endpoint !== JANDARMA_SOAP_ENDPOINT) return "endpoint_invalid";
    return hasSessionPassword ? "configured" : "password_required";
  }
  if (!profile.endpoint) return "unconfigured";
  if (profile.mode === "token" && !profile.token) return "unconfigured";
  return "configured";
}

async function allStates() {
  const all = await getAllConfig();
  const jandarmaWebServicePassword = await getJandarmaWebServicePassword();
  const states = {};
  for (const a of AUTHORITIES) states[a] = configState(all[a], a === "jandarma" && Boolean(jandarmaWebServicePassword));
  return states;
}

function applyFieldMap(body, fieldMap) {
  if (!fieldMap) return body;
  const out = {};
  for (const [canonical, egmKey] of Object.entries(fieldMap)) {
    if (egmKey) out[egmKey] = body[canonical] != null ? body[canonical] : "";
  }
  if (!("action" in out) && body.action) out.action = body.action;
  return out;
}

function extractReference(text, cfg) {
  if (cfg.referenceRegex) {
    try {
      const m = new RegExp(cfg.referenceRegex).exec(text);
      if (m && (m[1] || m[0])) return String(m[1] || m[0]).trim();
    } catch (_e) {
      // gecersiz regex -> JSON yoluna dus
    }
  }
  let data = null;
  try {
    data = JSON.parse(text);
  } catch (_e) {
    data = null;
  }
  if (data && typeof data === "object") {
    for (const k of cfg.referenceKeys) {
      if (data[k]) return String(data[k]).trim();
    }
  }
  return "";
}

function payloadMissingFields(body) {
  if (!body || typeof body !== "object") return ["body"];
  const missing = [];
  const action = body.action;
  if (!['checkin', 'checkout'].includes(action)) return ["action"];
  const nationality = String(body.nationality || "").trim().toLocaleUpperCase("tr-TR");
  const turkish = ["", "TC", "TR", "TUR", "TURKIYE", "TÜRKİYE", "TURKEY"].includes(nationality);
  const foreignIdentityCard = ["foreign_identity_card", "foreign_id", "yabanci_kimlik", "yabanci_kimlik_karti", "ykn"]
    .includes(String(body.id_type || "").trim().toLowerCase());
  if (foreignIdentityCard && !nationality) missing.push("nationality");
  if (turkish || foreignIdentityCard) {
    if (!/^\d{11}$/.test(String(body.id_number || ""))) missing.push("id_number");
  } else if (!String(body.passport_number || "").trim()) {
    missing.push("passport_number");
  }
  if (action === "checkin") {
    if (!body.room_number) missing.push("room_number");
    if (!body.check_in) missing.push("check_in");
    if (!turkish && !foreignIdentityCard) {
      if (!body.guest_name) missing.push("guest_name");
      if (!body.birth_date) missing.push("birth_date");
      if (!body.gender) missing.push("gender");
    }
  } else if (!body.check_out) {
    missing.push("check_out");
  }
  return missing;
}

async function sendToKbs(body, authority) {
  const auth = normalizeAuthority(authority);
  const cfg = await getProfile(auth);
  const jandarmaWebServicePassword = await getJandarmaWebServicePassword();
  const state = configState(cfg, Boolean(jandarmaWebServicePassword));

  // Test modu dahil, eksik operasyon verisini "basarili prova" gibi gosterme.
  // Backend ayni kontrolu yapsa da eski kuyruk kayitlari veya farkli istemciler
  // eklentiye ulasabilir; kurum cagrisi oncesi son savunma burada.
  const missing = payloadMissingFields(body);
  if (missing.length) {
    return { ok: false, error: `payload_incomplete: ${missing.join(", ")}` };
  }

  if (state === "test") {
    return { ok: true, reference: "TEST-" + randHex(16), test: true };
  }
  if (state === "unconfigured") {
    return { ok: false, error: "unconfigured" };
  }
  if (state !== "configured") return { ok: false, error: state };

  if (auth === "jandarma" && cfg.mode === "jandarma-soap") {
    let request;
    try {
      request = SyroceJandarmaSoap.buildRequest(body, body.action, {
        userTc: cfg.userTc,
        facilityCode: cfg.facilityCode,
        password: jandarmaWebServicePassword,
        countryMap: cfg.countryMap,
      });
    } catch (e) {
      return { ok: false, error: e && e.message ? e.message : String(e) };
    }
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), SEND_TIMEOUT_MS);
    try {
      const resp = await fetch(cfg.endpoint, {
        method: "POST",
        headers: { "Content-Type": "text/xml; charset=utf-8", SOAPAction: `"${request.soapAction}"` },
        body: request.envelope,
        signal: ctrl.signal,
      });
      const text = await resp.text();
      if (!resp.ok) return { ok: false, error: `HTTP ${resp.status}: ${text.slice(0, 300)}` };
      const parsed = SyroceJandarmaSoap.parseResponse(text, request.method);
      if (!parsed.ok) return parsed;
      // The official response has no transaction id. Record a local receipt only
      // after Basarili=true/code=100; never present it as an official reference.
      return {
        ok: true,
        reference: `JANDARMA-${request.method}-${Date.now()}`,
        officialReference: false,
        responseCode: parsed.code,
        responseMessage: parsed.message,
      };
    } catch (e) {
      return { ok: false, error: "network: " + (e && e.message ? e.message : String(e)) };
    } finally {
      clearTimeout(timer);
    }
  }

  if (auth === "polis" && cfg.mode === "egm-session") {
    return sendToEgmSession(body);
  }

  let url;
  try {
    url = new URL(cfg.endpoint);
  } catch (_e) {
    return { ok: false, error: "endpoint_invalid" };
  }
  if (url.protocol !== "https:" || !isAllowedHost(url.hostname, auth)) {
    return { ok: false, error: "endpoint_not_allowed" };
  }
  const mapped = applyFieldMap(body, cfg.fieldMap);
  const init = { method: "POST", headers: {} };
  if (cfg.mode === "cookie") init.credentials = "include";
  if (cfg.mode === "token" && cfg.token) {
    init.headers["Authorization"] = "Bearer " + cfg.token;
  }
  if (cfg.requestFormat === "form") {
    init.headers["Content-Type"] = "application/x-www-form-urlencoded";
    init.body = new URLSearchParams(mapped).toString();
  } else {
    init.headers["Content-Type"] = "application/json";
    init.headers["Accept"] = "application/json";
    init.body = JSON.stringify(mapped);
  }

  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), SEND_TIMEOUT_MS);
  init.signal = ctrl.signal;

  let resp;
  try {
    resp = await fetch(url.toString(), init);
  } catch (e) {
    clearTimeout(timer);
    return { ok: false, error: "network: " + (e && e.message ? e.message : String(e)) };
  }
  clearTimeout(timer);

  let text = "";
  try {
    text = await resp.text();
  } catch (_e) {
    text = "";
  }
  if (!resp.ok) {
    return { ok: false, error: "HTTP " + resp.status + ": " + text.slice(0, 300) };
  }
  const reference = extractReference(text, cfg);
  if (!reference) {
    return { ok: false, error: "no_reference_in_response" };
  }
  return { ok: true, reference };
}

async function testJandarmaConnection() {
  const cfg = await getProfile("jandarma");
  const jandarmaWebServicePassword = await getJandarmaWebServicePassword();
  const state = configState(cfg, Boolean(jandarmaWebServicePassword));
  if (state !== "configured") return { ok: false, error: state };
  let request;
  try {
    request = SyroceJandarmaSoap.buildConnectionTest({
      userTc: cfg.userTc,
      facilityCode: cfg.facilityCode,
      password: jandarmaWebServicePassword,
    });
  } catch (e) {
    return { ok: false, error: e && e.message ? e.message : String(e) };
  }
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), SEND_TIMEOUT_MS);
  try {
    const resp = await fetch(JANDARMA_SOAP_ENDPOINT, {
      method: "POST",
      headers: { "Content-Type": "text/xml; charset=utf-8", SOAPAction: `"${request.soapAction}"` },
      body: request.envelope,
      signal: ctrl.signal,
    });
    const responseText = await resp.text();
    if (!resp.ok) return { ok: false, error: `HTTP ${resp.status}: ${responseText.slice(0, 300)}` };
    return SyroceJandarmaSoap.parseResponse(responseText, request.method);
  } catch (e) {
    return { ok: false, error: "network: " + (e && e.message ? e.message : String(e)) };
  } finally {
    clearTimeout(timer);
  }
}

function egmError(error) {
  const message = typeof error === "string"
    ? error
    : (error && (error.message || error.title || error.detail)) || "egm_request_failed";
  return String(message).slice(0, 500);
}

async function egmRequest(path, payload, method = "POST") {
  const mutation = /(?:Ekle|PasifYap)$/.test(path);
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), SEND_TIMEOUT_MS);
  try {
    const init = {
      method, credentials: "include", signal: ctrl.signal,
      headers: { Accept: "application/json, text/plain, */*" },
    };
    if (method !== "GET") {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(payload || {});
    }
    let resp;
    try { resp = await fetch(`${SyroceEgmKbs.API_BASE}/${path}`, init); }
    catch (error) { error.deliveryUncertain = mutation; throw error; }
    const contentType = resp.headers.get("content-type") || "";
    const raw = await resp.text();
    if (resp.status === 401 || resp.status === 403 || /text\/html/i.test(contentType)) {
      const error = new Error("egm_login_required");
      // A redirect/HTML page instead of a mutation response is not proof of
      // rejection. Explicit 401/403 is; never blindly replay the other case.
      error.deliveryUncertain = mutation && resp.status !== 401 && resp.status !== 403;
      throw error;
    }
    let data;
    try { data = raw ? JSON.parse(raw) : {}; } catch (_e) {
      const error = new Error("egm_invalid_response"); error.deliveryUncertain = mutation; throw error;
    }
    if (!resp.ok) {
      const error = new Error(`egm_http_${resp.status}: ${egmError(data)}`);
      error.deliveryUncertain = mutation && resp.status >= 500;
      throw error;
    }
    if (data && data.isSuccess === false) throw new Error(egmError(data));
    if (mutation && data?.isSuccess !== true) {
      const error = new Error("egm_acceptance_not_confirmed"); error.deliveryUncertain = true; throw error;
    }
    return data;
  } catch (error) {
    // No response to an authority write is NOT a definitive rejection.
    if (mutation && error.deliveryUncertain === undefined &&
        (error.name === "AbortError" || error instanceof TypeError)) error.deliveryUncertain = true;
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

async function sendToEgmSession(body) {
  try {
    if (body.action === "checkout") {
      const filters = {};
      if (body.room_number) filters.verilenOda = String(body.room_number).trim();
      const active = await egmRequest("Konaklayan/AktifKonaklayanGetir", {
        filters, pageNumber: 0, pageSize: 200,
        sortField: "gelisTarihi", sortOrder: "desc",
      });
      const guest = SyroceEgmKbs.selectActiveGuest(active, body);
      const guestId = guest && (guest.konaklayanId || guest.id);
      if (!guestId) return { ok: false, error: "egm_active_guest_not_found" };
      await egmRequest("Konaklayan/KonaklayanPasifYap", { konaklayanId: guestId });
      return {
        ok: true, reference: SyroceEgmKbs.localReceipt("CHECKOUT"),
        officialReference: false,
      };
    }

    let countries = [];
    if (!SyroceEgmKbs.isTurkish(body.nationality) || !body.id_number) {
      const countryResponse = await egmRequest("Ortak/UlkeGetir", null, "GET");
      countries = Array.isArray(countryResponse?.data) ? countryResponse.data : [];
    }
    const request = SyroceEgmKbs.buildCheckin(body, countries);
    await egmRequest(`Konaklayan/${request.operation}`, request.payload);
    return {
      ok: true, reference: SyroceEgmKbs.localReceipt("CHECKIN"),
      officialReference: false,
    };
  } catch (e) {
    return { ok: false, error: egmError(e), ...(e?.deliveryUncertain ? { deliveryUncertain: true } : {}) };
  }
}

// PMS adresi: varsayilan merkez, otel ici kurulumda eklenti ayarlarindaki
// otel adresi. Sayfadan gelen hicbir adres kabul edilmez.
function getPmsOrigin() {
  return SyrocePmsOrigin.get(chrome.storage.local);
}

// Sabit content_scripts listesi yalniz *.syroce.com ve *.syroce.local'i
// kapsar. Otelin baska bir adresi (ör. https://pms.otel.local) secildiyse ve
// resepsiyon o adrese izin verdiyse, kopru betigi o adrese de eklenir.
const PMS_SCRIPT_ID = "syroce-pms-custom-origin";
const STATIC_PMS_HOSTS = [/(^|\.)syroce\.com$/, /(^|\.)syroce\.local$/];
async function syncPmsContentScript() {
  const scripting = chrome.scripting;
  if (!scripting?.registerContentScripts || !scripting.unregisterContentScripts) return;
  try { await scripting.unregisterContentScripts({ ids: [PMS_SCRIPT_ID] }); } catch (_) { /* not registered */ }
  const origin = await getPmsOrigin();
  const host = new URL(origin).hostname;
  if (STATIC_PMS_HOSTS.some((re) => re.test(host))) return;
  const pattern = `${origin}/*`;
  try {
    if (!chrome.permissions?.contains || !(await chrome.permissions.contains({ origins: [pattern] }))) return;
    await scripting.registerContentScripts([{
      id: PMS_SCRIPT_ID, matches: [pattern], js: ["pms-origin.js", "content.js"],
      runAt: "document_idle", allFrames: false,
    }]);
  } catch (_) { /* fail closed: no bridge on that address */ }
}
chrome.runtime.onInstalled?.addListener(() => { syncPmsContentScript(); });
chrome.runtime.onStartup?.addListener(() => { syncPmsContentScript(); });
chrome.storage.onChanged?.addListener((changes, area) => {
  if (area === "local" && SyrocePmsOrigin.STORAGE_KEY in changes) syncPmsContentScript();
});
chrome.permissions?.onAdded?.addListener(() => { syncPmsContentScript(); });

const policeAgent = chrome.alarms && chrome.storage.session?.set
  ? SyrocePoliceAgent.create({ chrome, fetch: (...args) => fetch(...args), pmsOrigin: getPmsOrigin,
    send: async (body) => {
      // A profile edit during a batch must not switch this explicitly enabled
      // EGM-session worker to a token/cookie/custom-endpoint transport.
      if ((await getProfile("polis")).mode !== "egm-session") return { ok: false, error: "egm_session_mode_required" };
      const missing = payloadMissingFields(body);
      if (missing.length) return { ok: false, error: `payload_incomplete: ${missing.join(", ")}` };
      return sendToEgmSession(body);
    }, profile: () => getProfile("polis"), installId: getInstallId })
  : null;
if (policeAgent) {
  chrome.alarms.onAlarm.addListener((alarm) => {
    if (alarm.name === SyrocePoliceAgent.ALARM) return policeAgent.run();
  });
  // Restore alarms on every MV3 worker start. storage.session survives worker
  // suspension, but NOT browser restart/extension update. Never store consent
  // or login secrets in persistent storage to make it survive that boundary.
  policeAgent.restore().catch(() => {});
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  // Kendi content script'lerimiz ve yalnız bağlantı testi için kendi options
  // sayfamız kabul edilir. Dış extension/page mesajları fail-closed kalır.
  const optionsUrl = chrome.runtime.getURL ? chrome.runtime.getURL("options.html") : "";
  const fromOptions = Boolean(sender && sender.url && sender.url === optionsUrl);
  if (!sender || sender.id !== chrome.runtime.id || (!sender.tab && !fromOptions)) {
    sendResponse({ ok: false, error: "forbidden" });
    return false;
  }
  if (!msg || typeof msg !== "object") {
    sendResponse({ ok: false, error: "bad_message" });
    return false;
  }

  if (["KBS_AGENT_STATUS", "KBS_AGENT_START", "KBS_AGENT_STOP"].includes(msg.type)) {
    // Page-supplied origin, URL and credentials are never trusted/accepted.
    // Only the top frame of the PMS address set in the extension's own
    // settings (default pms.syroce.com) may control the agent.
    let origin = "";
    try { origin = new URL(sender.url).origin; } catch (_) { /* fail closed */ }
    if (!sender.tab || sender.frameId !== 0 || !origin) {
      sendResponse({ ok: false, error: "forbidden" }); return false;
    }
    getPmsOrigin().then((expected) => {
      if (origin !== expected) return { ok: false, error: "forbidden" };
      if (!policeAgent) return { ok: false, error: "background_unsupported" };
      return msg.type === "KBS_AGENT_START" ? policeAgent.start(msg.binding)
        : msg.type === "KBS_AGENT_STOP" ? policeAgent.stop()
          : policeAgent.status().then(state => ({ ok: true, state }));
    }).then(sendResponse).catch(() => sendResponse({ ok: false, error: "background_unavailable" }));
    return true;
  }

  if (msg.type === "KBS_STATE") {
    (async () => {
      const states = await allStates();
      const installId = await getInstallId();
      sendResponse({
        ok: true,
        version: chrome.runtime.getManifest().version,
        states,
        // Geriye uyumluluk: tekil 'state' alani Polis profiline isaret eder.
        state: states[DEFAULT_AUTHORITY],
        installId,
        backgroundSupported: Boolean(policeAgent),
      });
    })();
    return true;
  }

  if (msg.type === "KBS_SEND") {
    (async () => {
      const result = await sendToKbs(msg.body, msg.authority);
      sendResponse(result);
    })();
    return true;
  }

  if (msg.type === "KBS_TEST_JANDARMA_CONNECTION" && fromOptions) {
    testJandarmaConnection().then(sendResponse);
    return true;
  }

  sendResponse({ ok: false, error: "unknown_type" });
  return false;
});
