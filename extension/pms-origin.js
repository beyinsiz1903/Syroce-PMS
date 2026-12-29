"use strict";

// Hangi PMS adresiyle calisilacagi. Varsayilan merkez (pms.syroce.com);
// otel ici kurulumda resepsiyon, eklenti ayarlarindan otelin kendi adresini
// (ör. https://pms.otel.local) girer. Adres SAYFADAN asla alinmaz, yalniz
// eklenti ayarlarindan (chrome.storage.local) okunur.
(function (root) {
  const DEFAULT_ORIGIN = "https://pms.syroce.com";
  const STORAGE_KEY = "pmsOrigin";

  // Yalniz https ve yalniz origin (yol, sorgu, kullanici bilgisi yok).
  function normalize(input) {
    if (typeof input !== "string") return null;
    const raw = input.trim();
    if (!raw) return null;
    let url;
    try { url = new URL(/^[a-z][a-z0-9+.-]*:\/\//i.test(raw) ? raw : `https://${raw}`); }
    catch (_) { return null; }
    if (url.protocol !== "https:") return null;
    if (url.username || url.password || !url.hostname) return null;
    if ((url.pathname && url.pathname !== "/") || url.search || url.hash) return null;
    return url.origin.toLowerCase();
  }

  async function get(storage) {
    try {
      const stored = (await storage.get(STORAGE_KEY))[STORAGE_KEY];
      return normalize(stored) || DEFAULT_ORIGIN;
    } catch (_) {
      return DEFAULT_ORIGIN;
    }
  }

  root.SyrocePmsOrigin = { DEFAULT_ORIGIN, STORAGE_KEY, normalize, get };
})(globalThis);
