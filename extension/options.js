"use strict";

const $ = (id) => document.getElementById(id);

const AUTHORITIES = ["polis", "jandarma"];
const LABELS = { polis: "Polis", jandarma: "Jandarma" };
const HOST_RULES = {
  polis: {
    label: "*.egm.gov.tr",
    test: (h) => h === "egm.gov.tr" || h.endsWith(".egm.gov.tr"),
  },
  jandarma: {
    label: "*.jandarma.gov.tr",
    test: (h) => h === "jandarma.gov.tr" || h.endsWith(".jandarma.gov.tr"),
  },
};
const JANDARMA_SOAP_ENDPOINT = "https://vatandas.jandarma.gov.tr/KBS_Tesis_Servis/SrvShsYtkTml.svc";
let hasSessionPassword = false;
let hasPersistentPassword = false;
const SESSION_PASSWORD_KEY = "jandarmaWebServicePassword";
const PERSISTENT_PASSWORD_KEY = "jandarmaPersistentWebServicePassword";

function fillProfileForm(a, cfg) {
  const c = cfg || {};
  $(`${a}_mode`).value = c.mode || "test";
  $(`${a}_endpoint`).value = c.endpoint || (a === "jandarma" ? JANDARMA_SOAP_ENDPOINT : "");
  $(`${a}_token`).value = c.token || "";
  $(`${a}_requestFormat`).value = c.requestFormat || "json";
  $(`${a}_fieldMap`).value = c.fieldMap ? JSON.stringify(c.fieldMap, null, 2) : "";
  $(`${a}_referenceRegex`).value = c.referenceRegex || "";
  if (a === "jandarma") {
    $("jandarma_userTc").value = c.userTc || "";
    $("jandarma_facilityCode").value = c.facilityCode || "";
    $("jandarma_liveConfirmed").checked = c.liveConfirmed === true;
  }
}

async function load() {
  const { kbsConfig } = await chrome.storage.local.get("kbsConfig");
  const raw = kbsConfig || {};
  // Eski tek-profil bicim duz alanlar tasir -> Polis profiline tasinir.
  const isLegacyFlat =
    !raw.polis && !raw.jandarma && ("mode" in raw || "endpoint" in raw);
  for (const a of AUTHORITIES) {
    if (isLegacyFlat && a === "polis") fillProfileForm(a, raw);
    else fillProfileForm(a, raw[a]);
  }
  const { jandarmaWebServicePassword } = await chrome.storage.session.get(SESSION_PASSWORD_KEY);
  const persistent = await chrome.storage.local.get(PERSISTENT_PASSWORD_KEY);
  hasSessionPassword = Boolean(jandarmaWebServicePassword);
  hasPersistentPassword = Boolean(persistent[PERSISTENT_PASSWORD_KEY]);
  $("jandarma_rememberPassword").checked = hasPersistentPassword;
  $("jandarma_password").placeholder = hasPersistentPassword
    ? "Bu cihazda güvenle hatırlanıyor"
    : hasSessionPassword ? "Bu oturum için yüklendi" : "Yeni web servis şifresi";
}

function buildProfile(a, status) {
  const mode = $(`${a}_mode`).value;
  const endpoint = $(`${a}_endpoint`).value.trim();
  const token = $(`${a}_token`).value.trim();
  const requestFormat = $(`${a}_requestFormat`).value;
  const referenceRegex = $(`${a}_referenceRegex`).value.trim();

  let fieldMap = null;
  const raw = $(`${a}_fieldMap`).value.trim();
  if (raw) {
    try {
      fieldMap = JSON.parse(raw);
    } catch (_e) {
      status.textContent = `${LABELS[a]}: Alan eslestirme gecerli JSON degil.`;
      return null;
    }
    if (typeof fieldMap !== "object" || Array.isArray(fieldMap)) {
      status.textContent = `${LABELS[a]}: Alan eslestirme bir JSON nesnesi olmalidir.`;
      return null;
    }
  }

  if (mode !== "test" && mode !== "egm-session") {
    let host = "";
    try {
      const u = new URL(endpoint);
      host = u.protocol === "https:" ? u.hostname : "";
    } catch (_e) {
      host = "";
    }
    if (!host || !HOST_RULES[a].test(host)) {
      status.textContent = `${LABELS[a]}: KBS ucu https ve ${HOST_RULES[a].label} olmalidir.`;
      return null;
    }
    if (mode === "token" && !token) {
      status.textContent = `${LABELS[a]}: Token modu icin API token gereklidir.`;
      return null;
    }
  }

  const userTc = a === "jandarma" ? $("jandarma_userTc").value.trim() : "";
  const facilityCode = a === "jandarma" ? $("jandarma_facilityCode").value.trim() : "";
  const liveConfirmed = a === "jandarma" && $("jandarma_liveConfirmed").checked;
  if (mode === "jandarma-soap") {
    if (endpoint !== JANDARMA_SOAP_ENDPOINT) {
      status.textContent = "Jandarma: Resmi SOAP modunda servis adresi değiştirilemez.";
      return null;
    }
    if (!/^\d{11}$/.test(userTc) || !/^\d{1,19}$/.test(facilityCode)) {
      status.textContent = "Jandarma: Yetkili T.C. 11 hane, tesis kodu yalnız rakamlardan oluşmalıdır.";
      return null;
    }
    if (!liveConfirmed) {
      status.textContent = "Jandarma: Canli bildirim onay kutusunu isaretleyin.";
      return null;
    }
  }

  return { mode, endpoint, token, requestFormat, fieldMap, referenceRegex, userTc, facilityCode, liveConfirmed };
}

async function save() {
  const status = $("status");
  status.textContent = "";

  const cfg = {};
  for (const a of AUTHORITIES) {
    const profile = buildProfile(a, status);
    if (!profile) return; // dogrulama hatasi -> status zaten yazildi
    cfg[a] = profile;
  }

  await chrome.storage.local.set({ kbsConfig: cfg });
  const password = $("jandarma_password").value;
  const rememberPassword = $("jandarma_rememberPassword").checked;
  let sessionPassword = "";
  if (password) {
    await chrome.storage.session.set({ [SESSION_PASSWORD_KEY]: password });
    hasSessionPassword = true;
    sessionPassword = password;
  } else if (rememberPassword && hasSessionPassword) {
    // Kullanıcı Chrome kapanmadan önce "Bu resepsiyon cihazında hatırla"
    // seçeneğini açarsa şifreyi yeniden yazmasını istemeyelim. Parola zaten
    // extension'ın session deposunda; yalnızca açık cihaz-onayıyla kalıcı
    // cihaz deposuna yükseltilir.
    const session = await chrome.storage.session.get(SESSION_PASSWORD_KEY);
    sessionPassword = session[SESSION_PASSWORD_KEY] || "";
  }
  if (rememberPassword && sessionPassword) {
    await chrome.storage.local.set({ [PERSISTENT_PASSWORD_KEY]: sessionPassword });
    hasPersistentPassword = Boolean(sessionPassword);
  } else if (!rememberPassword) {
    await chrome.storage.local.remove(PERSISTENT_PASSWORD_KEY);
    hasPersistentPassword = false;
  }
  status.textContent = cfg.jandarma.mode === "jandarma-soap" && !password && !hasSessionPassword && !hasPersistentPassword
    ? "Ayarlar kaydedildi. Bu oturum icin web servis sifresini de girin."
    : "Kaydedildi.";
}

async function testJandarmaConnection() {
  const status = $("status");
  status.textContent = "Jandarma bağlantısı doğrulanıyor...";
  // Test, storage'daki son ayarları kullanır; kullanıcı değişiklik yaptıysa
  // önce güvenli biçimde kaydet.
  await save();
  if (!String(status.textContent).startsWith("Kaydedildi")) return;
  chrome.runtime.sendMessage({ type: "KBS_TEST_JANDARMA_CONNECTION" }, (result) => {
    if (chrome.runtime.lastError || !result) {
      status.textContent = "Jandarma bağlantı testi çalıştırılamadı.";
      return;
    }
    status.textContent = result.ok
      ? `Jandarma bağlantısı doğrulandı (${result.code || "Basarili"}).`
      : `Jandarma bağlantısı reddedildi: ${result.error || "bilinmeyen_hata"}`;
  });
}

async function loadPmsOrigin() {
  const stored = (await chrome.storage.local.get(SyrocePmsOrigin.STORAGE_KEY))[SyrocePmsOrigin.STORAGE_KEY];
  $("pms_origin").value = SyrocePmsOrigin.normalize(stored) || "";
}

async function savePmsOrigin() {
  const status = $("pms_origin_status");
  const input = $("pms_origin").value;
  const origin = input.trim() ? SyrocePmsOrigin.normalize(input) : SyrocePmsOrigin.DEFAULT_ORIGIN;
  if (!origin) {
    status.textContent = "Adres https:// ile başlayan bir site adresi olmalı (ör. https://pms.otel.local).";
    return;
  }
  // The permission prompt must come first, while the click still counts.
  if (origin !== SyrocePmsOrigin.DEFAULT_ORIGIN) {
    let granted = false;
    try { granted = await chrome.permissions.request({ origins: [`${origin}/*`] }); } catch (_) { granted = false; }
    if (!granted) {
      status.textContent = "Tarayıcı izni verilmedi; adres kaydedilmedi.";
      return;
    }
  }
  const previous = await SyrocePmsOrigin.get(chrome.storage.local);
  if (origin === SyrocePmsOrigin.DEFAULT_ORIGIN) await chrome.storage.local.remove(SyrocePmsOrigin.STORAGE_KEY);
  else await chrome.storage.local.set({ [SyrocePmsOrigin.STORAGE_KEY]: origin });
  if (previous !== origin && previous !== SyrocePmsOrigin.DEFAULT_ORIGIN) {
    try { await chrome.permissions.remove({ origins: [`${previous}/*`] }); } catch (_) { /* keep going */ }
  }
  $("pms_origin").value = origin === SyrocePmsOrigin.DEFAULT_ORIGIN ? "" : origin;
  status.textContent = `Kaydedildi: ${origin}. Açık PMS sekmesini yenileyin.`;
}

document.addEventListener("DOMContentLoaded", () => {
  load();
  loadPmsOrigin();
  $("save_pms_origin").addEventListener("click", savePmsOrigin);
  $("save").addEventListener("click", save);
  $("jandarma_test_connection").addEventListener("click", testJandarmaConnection);
});
