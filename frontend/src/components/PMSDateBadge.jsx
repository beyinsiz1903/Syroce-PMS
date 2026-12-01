import { useEffect, useState, useCallback } from "react";
import { useNavigate, useLocation } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { Calendar, AlertTriangle } from "lucide-react";
import api from "@/api/axios";
import { prefetchNightAudit } from "@/lib/prefetch";
import { BUSINESS_DATE_CHANGED_EVENT } from "@/lib/businessDateEvents";

const fmtDate = (iso, locale) => {
  if (!iso) return "—";
  const [y, m, d] = String(iso).split("-").map((s) => parseInt(s, 10));
  if (!y || !m || !d) return iso;
  return new Intl.DateTimeFormat(locale, {
    day: "2-digit",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  }).format(new Date(Date.UTC(y, m - 1, d)));
};

const todayISO = () => {
  const d = new Date();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
};

// SessionStorage cache: Layout her sayfa geçişinde remount oluyor; bu cache sayesinde
// PMS tarihi anında görünür, sadece stale (>2dk) ise fetch tetiklenir.
// Cache tenant_id ile scope edilir — hesap değişiminde başka tenant'ın
// business-date'i sızmaz. Auth değişince App.clearAuthStorage cache key'i temizler.
const BD_CACHE_KEY = "pms_bd_cache_v1";
const currentTenantId = () => {
  try {
    const u = JSON.parse(localStorage.getItem("user") || "null");
    const t = JSON.parse(localStorage.getItem("tenant") || "null");
    return u?.tenant_id || t?.id || t?._id || null;
  } catch { return null; }
};
const readBdCache = () => {
  try {
    const raw = sessionStorage.getItem(BD_CACHE_KEY);
    if (!raw) return null;
    const c = JSON.parse(raw);
    if (Date.now() - (c.t || 0) > 2 * 60 * 1000) return null; // 2dk stale
    if (c.tid && c.tid !== currentTenantId()) return null; // tenant mismatch
    return c;
  } catch { return null; }
};

export default function PMSDateBadge({ inLayout = false, canReviewEndOfDay = true }) {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const location = useLocation();
  const cached = readBdCache();
  const [bd, setBd] = useState(cached?.bd || null);
  const [bdMeta, setBdMeta] = useState(cached?.meta || null);
  const [hidden, setHidden] = useState(false);

  const fetchBD = useCallback(async () => {
    try {
      const r = await api.get("/night-audit/business-date");
      const v = r?.data?.business_date || null;
      setBd(v);
      setBdMeta(r?.data || null);
      try { sessionStorage.setItem(BD_CACHE_KEY, JSON.stringify({ bd: v, meta: r?.data || null, tid: currentTenantId(), t: Date.now() })); } catch { /* sessionStorage quota / private mode — ignore */ }
    } catch (e) {
      const code = e?.response?.status;
      if (code === 401 || code === 403 || code === 404) {
        setHidden(true);
      }
    }
  }, []);

  useEffect(() => {
    const handleBusinessDateChanged = (event) => {
      const value = event?.detail?.businessDate;
      if (!value) {
        fetchBD();
        return;
      }
      setBd(value);
      if (event?.detail?.metadata) setBdMeta(event.detail.metadata);
      setHidden(false);
      try {
        sessionStorage.setItem(BD_CACHE_KEY, JSON.stringify({
          bd: value,
          meta: event?.detail?.metadata || bdMeta,
          tid: currentTenantId(),
          t: Date.now(),
        }));
      } catch { /* sessionStorage quota / private mode — ignore */ }
    };
    window.addEventListener(BUSINESS_DATE_CHANGED_EVENT, handleBusinessDateChanged);
    return () => window.removeEventListener(BUSINESS_DATE_CHANGED_EVENT, handleBusinessDateChanged);
  }, [fetchBD, bdMeta]);

  useEffect(() => {
    // Cache taze ise mount fetch'i atla — interval 5dk'da bir zaten yenileyecek
    if (!cached) fetchBD();
    const id = setInterval(fetchBD, 5 * 60 * 1000);
    return () => clearInterval(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fetchBD]);

  const today = todayISO();
  const isStale = bd && bd < today;
  const showReview = isStale && canReviewEndOfDay;

  // Stale durumu görünür hale gelir gelmez ağır chunk'ı sessizce indir;
  // kullanıcı butonu okuyup tıklayana kadar bundle hazır olur.
  // Hooks kuralı gereği erken return'den ÖNCE.
  useEffect(() => {
    if (showReview && !hidden) prefetchNightAudit();
  }, [showReview, hidden]);

  const [navigating, setNavigating] = useState(false);
  const handleNavigate = useCallback(() => {
    // Zaten Night Audit sayfasındaysak "Açılıyor…" göstermek anlamsız;
    // doğrudan navigate et (no-op) ve state'i değiştirme.
    if (location.pathname === "/night-audit") {
      navigate("/night-audit");
      return;
    }
    setNavigating(true);
    navigate("/night-audit");
  }, [navigate, location.pathname]);

  // Navigation tamamlanınca (path değişince) "Açılıyor…" state'ini sıfırla;
  // aksi halde Night Audit sayfasına varıldıktan sonra bile takılı kalıyor.
  useEffect(() => {
    if (navigating) setNavigating(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location.pathname]);

  // Safety net: lazy chunk indirme uzun sürerse veya navigation hiç gerçekleşmezse
  // (ör. router guard reddederse) buton 3sn sonra normale döner — kalıcı kilit olmaz.
  useEffect(() => {
    if (!navigating) return;
    const id = setTimeout(() => setNavigating(false), 3000);
    return () => clearTimeout(id);
  }, [navigating]);

  if (hidden) return null;

  const containerClass = isStale
    ? "flex items-center gap-2 pl-3 pr-1 py-1 rounded-full bg-amber-50 text-amber-900 text-xs shadow-sm border border-amber-300"
    : "flex items-center gap-2 px-3 py-1 rounded-full bg-white/90 text-slate-700 text-xs shadow-sm border border-slate-200 backdrop-blur-sm";

  return (
    <div
      className={inLayout
        ? "print:hidden flex min-h-9 max-w-full shrink-0 select-none items-center justify-end border-b border-slate-200 bg-slate-50/90 px-3 py-1 dark:border-slate-800 dark:bg-slate-950/70 sm:px-4"
        : "print:hidden max-w-full select-none"}
      data-testid={inLayout ? "layout-business-date-bar" : undefined}
      aria-label={inLayout ? t("nightAudit.businessDayAria", "PMS iş günü") : undefined}
      title={bdMeta?.update_source === "initialization"
        ? t("nightAudit.initializedDateNotice", "İş günü başlangıç kaydından oluşturuldu; Night Audit değildir.")
        : bdMeta?.update_source === "legacy_record"
          ? t("nightAudit.legacyDateNotice", "İş günü eski kayıttan geliyor; Night Audit kaynağı bilinmiyor.")
        : bdMeta?.audit_run_id
          ? t("nightAudit.lastAudit", { defaultValue: "Son Night Audit: {{id}}", id: bdMeta.audit_run_id })
          : undefined}
    >
      <div className={`${containerClass} max-w-full`} data-testid="pms-date-badge">
        {isStale ? (
          <AlertTriangle className="w-3.5 h-3.5 text-amber-600 shrink-0" />
        ) : (
          <Calendar className="w-3.5 h-3.5 text-slate-500 shrink-0" />
        )}
        <span className="font-medium">{t("experience.businessDate", "İş günü")}:</span>
        <span className="font-semibold tabular-nums">{fmtDate(bd, i18n.resolvedLanguage || i18n.language || "tr")}</span>
        {showReview && (
          <button
            type="button"
            onClick={handleNavigate}
            onMouseEnter={prefetchNightAudit}
            onFocus={prefetchNightAudit}
            disabled={navigating}
            className="ml-1 min-h-8 px-2.5 py-1 rounded-full bg-amber-600 hover:bg-amber-700 disabled:bg-amber-700 disabled:cursor-wait text-white text-xs font-medium transition-colors"
            data-testid="pms-date-stale-warning"
            title={t("nightAudit.reviewPreparation", "Gün sonu hazırlığını incele")}
          >
            {navigating
              ? t("nightAudit.opening", "Açılıyor…")
              : t("nightAudit.reviewEndOfDay", "Gün Sonunu İncele")}
          </button>
        )}
      </div>
    </div>
  );
}
