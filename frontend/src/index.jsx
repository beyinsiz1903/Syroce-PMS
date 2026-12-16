import React from "react";
import ReactDOM from "react-dom/client";
import "@/index.css";
import { initI18n } from "@/i18n";
import { ThemeProvider } from "next-themes";
import App from "@/App";
import { register as registerServiceWorker } from "@/serviceWorkerRegistration";

// Register before asynchronous i18n/bootstrap work so the window `load` hook
// is never missed. Production-only gating lives in the registration module.
registerServiceWorker();

// Sentry lazy: DSN yoksa hiç indirme; varsa render'ı bloklamadan arka planda
// idle'da yükle. Bu sayede @sentry/react (vendor-sentry ~84 KB gzip) entry
// modulepreload zincirinden çıkıyor → ilk paint hızlanır.
const SENTRY_DSN = import.meta.env.VITE_SENTRY_DSN;
if (SENTRY_DSN) {
  const ric = (cb) =>
    typeof window !== "undefined" && typeof window.requestIdleCallback === "function"
      ? window.requestIdleCallback(cb, { timeout: 3000 })
      : setTimeout(cb, 1500);
  ric(() => {
    import("@sentry/react").then((Sentry) => {
      Sentry.init({
        dsn: SENTRY_DSN,
        environment: import.meta.env.MODE,
        integrations: [
          Sentry.browserTracingIntegration(),
          Sentry.replayIntegration({ maskAllText: true, blockAllMedia: true }),
        ],
        tracesSampleRate: import.meta.env.PROD ? 0.1 : 1.0,
        replaysSessionSampleRate: 0.0,
        replaysOnErrorSampleRate: 1.0,
        sendDefaultPii: false,
        // Stale-chunk hatalarını düşür: yeni deploy sonrası açık sekmenin eski
        // chunk'ları istemesi beklenen bir durumdur; index.html'deki self-heal
        // handler tek seferlik reload ile çözer. SADECE self-heal o anda bu
        // olayı ele alıyorsa (window.__syroceChunkHealing) düşürülür; reload
        // sonrası TEKRAR eden chunk hatası (= gerçekten bozuk deploy) latch'i
        // tetiklemediğinden raporlanır. Spesifik mesaj sınıfları (geniş substring
        // değil) — gerçek bir bundler/JS hatasını maskelemez.
        beforeSend(event, hint) {
          const CHUNK_ERR = [
            "Importing a module script failed",
            "Failed to fetch dynamically imported module",
            "error loading dynamically imported module",
            "is not a valid JavaScript MIME type",
            "Unable to preload CSS",
            // Resolved-but-invalid module (no default export) normalized by
            // lazyWithPreload.js — keep in sync with INVALID_CHUNK_MODULE_MSG.
            "Dynamically imported module is invalid",
            // Raw WebKit/React.lazy resolved-but-invalid module failure.
            // Keep in sync with frontend/index.html.
            "._result.default",
            // Raw Chromium/React.lazy equivalent. Keep in sync with
            // frontend/index.html so a self-healed stale tab is not reported.
            "Cannot read properties of undefined (reading 'default')",
          ];
          const ex = hint && hint.originalException;
          const msg =
            (ex && (ex.message || (typeof ex === "string" ? ex : ""))) ||
            event?.message ||
            event?.exception?.values?.[0]?.value ||
            "";
          const isChunk = msg && CHUNK_ERR.some((c) => msg.indexOf(c) !== -1);
          if (
            isChunk &&
            typeof window !== "undefined" &&
            window.__syroceChunkHealing
          ) {
            return null; // self-heal devrede: iyi huylu stale-tab olayı, düşür
          }
          return event;
        },
      });
    }).catch(() => { /* Sentry yüklenemezse uygulama yine çalışsın */ });
  });
}

if (import.meta.env.DEV) {
  const _origWarn = console.warn;
  console.warn = (...args) => {
    const msg = typeof args[0] === "string" ? args[0] : "";
    if (msg.includes("width(") && msg.includes("height(") && msg.includes("chart")) return;
    _origWarn.apply(console, args);
  };
}

// An older service worker may have cached the homepage as the SPA shell.
if (window.location.pathname !== "/") {
  document.getElementById("public-home-preview")?.remove();
}

// i18n init: ilk render için yalnızca kullanıcının seçtiği dil indirilir.
// İngilizce fallback, ilk ekran kullanılabilir olduktan sonra idle'da ısınır.
initI18n().finally(() => {
  const root = ReactDOM.createRoot(document.getElementById("root"));
  root.render(
    <React.StrictMode>
      <ThemeProvider
        attribute="class"
        defaultTheme="light"
        enableSystem
        storageKey="syroce-theme"
        disableTransitionOnChange
      >
        <App />
      </ThemeProvider>
    </React.StrictMode>,
  );
});
