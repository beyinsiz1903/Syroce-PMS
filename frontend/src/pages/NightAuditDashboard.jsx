import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import React, { useState, useEffect, useCallback } from "react";
import AccountingPendingNotice from '@/components/night-audit/AccountingPendingNotice';
import { useTranslation } from 'react-i18next';
import axios from "axios";

import { Card, CardHeader, CardTitle, CardContent } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription } from "@/components/ui/dialog";
import { Switch } from "@/components/ui/switch";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs";
import { PageHeader } from "@/components/ui/page-header";
import { KpiCard } from "@/components/ui/kpi-card";
import {
  Moon, Play, Clock, CheckCircle2, XCircle, AlertTriangle,
  RefreshCw, Calendar, FileText, ChevronDown, ChevronUp,
  Users, Building2, BarChart3, Eye, Loader2,
  Shield, Info, Timer, Settings2, Zap,
  TrendingUp, CreditCard, ShieldCheck, Scale, Receipt,
  PieChart, ArrowUpDown, Banknote, AlertOctagon, Search
} from "lucide-react";
import { toast } from "sonner";
import { confirmDialog } from "@/lib/dialogs";
import { emitBusinessDateChanged } from "@/lib/businessDateEvents";
import { buildBusinessDateOriginCopy } from "@/lib/businessDateOriginCopy";
import { cachedTenantCurrency, formatCurrency } from "@/lib/currency";
import { formatCurrencyBreakdown } from "@/lib/reportCurrency";
import {
  NIGHT_AUDIT_RUN_TIMEOUT_MS,
  confirmsNightAuditAdvance,
  isNightAuditTimeout,
  hasCurrentCatchupSimulation,
  requiresCatchupSimulationMode,
} from "@/lib/nightAuditRunSafety";

import {
  StatusBadge, SeverityBadge, StatCard, IntegrityBadge,
  statusConfig, severityConfig, categoryLabels, paymentMethodLabels,
} from '@/components/night-audit/badges';
import OverviewTab from '@/components/night-audit/tabs/OverviewTab';
import PreparationTab from '@/components/night-audit/tabs/PreparationTab';
import FinancialTab from '@/components/night-audit/tabs/FinancialTab';
import ReconciliationTab from '@/components/night-audit/tabs/ReconciliationTab';
import IntegrityTab from '@/components/night-audit/tabs/IntegrityTab';
import ReportTab from '@/components/night-audit/tabs/ReportTab';
const NightAuditDashboard = ({ user, tenant, onLogout }) => {
  const canManageSchedule = ['admin', 'super_admin'].includes(user?.role);
  const canRunAudit = user?.role === 'super_admin' || (user?.effective_permissions || []).includes('run_night_audit');
  const { t, i18n } = useTranslation();
  const [businessDate, setBusinessDate] = useState(null);
  const [previousDate, setPreviousDate] = useState(null);
  const [businessDateMeta, setBusinessDateMeta] = useState(null);
  const [history, setHistory] = useState([]);
  const [historyTotal, setHistoryTotal] = useState(0);
  const [completedTotal, setCompletedTotal] = useState(0);
  const [lastCompletedRun, setLastCompletedRun] = useState(null);
  const [loading, setLoading] = useState(true);
  const [running, setRunning] = useState(false);
  const [expandedRun, setExpandedRun] = useState(null);
  const [exceptions, setExceptions] = useState({});
  const [showRunDialog, setShowRunDialog] = useState(false);
  const [showScheduleDialog, setShowScheduleDialog] = useState(false);
  const [blockedRunDetail, setBlockedRunDetail] = useState(null);
  const [simulationResult, setSimulationResult] = useState(null);
  const [catchupSimulation, setCatchupSimulation] = useState(null);
  const [runActionId, setRunActionId] = useState(null);
  const [previewData, setPreviewData] = useState(null);
  const [prepRefreshKey, setPrepRefreshKey] = useState(0);
  const [scheduleLoading, setScheduleLoading] = useState(false);
  const [activeTab, setActiveTab] = useState("preparation");
  const [financialSummary, setFinancialSummary] = useState(null);
  const [reconciliation, setReconciliation] = useState(null);
  const [integrityCheck, setIntegrityCheck] = useState(null);
  const [reportingDate, setReportingDate] = useState(null);
  const [financialReport, setFinancialReport] = useState(null);
  const [finLoading, setFinLoading] = useState(false);
  const [reportDates, setReportDates] = useState({ start: "", end: "" });
  const [schedule, setSchedule] = useState({
    enabled: false,
    scheduled_hour: 0,
    scheduled_minute: 0,
    timezone: "Europe/Istanbul",
    skip_validations: false,
    auto_retry: true,
    max_retries: 2,
    notify_on_complete: true,
    notify_on_failure: true,
    auto_no_show: "off",
    early_close_from: null,
  });
  const [scheduleStatus, setScheduleStatus] = useState(null);
  const [runOptions, setRunOptions] = useState({
    force_rerun: false,
    skip_validations: false,
    dry_run: false,
    reason: "",
    controlled_catchup: false,
    catchup_confirmed: false,
  });
  const businessDateOriginCopy = businessDateMeta?.is_initialized
    ? buildBusinessDateOriginCopy(businessDateMeta, user)
    : null;
  const tenantCurrency = tenant?.currency || cachedTenantCurrency();
  const money = (amount, currency = tenantCurrency) => formatCurrency(amount || 0, currency, { decimals: 2 });
  const moneyBreakdown = (breakdown, amount = 0) => formatCurrencyBreakdown(breakdown, amount, tenantCurrency);

  const fetchBusinessDate = useCallback(async () => {
    try {
      const res = await axios.get("/night-audit/business-date");
      const nextBusinessDate = res.data.business_date;
      setBusinessDate(nextBusinessDate);
      setPreviousDate(res.data.previous_business_date);
      setBusinessDateMeta(res.data);
      emitBusinessDateChanged(nextBusinessDate, res.data);
      return nextBusinessDate;
    } catch (err) {
      console.error("Business date fetch failed:", err);
      return null;
    }
  }, []);

  const fetchHistory = useCallback(async () => {
    try {
      const [res, completedRes] = await Promise.all([
        axios.get("/night-audit/history", { params: { limit: 20, skip: 0 } }),
        // A busy simulation history must not hide the latest real close.
        axios.get("/night-audit/history", { params: { limit: 1, skip: 0, completed_only: true } }),
      ]);
      const completedRun = (completedRes.data.runs || []).find((run) =>
        !(run.is_dry_run || run.dry_run)
        && ["completed", "completed_with_exceptions"].includes(run.status));
      setLastCompletedRun(completedRun || null);
      const normalizedRuns = (res.data.runs || []).map((run) => ({
        ...run,
        audit_id: run.audit_id || run.id,
        is_dry_run: Boolean(run.is_dry_run ?? run.dry_run),
        rooms_processed: run.rooms_processed ?? run.processed_count ?? 0,
        charges_posted: run.charges_posted ?? run.processed_count ?? 0,
        total_room_revenue: Number(run.total_room_revenue ?? run.total_amount ?? 0),
        total_tax_amount: Number(run.total_tax_amount ?? run.total_tax ?? 0),
        exceptions_count: run.exceptions_count ?? run.errors?.length ?? 0,
        no_shows_processed: run.no_shows_processed ?? 0,
        folios_balanced: run.folios_balanced ?? 0,
        folios_unbalanced: run.folios_unbalanced ?? 0,
      }));
      setHistory(normalizedRuns);
      setHistoryTotal(res.data.total || 0);
      setCompletedTotal(completedRun ? completedRes.data.total || 0 : 0);
      return completedRun || null;
    } catch (err) {
      console.error("History fetch failed:", err);
      setLastCompletedRun(null);
      return null;
    }
  }, []);

  const fetchExceptions = useCallback(async (auditId) => {
    if (exceptions[auditId]) return;
    try {
      const res = await axios.get(`/night-audit/exceptions/${auditId}`);
      setExceptions((prev) => ({ ...prev, [auditId]: res.data.exceptions || [] }));
    } catch (err) {
      console.error("Exceptions fetch failed:", err);
    }
  }, [exceptions]);

  const fetchSchedule = useCallback(async () => {
    try {
      const res = await axios.get("/night-audit/schedule");
      setSchedule(res.data);
    } catch (err) {
      console.error("Schedule fetch failed:", err);
    }
  }, []);

  const fetchScheduleStatus = useCallback(async () => {
    try {
      const res = await axios.get("/night-audit/schedule/status");
      setScheduleStatus(res.data);
    } catch (err) {
      console.error("Schedule status fetch failed:", err);
    }
  }, []);

  const fetchFinancialSummary = useCallback(async (date) => {
    try {
      const params = date ? { date } : {};
      const res = await axios.get("/night-audit/financial-summary", { params });
      setFinancialSummary(res.data);
    } catch (err) {
      console.error("Financial summary fetch failed:", err);
    }
  }, []);

  const fetchReconciliation = useCallback(async (date) => {
    try {
      const params = date ? { date } : {};
      const res = await axios.get("/night-audit/payment-reconciliation", { params });
      setReconciliation(res.data);
    } catch (err) {
      console.error("Reconciliation fetch failed:", err);
    }
  }, []);

  const fetchIntegrityCheck = useCallback(async (date) => {
    try {
      const params = date ? { date } : {};
      const res = await axios.get("/night-audit/integrity-check", { params });
      setIntegrityCheck(res.data);
    } catch (err) {
      console.error("Integrity check fetch failed:", err);
    }
  }, []);

  const fetchFinancialReport = useCallback(async (start, end) => {
    if (!start || !end) return;
    setFinLoading(true);
    try {
      const res = await axios.get("/night-audit/financial-report", {
        params: { start_date: start, end_date: end },
      });
      setFinancialReport(res.data);
    } catch (err) {
      toast.error("Finansal rapor yüklenemedi");
    } finally {
      setFinLoading(false);
    }
  }, []);

  // Resolve completed history before selecting the finance day. Fetching the
  // current business day while history is pending can overwrite this snapshot.
  const loadAll = useCallback(async () => {
    setLoading(true);
    const [, latestCompletedRun] = await Promise.all([
      fetchBusinessDate(),
      fetchHistory(),
      fetchSchedule(),
      fetchScheduleStatus(),
    ]);
    const financeDate = latestCompletedRun?.business_date || null;
    setReportingDate(financeDate);
    await Promise.all([
      fetchFinancialSummary(financeDate),
      fetchReconciliation(financeDate),
      fetchIntegrityCheck(financeDate),
    ]);
    setLoading(false);
  }, [fetchBusinessDate, fetchHistory, fetchSchedule, fetchScheduleStatus, fetchFinancialSummary, fetchReconciliation, fetchIntegrityCheck]);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const handleRunAudit = async () => {
    setRunning(true);
    const requestedBusinessDate = businessDate;
    try {
      const payload = {
        business_date: businessDate,
        force_rerun: runOptions.force_rerun,
        skip_validations: runOptions.skip_validations,
        dry_run: runOptions.dry_run,
        reason: runOptions.reason || null,
        controlled_catchup: runOptions.controlled_catchup,
        simulation_run_id: runOptions.controlled_catchup && hasCurrentCatchupSimulation(catchupSimulation, businessDate) ? catchupSimulation.runId : null,
      };
      const res = await axios.post("/night-audit/run", payload, {
        timeout: NIGHT_AUDIT_RUN_TIMEOUT_MS,
      });
      const result = res.data;
      const postedChargeCount = result.charges_posted ?? result.run?.processed_count ?? 0;
      toast.success(
        runOptions.dry_run
          ? `Simülasyon tamamlandı: ${result.would_post ?? postedChargeCount} işlem öngörüldü`
          : `Gece denetimi tamamlandı: ${postedChargeCount} masraf kaydedildi`
      );
      setShowRunDialog(false);
      setRunOptions({ force_rerun: false, skip_validations: false, dry_run: false, reason: "", controlled_catchup: false, catchup_confirmed: false });
      if (result.dry_run) {
        setSimulationResult(result);
        setCatchupSimulation({ date: result.business_date, runId: result.run?.id || null });
        await fetchHistory();
      } else {
        await loadAll();
      }
      setPrepRefreshKey((k) => k + 1);
    } catch (err) {
      if (isNightAuditTimeout(err)) {
        try {
          const verification = await axios.get("/night-audit/business-date", {
            _noCache: true,
            timeout: 30_000,
          });
          const verifiedDate = verification.data?.business_date;
          if (confirmsNightAuditAdvance(requestedBusinessDate, verifiedDate)) {
            emitBusinessDateChanged(verifiedDate, verification.data);
            toast.success("Gece denetiminin sunucuda tamamlandığı doğrulandı");
            setShowRunDialog(false);
            setRunOptions({ force_rerun: false, skip_validations: false, dry_run: false, reason: "", controlled_catchup: false, catchup_confirmed: false });
            await loadAll();
            setPrepRefreshKey((k) => k + 1);
            return;
          }
        } catch {
          // The mutation outcome remains ambiguous; do not retry it here.
        }
        setShowRunDialog(false);
        toast.error(
          "Gece denetimi sonucu henüz doğrulanamadı. Yeniden başlatmayın; durumu Yenile ile kontrol edin.",
          { duration: 8000 },
        );
        return;
      }
      const detail = err.response?.data?.detail;
      // BLOCKED: backend yapılandırılmış nesne döner ({success:false, code:"BLOCKED", error, run:{errors,warnings}})
      if (typeof detail === "object" && detail) {
        if (["BLOCKED", "VALIDATION_BLOCKED", "NEEDS_RESUME"].includes(detail.code)) {
          const errs = detail.run?.errors || detail.blockers || [detail.error].filter(Boolean);
          const warns = detail.run?.warnings || [];
          setBlockedRunDetail({
            runId: detail.run?.id || detail.run_id || detail.existing_run_id || null,
            businessDate: detail.run?.business_date || businessDate,
            errors: errs,
            warnings: warns,
            isDryRun: runOptions.dry_run || Boolean(detail.run?.dry_run),
          });
          toast.error(
            `Gece denetimi engellendi (${errs.length} hata${warns.length ? `, ${warns.length} uyarı` : ""}). Hazırlık sekmesinden detayları görüp çözebilirsiniz.`,
            { duration: 6000 }
          );
          setActiveTab("preparation");
          setPrepRefreshKey((k) => k + 1);
        } else if (detail.message) {
          toast.error(displayErrorMessage(detail.message));
        } else if (detail.error) {
          toast.error(displayErrorMessage(detail.error));
        } else {
          toast.error("Gece denetimi başarısız oldu");
        }
      } else if (typeof detail === "string") {
        toast.error(displayErrorMessage(detail));
      } else {
        toast.error("Gece denetimi başarısız oldu");
      }
    } finally {
      setRunning(false);
    }
  };

  const handleResumeRun = async (runId) => {
    if (!runId) return;
    setRunActionId(runId);
    try {
      await axios.post(`/night-audit/runs/${runId}/resume`);
      toast.success("Bloklanan gece denetimi tamamlandı");
      setBlockedRunDetail(null);
      await loadAll();
      setPrepRefreshKey((key) => key + 1);
    } catch (err) {
      const detail = err.response?.data?.detail;
      if (detail?.code === "STILL_BLOCKED") {
        setBlockedRunDetail((prev) => ({
          runId,
          businessDate: prev?.businessDate || businessDate,
          errors: detail.blockers || [],
          warnings: prev?.warnings || [],
          isDryRun: prev?.isDryRun || false,
        }));
        toast.error("Denetim hâlâ engelli; aşağıdaki maddeleri çözün");
      } else {
        toast.error(displayErrorMessage(detail?.error || detail || "Denetim devam ettirilemedi"));
      }
    } finally {
      setRunActionId(null);
    }
  };

  const handleAbortRun = async (runId) => {
    if (!runId) return;
    if (!await confirmDialog({
      message: "Bu açık gece denetimi iptal edilsin mi? Kaydedilmiş masraflar geri alınmaz.",
      variant: "danger",
    })) return;
    setRunActionId(runId);
    try {
      await axios.post(`/night-audit/runs/${runId}/abort`);
      toast.success("Açık gece denetimi iptal edildi");
      setBlockedRunDetail(null);
      await loadAll();
      setPrepRefreshKey((key) => key + 1);
    } catch (err) {
      const detail = err.response?.data?.detail;
      toast.error(displayErrorMessage(detail?.error || detail || "Denetim iptal edilemedi"));
    } finally {
      setRunActionId(null);
    }
  };

  const handleSaveSchedule = async () => {
    setScheduleLoading(true);
    try {
      await axios.put("/night-audit/schedule", schedule);
      toast.success(schedule.enabled ? "Otomatik zamanlama aktif edildi" : "Otomatik zamanlama devre dışı bırakıldı");
      setShowScheduleDialog(false);
      await fetchScheduleStatus();
      setPrepRefreshKey((k) => k + 1);
    } catch (err) {
      toast.error("Zamanlama kaydedilemedi");
    } finally {
      setScheduleLoading(false);
    }
  };

  const handleQuickToggleSchedule = async () => {
    const newEnabled = !schedule.enabled;
    try {
      await axios.put("/night-audit/schedule", { ...schedule, enabled: newEnabled });
      setSchedule((prev) => ({ ...prev, enabled: newEnabled }));
      toast.success(newEnabled ? "Otomatik zamanlama aktif" : "Otomatik zamanlama devre dışı");
      await fetchScheduleStatus();
      setPrepRefreshKey((k) => k + 1);
    } catch (err) {
      toast.error("Durum değiştirilemedi");
    }
  };

  // Use functional updater + ref-free comparison so the callback identity is
  // stable across renders and does not retrigger child effects (preview loop fix).
  const handlePreviewLoaded = useCallback((data) => {
    setPreviewData(data);
    const next = data?.business_date;
    if (next) {
      setBusinessDate((prev) => (prev === next ? prev : next));
    }
  }, []);

  const toggleExpand = async (auditId) => {
    if (expandedRun === auditId) {
      setExpandedRun(null);
    } else {
      setExpandedRun(auditId);
      await fetchExceptions(auditId);
    }
  };

  const lastRun = history.length > 0 ? history[0] : null;
  const todayCompleted = lastCompletedRun?.business_date === businessDate;

  // Final close never bypasses blockers. A dry run remains available so the
  // operator can inspect the result without posting or advancing the date.
  const businessDateCatchupRequired = Number(previewData?.date_drift_days || 0) > 1;
  const hasCatchupSimulation = hasCurrentCatchupSimulation(catchupSimulation, businessDate);
  const simulationModeRequired = requiresCatchupSimulationMode(previewData?.date_drift_days, canManageSchedule);
  const controlledCatchupReady = businessDateCatchupRequired
    && canManageSchedule
    && runOptions.controlled_catchup
    && runOptions.catchup_confirmed
    && runOptions.reason.trim().length >= 10;
  const runBlocked = ((previewData?.blockers?.length > 0) || (businessDateCatchupRequired && !controlledCatchupReady)) && !runOptions.dry_run;
  const openRunDialog = (options = {}) => {
    setRunOptions((current) => ({
      ...current,
      dry_run: simulationModeRequired
        ? true : (options.dryRun ?? current.dry_run),
      controlled_catchup: false,
      catchup_confirmed: false,
    }));
    setShowRunDialog(true);
  };

  const ctx = {
    t,
    StatusBadge, SeverityBadge, StatCard, IntegrityBadge,
    statusConfig, severityConfig, categoryLabels, paymentMethodLabels,
    businessDate, previousDate, businessDateMeta, history, historyTotal, loading, running,
    expandedRun, exceptions, schedule, scheduleStatus, scheduleLoading,
    showRunDialog, setShowRunDialog, showScheduleDialog, setShowScheduleDialog,
    activeTab, setActiveTab, runOptions, setRunOptions,
    financialSummary, reconciliation, integrityCheck, financialReport, finLoading,
    reportingDate,
    reportDates, setReportDates,
    fetchBusinessDate, fetchHistory, fetchExceptions, fetchSchedule, fetchScheduleStatus,
    fetchFinancialSummary, fetchReconciliation, fetchIntegrityCheck, fetchFinancialReport,
    handleRunAudit, handleSaveSchedule, handleQuickToggleSchedule,
    handleResumeRun, handleAbortRun, runActionId, canRunAudit, canManageSchedule,
    onOpenRun: async (runId) => {
      setActiveTab("overview");
      setExpandedRun(runId);
      await fetchExceptions(runId);
    },
    toggleExpand,
    user, tenant, onLogout,
    lastRun,
    detail: null,
  };

  return (
    <>
      <div className="p-4 md:p-6 max-w-7xl mx-auto space-y-5">
        {/* Header */}
        <PageHeader
          icon={Moon}
          title="Gece Denetimi"
          subtitle="Gün sonu işlemleri: oda masrafı kaydı, no-show işleme, folio bakiye kontrolü, finansal raporlama"
          actions={
            <>
              <Button
                data-testid="refresh-btn"
                variant="outline"
                size="sm"
                onClick={loadAll}
                disabled={loading}
              >
                <RefreshCw className={`w-4 h-4 mr-1.5 ${loading ? "animate-spin" : ""}`} />
                Yenile
              </Button>
              {canRunAudit && <Button
                data-testid="run-audit-btn"
                size="sm"
                onClick={() => openRunDialog({ dryRun: simulationModeRequired })}
                disabled={running}
              >
                <Play className="w-4 h-4 mr-1.5" />
                {simulationModeRequired ? "Simülasyon Başlat" : businessDateCatchupRequired ? "Kontrollü Gün Kapat" : "Denetim Başlat"}
              </Button>}
            </>
          }
        />
        <h1 data-testid="night-audit-title" className="sr-only">Gece Denetimi</h1>

        {businessDateCatchupRequired && (
          <Card
            className="border-amber-300 bg-amber-50 dark:border-amber-800 dark:bg-amber-950"
            data-testid="business-date-catchup-banner"
            role="alert"
          >
            <CardContent className="flex items-start gap-3 py-3">
              <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-amber-700" />
              <div className="text-sm text-amber-950 dark:text-amber-100">
                <p className="font-semibold">Canlı gün sonu beklemede</p>
                <p className="mt-0.5 text-xs">
                  PMS iş günü takvimden {previewData.date_drift_days} gün geride.
                  Günleri kontrollü olarak kapatmadan finansal kayıt oluşturulamaz; yalnızca simülasyon başlatabilirsiniz.
                </p>
              </div>
            </CardContent>
          </Card>
        )}

        {blockedRunDetail && (
          <Card className="border-rose-300 bg-rose-50 dark:border-rose-800 dark:bg-rose-950" data-testid="blocked-run-details">
            <CardContent className="py-4 space-y-3">
              <div className="flex items-start gap-3">
                <AlertOctagon className="w-5 h-5 text-rose-600 mt-0.5" />
                <div className="min-w-0 flex-1">
                  <p className="text-sm font-semibold text-rose-900">
                    {blockedRunDetail.businessDate} iş günü denetimi engellendi
                  </p>
                  <ul className="mt-2 list-disc pl-5 space-y-1 text-xs text-rose-800">
                    {blockedRunDetail.errors.map((error, index) => <li key={`${index}-${error}`}>{error}</li>)}
                  </ul>
                  {blockedRunDetail.warnings.length > 0 && (
                    <p className="mt-2 text-xs text-amber-800">
                      Uyarılar: {blockedRunDetail.warnings.join(" · ")}
                    </p>
                  )}
                </div>
                {canRunAudit && blockedRunDetail.runId && (
                  <div className="flex gap-2 shrink-0">
                    {!blockedRunDetail.isDryRun && (
                      <Button
                        size="sm"
                        onClick={() => handleResumeRun(blockedRunDetail.runId)}
                        disabled={runActionId === blockedRunDetail.runId}
                      >
                        <Play className="w-4 h-4 mr-1" /> Devam Ettir
                      </Button>
                    )}
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => handleAbortRun(blockedRunDetail.runId)}
                      disabled={runActionId === blockedRunDetail.runId}
                    >
                      <XCircle className="w-4 h-4 mr-1" /> İptal Et
                    </Button>
                  </div>
                )}
              </div>
            </CardContent>
          </Card>
        )}

        <AccountingPendingNotice runs={history} />

        {/* Business Date & Summary Cards */}
                <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
          <KpiCard
            icon={Calendar}
            intent="info"
            label="İş Günü"
            value={businessDate || "-"}
            sub={previousDate ? `Önceki: ${previousDate}` : undefined}
          />
          <KpiCard
            icon={BarChart3}
            intent="success"
            label="Toplam Denetim"
            value={completedTotal}
            sub={todayCompleted ? "Bugün tamamlandı" : "Bugün bekliyor"}
          />
          <KpiCard
            icon={Banknote}
            intent="info"
            label="Son Oda Geliri"
            value={lastCompletedRun ? moneyBreakdown(lastCompletedRun.total_room_revenue_by_currency, lastCompletedRun.total_room_revenue) : "-"}
            sub={lastCompletedRun ? `İş günü: ${lastCompletedRun.business_date} · Vergi: ${moneyBreakdown(lastCompletedRun.total_tax_amount_by_currency, lastCompletedRun.total_tax_amount)}` : "Tamamlanan gerçek gün sonu bulunamadı"}
          />
          <KpiCard
            icon={CreditCard}
            intent="success"
            label="Son Tahsilat"
            value={lastCompletedRun ? moneyBreakdown(lastCompletedRun.total_payments_by_currency, lastCompletedRun.total_payments_amount) : "-"}
            sub={lastCompletedRun ? `İş günü: ${lastCompletedRun.business_date} · Kasaya Giren Net Tutar` : undefined}
          />
          <KpiCard
            icon={Users}
            intent="warning"
            label="Son No-Show"
            value={lastCompletedRun?.no_shows_processed ?? "-"}
            sub={lastCompletedRun ? `${lastCompletedRun.rooms_processed || 0} oda işlendi` : undefined}
          />
        </div>

        {businessDateMeta?.is_initialized && (
          <Card
            className={businessDateMeta.update_source === "night_audit"
              ? "border-emerald-200 bg-emerald-50/60 dark:border-emerald-800 dark:bg-emerald-950/60"
              : "border-amber-300 bg-amber-50/70 dark:border-amber-800 dark:bg-amber-950/70"}
            data-testid="business-date-origin"
          >
            <CardContent className="py-3 flex items-start gap-3">
              {businessDateMeta.update_source === "night_audit" ? (
                <CheckCircle2 className="w-4 h-4 mt-0.5 text-emerald-700 shrink-0" />
              ) : (
                <AlertTriangle className="w-4 h-4 mt-0.5 text-amber-700 shrink-0" />
              )}
              <div className="min-w-0 text-xs text-slate-700">
                <p className="font-semibold text-slate-900">
                  {businessDateOriginCopy.title}
                </p>
                <p className="mt-0.5">
                  {businessDateOriginCopy.detail}
                </p>
                {businessDateMeta.update_source !== "night_audit" && (
                  <p className="mt-1 font-medium text-amber-800">
                    Bu kayıt tek başına Night Audit yapılmış olduğu anlamına gelmez; açık iş günü bundan sonra yalnızca başarılı denetimle ilerler.
                  </p>
                )}
              </div>
            </CardContent>
          </Card>
        )}

        {/* Main Tabs */}
      <Tabs value={activeTab} onValueChange={setActiveTab}>
          <TabsList aria-label="Gece denetimi bölümleri" className="h-auto max-w-full flex-wrap justify-start gap-1">
            <TabsTrigger data-testid="tab-preparation" value="preparation" className="text-xs gap-1.5">
              <Shield className="w-3.5 h-3.5" /> Hazırlık
            </TabsTrigger>
            <TabsTrigger data-testid="tab-overview" value="overview" className="text-xs gap-1.5">
              <Moon className="w-3.5 h-3.5" /> Genel Bakış
            </TabsTrigger>
            <TabsTrigger data-testid="tab-financial" value="financial" className="text-xs gap-1.5">
              <TrendingUp className="w-3.5 h-3.5" /> Finansal Özet
            </TabsTrigger>
            <TabsTrigger data-testid="tab-reconciliation" value="reconciliation" className="text-xs gap-1.5">
              <Scale className="w-3.5 h-3.5" /> Mutabakat
            </TabsTrigger>
            <TabsTrigger data-testid="tab-integrity" value="integrity" className="text-xs gap-1.5">
              <ShieldCheck className="w-3.5 h-3.5" /> Bütünlük
            </TabsTrigger>
            <TabsTrigger data-testid="tab-report" value="report" className="text-xs gap-1.5">
              <FileText className="w-3.5 h-3.5" /> Rapor
            </TabsTrigger>
          </TabsList>

          {/* ═══ Preparation Tab ═══ */}
          <TabsContent value="preparation" className="space-y-4 mt-4">
            <PreparationTab
              canRunAudit={canRunAudit}
              onStartRun={openRunDialog}
              onPreviewLoaded={handlePreviewLoaded}
              onOpenRun={ctx.onOpenRun}
              refreshKey={prepRefreshKey}
            />
          </TabsContent>

          {/* ═══ Overview Tab ═══ */}
          <TabsContent value="overview" className="space-y-4 mt-4">
            <OverviewTab {...ctx} />
          </TabsContent>

          {/* ═══ Financial Summary Tab ═══ */}
          <TabsContent value="financial" className="space-y-4 mt-4">
            <FinancialTab {...ctx} />
          </TabsContent>

          {/* ═══ Reconciliation Tab ═══ */}
          <TabsContent value="reconciliation" className="space-y-4 mt-4">
            <ReconciliationTab {...ctx} />
          </TabsContent>

          {/* ═══ Integrity Check Tab ═══ */}
          <TabsContent value="integrity" className="space-y-4 mt-4">
            <IntegrityTab {...ctx} />
          </TabsContent>

          {/* ═══ Financial Report Tab ═══ */}
          <TabsContent value="report" className="space-y-4 mt-4">
            <ReportTab {...ctx} />
          </TabsContent>
        </Tabs>

        {/* Schedule Settings Dialog */}
        <Dialog open={canManageSchedule && showScheduleDialog} onOpenChange={setShowScheduleDialog}>
          <DialogContent className="max-w-md">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2">
                <Timer className="w-5 h-5 text-indigo-600" />
                Otomatik Zamanlama Ayarları
              </DialogTitle>
              <DialogDescription>
                Gece denetiminin otomatik olarak çalıştırılacağı saat ve seçenekleri yapılandır.
              </DialogDescription>
            </DialogHeader>
            <div className="space-y-4">
              {/* Enable/Disable */}
              <div className="flex items-center justify-between p-3 bg-indigo-50 border border-indigo-200 rounded-lg">
                <div>
                  <p className="text-sm font-medium text-indigo-800">Otomatik Çalıştırma</p>
                  <p className="text-xs text-indigo-600">Belirlenen saatte otomatik olarak çalıştırılır</p>
                </div>
                <Switch
                  data-testid="schedule-enable-switch"
                  checked={schedule.enabled}
                  onCheckedChange={(checked) => setSchedule({ ...schedule, enabled: checked })}
                />
              </div>

              {/* Time Selection */}
              <div>
                <label className="text-xs text-gray-600 mb-1.5 block font-medium">Zamanlama Saati</label>
                <div className="flex gap-2 items-center">
                  <select
                    data-testid="schedule-hour-select"
                    value={schedule.scheduled_hour}
                    onChange={(e) => setSchedule({ ...schedule, scheduled_hour: parseInt(e.target.value) })}
                    className="flex-1 border rounded-lg px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-400 bg-white"
                  >
                    {Array.from({ length: 24 }, (_, i) => (
                      <option key={i} value={i}>{String(i).padStart(2, "0")}</option>
                    ))}
                  </select>
                  <span className="text-lg font-bold text-gray-400">:</span>
                  <select
                    data-testid="schedule-minute-select"
                    value={schedule.scheduled_minute}
                    onChange={(e) => setSchedule({ ...schedule, scheduled_minute: parseInt(e.target.value) })}
                    className="flex-1 border rounded-lg px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-400 bg-white"
                  >
                    {[0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55].map((m) => (
                      <option key={m} value={m}>{String(m).padStart(2, "0")}</option>
                    ))}
                  </select>
                </div>
              </div>

              {/* Timezone */}
              <div>
                <label className="text-xs text-gray-600 mb-1.5 block font-medium">Saat Dilimi</label>
                <select
                  data-testid="schedule-timezone-select"
                  value={schedule.timezone}
                  onChange={(e) => setSchedule({ ...schedule, timezone: e.target.value })}
                  className="w-full border rounded-lg px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-400 bg-white"
                >
                  <option value="Europe/Istanbul">Europe/Istanbul (UTC+3)</option>
                  <option value="Europe/Berlin">Europe/Berlin (UTC+1)</option>
                  <option value="Europe/London">Europe/London (UTC+0)</option>
                  <option value="Europe/Moscow">Europe/Moscow (UTC+3)</option>
                  <option value="Asia/Dubai">Asia/Dubai (UTC+4)</option>
                  <option value="UTC">UTC</option>
                </select>
              </div>

              {/* Unarrived reservations */}
              <div>
                <label className="text-xs text-gray-600 mb-1.5 block font-medium">Gelmeyen rezervasyonlar</label>
                <select
                  data-testid="schedule-auto-no-show-select"
                  value={schedule.auto_no_show || "off"}
                  onChange={(e) => setSchedule({ ...schedule, auto_no_show: e.target.value })}
                  className="w-full border rounded-lg px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-400 bg-white"
                >
                  <option value="off">Personel karar versin (denetim bekler)</option>
                  <option value="non_guaranteed">Garantisizleri otomatik no-show yap</option>
                  <option value="all">Hepsini otomatik no-show yap</option>
                </select>
                <p className="mt-1 text-xs text-gray-500">No-show ücreti rezervasyonun iptal politikasında tanımlıysa folyoya yansır.</p>
              </div>

              {/* Early close */}
              <div>
                <label className="text-xs text-gray-600 mb-1.5 block font-medium">Gece yarısından önce gün kapatma</label>
                <select
                  data-testid="schedule-early-close-select"
                  value={schedule.early_close_from || ""}
                  onChange={(e) => setSchedule({ ...schedule, early_close_from: e.target.value || null })}
                  className="w-full border rounded-lg px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-400 bg-white"
                >
                  <option value="">Kapalı (gece yarısından sonra)</option>
                  {["21:00", "22:00", "22:30", "23:00", "23:30"].map((value) => (
                    <option key={value} value={value}>{value} sonrası</option>
                  ))}
                </select>
              </div>

              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs text-slate-600">
                <p className="font-medium text-slate-800">Sabit güvenlik politikası</p>
                <p className="mt-1">
                  Zamanlanmış gün sonu doğrulamaları atlayamaz. Beklenmedik altyapı hatalarında sistem en fazla iki kez yeniden dener; iş günü gerideyse işlem engellenir ve kayda alınır.
                </p>
              </div>

              <div className="flex justify-end gap-2 pt-2">
                <Button variant="outline" onClick={() => setShowScheduleDialog(false)} disabled={scheduleLoading}>
                  İptal
                </Button>
                <Button
                  data-testid="schedule-save-btn"
                  onClick={handleSaveSchedule}
                  disabled={scheduleLoading}
                  className="bg-indigo-600 hover:bg-indigo-700 text-white"
                >
                  {scheduleLoading ? (
                    <>
                      <Loader2 className="w-4 h-4 mr-1 animate-spin" />
                      Kaydediliyor...
                    </>
                  ) : (
                    <>
                      <CheckCircle2 className="w-4 h-4 mr-1" />
                      Kaydet
                    </>
                  )}
                </Button>
              </div>
            </div>
          </DialogContent>
        </Dialog>

        {/* Run Audit Dialog */}
        <Dialog open={canRunAudit && showRunDialog} onOpenChange={setShowRunDialog}>
          <DialogContent className="max-w-md">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2">
                <Moon className="w-5 h-5 text-indigo-600" />
                Gece Denetimi Başlat
              </DialogTitle>
              <DialogDescription>
                Seçili iş günü için gece denetimi işlemini başlatır.
              </DialogDescription>
            </DialogHeader>
            <div className="space-y-4">
              <div className="p-3 bg-indigo-50 border border-indigo-200 rounded-lg">
                <p className="text-sm text-indigo-800">
                  <strong>İş Günü:</strong> {businessDate || "-"}
                </p>
                <p className="text-xs text-indigo-600 mt-1">
                  Bu tarih için gece denetimi çalıştırılacak
                  {previewData?.calendar_date && previewData?.business_date && (
                    previewData.calendar_date === previewData.business_date
                      ? " · Takvim ile aynı"
                      : ` · Takvim: ${previewData.calendar_date} (${previewData.date_drift_days > 0 ? `${previewData.date_drift_days} gün geride` : `${-previewData.date_drift_days} gün ileride`})`
                  )}
                </p>
              </div>

              {businessDateCatchupRequired && (
                <div className="p-3 bg-amber-50 border border-amber-300 rounded-lg flex items-start gap-2" data-testid="catchup-required-warning">
                  <AlertTriangle className="w-4 h-4 text-amber-700 mt-0.5 flex-shrink-0" />
                  <div className="text-xs text-amber-900">
                    <p className="font-semibold">Kontrollü gün kapatma gerekli</p>
                    <p className="mt-0.5">
                      PMS iş günü takvimden {previewData.date_drift_days} gün geride. Geçmiş iş günü kapatılırken gerekçe denetim geçmişine kaydedilir. Yönetici onayıyla yalnızca açık iş günü kapatılır ve finansal kontroller uygulanır. Simülasyonda gerekçe isteğe bağlıdır.
                    </p>
                    {!hasCatchupSimulation && (
                      <p className="mt-1 font-medium">Doğrudan kapatmak için simülasyon seçimini kaldırın, en az 10 karakterlik gerekçe yazın ve kapatmayı onaylayın.</p>
                    )}
                    {!canManageSchedule && <p className="mt-1 font-medium">Kontrollü kapatma yönetici yetkisi gerektirir. Simülasyonu inceleyebilirsiniz; kapanışı tesis yöneticisi tamamlamalıdır.</p>}
                  </div>
                </div>
              )}

              {/* Engelleyici uyarısı */}
              {previewData && (previewData.blockers?.length > 0) && !runOptions.skip_validations && (
                <div className="p-3 bg-rose-50 border border-rose-200 rounded-lg flex items-start gap-2" data-testid="modal-blockers-warn">
                  <AlertOctagon className="w-4 h-4 text-rose-600 mt-0.5 flex-shrink-0" />
                  <div className="text-xs text-rose-800">
                    <p className="font-medium">{previewData.blockers.length} engelleyici sorun var</p>
                    <p className="mt-0.5">
                      Hazırlık sekmesinden çözmeden canlı gün sonu başlatılamaz. Etki yaratmadan incelemek için simülasyon kullanın.
                    </p>
                    <button
                      type="button"
                      className="mt-1 text-rose-700 underline hover:text-rose-900"
                      onClick={() => { setShowRunDialog(false); setActiveTab("preparation"); }}
                    >
                      Hazırlık sekmesine git
                    </button>
                  </div>
                </div>
              )}

              {/* Options */}
              <div className="space-y-3">
                <label className="flex items-center gap-3 p-2 rounded-lg hover:bg-gray-50 cursor-pointer">
                  <input
                    data-testid="dry-run-checkbox"
                    type="checkbox"
                    checked={runOptions.dry_run}
                    disabled={simulationModeRequired}
                    onChange={(e) => setRunOptions({ ...runOptions, dry_run: e.target.checked, controlled_catchup: false, catchup_confirmed: false })}
                    className="w-4 h-4 rounded border-gray-300 text-indigo-600"
                  />
                  <div>
                    <p className="text-sm font-medium text-gray-800">Simülasyon</p>
                    <p className="text-xs text-gray-500">Değişiklik yapmadan test et</p>
                  </div>
                </label>

                <div>
                  <label htmlFor="night-audit-reason" className="text-xs text-gray-600 mb-1 block">
                    {businessDateCatchupRequired && !runOptions.dry_run ? 'Geçmiş iş günü kapatma gerekçesi (en az 10 karakter)' : 'Denetim açıklaması (isteğe bağlı)'}
                  </label>
                  <input
                    id="night-audit-reason"
                    data-testid="reason-input"
                    type="text"
                    placeholder="Denetim açıklaması"
                    value={runOptions.reason}
                    onChange={(e) => setRunOptions({ ...runOptions, reason: e.target.value })}
                    className="w-full border rounded-lg px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-400"
                  />
                </div>

                {businessDateCatchupRequired && !runOptions.dry_run && (
                  <label className="flex items-start gap-3 rounded-lg border border-amber-300 bg-amber-50 p-3 cursor-pointer" data-testid="controlled-catchup-confirmation">
                    <input
                      type="checkbox"
                      checked={runOptions.controlled_catchup && runOptions.catchup_confirmed}
                      onChange={(e) => setRunOptions({
                        ...runOptions,
                        controlled_catchup: e.target.checked,
                        catchup_confirmed: e.target.checked,
                      })}
                      className="mt-0.5 w-4 h-4 rounded border-gray-300 text-indigo-600"
                    />
                    <span className="text-xs text-amber-950">
                      Finansal kayıt oluşturulabileceğini ve <strong>yalnızca {businessDate}</strong> iş gününün kontrollü olarak kapatılacağını onaylıyorum.
                    </span>
                  </label>
                )}
              </div>

              {runBlocked && (
                <p className="text-xs text-rose-700 pt-1" data-testid="run-blocked-hint">
                  {businessDateCatchupRequired
                    ? "Canlı kapatma için yönetici yetkisi, en az 10 karakterlik gerekçe ve onay gereklidir. Finansal engeller varsa önce çözülmelidir."
                    : "Engelleyici sorunlar çözülmeden canlı gün sonu başlatılamaz. Hazırlık sekmesinden çözün veya yalnızca simülasyon çalıştırın."}
                </p>
              )}

              <div className="flex items-center justify-between gap-3 pt-2 border-t mt-1">
                <Button variant="ghost" onClick={() => setShowRunDialog(false)} disabled={running}>
                  İptal
                </Button>
                <Button
                  data-testid="confirm-run-btn"
                  onClick={handleRunAudit}
                  disabled={running || runBlocked}
                  title={runBlocked ? 'Engelleri çözün veya kontrollü kapatma onayını ve gerekçesini tamamlayın.' : undefined}
                  className="bg-indigo-600 hover:bg-indigo-700 text-white"
                >
                  {running ? (
                    <>
                      <Loader2 className="w-4 h-4 mr-1 animate-spin" />
                      Çalışıyor...
                    </>
                  ) : runOptions.dry_run ? (
                    <>
                      <Eye className="w-4 h-4 mr-1" />
                      Simülasyon Başlat
                    </>
                  ) : (
                    <>
                      <Play className="w-4 h-4 mr-1" />
                      {runOptions.controlled_catchup ? "Kontrollü Kapat" : "Denetimi Başlat"}
                    </>
                  )}
                </Button>
              </div>
            </div>
          </DialogContent>
        </Dialog>

        <Dialog open={Boolean(simulationResult)} onOpenChange={(open) => !open && setSimulationResult(null)}>
          <DialogContent className="max-w-2xl">
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2">
                <Eye className="w-5 h-5 text-indigo-600" />
                Gece Denetimi Simülasyon Sonucu
              </DialogTitle>
              <DialogDescription>
                Bu sonuç yalnızca tahmindir; folyo, rezervasyon, oda ve iş günü değiştirilmedi.
              </DialogDescription>
            </DialogHeader>
            {simulationResult && (
              <div className="space-y-4" data-testid="simulation-result-dialog">
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                  <div className="rounded-lg border p-3">
                    <p className="text-xs text-gray-500">Oda adayı</p>
                    <p className="text-xl font-semibold">{simulationResult.rooms_processed ?? 0}</p>
                  </div>
                  <div className="rounded-lg border p-3">
                    <p className="text-xs text-gray-500">Yazılacak masraf</p>
                    <p className="text-xl font-semibold">{simulationResult.charges_posted ?? 0}</p>
                  </div>
                  <div className="rounded-lg border p-3">
                    <p className="text-xs text-gray-500">No-show adayı</p>
                    <p className="text-xl font-semibold">{simulationResult.no_shows_processed ?? 0}</p>
                  </div>
                  <div className="rounded-lg border p-3">
                    <p className="text-xs text-gray-500">Atlanacak işlem</p>
                    <p className="text-xl font-semibold">{simulationResult.would_skip ?? 0}</p>
                  </div>
                </div>
                <div className="rounded-lg border bg-indigo-50 p-3">
                  <div className="flex justify-between text-sm">
                    <span>Tahmini oda geliri</span>
                    <strong>{moneyBreakdown(simulationResult.total_room_revenue_by_currency, simulationResult.total_room_revenue)}</strong>
                  </div>
                  <div className="flex justify-between text-sm mt-1">
                    <span>Tahmini vergi</span>
                    <strong>{moneyBreakdown(simulationResult.total_tax_amount_by_currency, simulationResult.total_tax_amount)}</strong>
                  </div>
                  <div className="flex justify-between text-sm mt-2 pt-2 border-t border-indigo-200">
                    <span>Toplam tahmini folyo etkisi</span>
                    <strong>{moneyBreakdown(simulationResult.projected_total_by_currency, simulationResult.projected_total)}</strong>
                  </div>
                </div>
                {simulationResult.blockers?.length > 0 && (
                  <div className="rounded-lg border border-rose-200 bg-rose-50 p-3">
                    <p className="text-sm font-semibold text-rose-800 mb-2">
                      Canlı gün sonunu engelleyen sorunlar ({simulationResult.blockers.length})
                    </p>
                    <ul className="list-disc pl-5 space-y-1 text-xs text-rose-800">
                      {simulationResult.blockers.map((blocker, index) => <li key={`${index}-${blocker}`}>{blocker}</li>)}
                    </ul>
                  </div>
                )}
                {simulationResult.warnings?.length > 0 && (
                  <div className="rounded-lg border border-amber-200 bg-amber-50 p-3">
                    <p className="text-sm font-semibold text-amber-800 mb-2">Uyarılar ({simulationResult.warnings.length})</p>
                    <ul className="list-disc pl-5 space-y-1 text-xs text-amber-800">
                      {simulationResult.warnings.map((warning, index) => <li key={`${index}-${warning}`}>{warning}</li>)}
                    </ul>
                  </div>
                )}
                {simulationResult.candidate_details?.length > 0 && (
                  <div className="rounded-lg border overflow-hidden">
                    <div className="bg-gray-50 px-3 py-2 text-sm font-semibold text-gray-800">
                      İşlem planı ({simulationResult.candidate_details.length})
                    </div>
                    <div className="divide-y max-h-64 overflow-y-auto">
                      {simulationResult.candidate_details.map((item, index) => (
                        <div key={`${item.booking_id}-${index}`} className="grid grid-cols-[1fr_auto] gap-3 px-3 py-2 text-xs">
                          <div className="min-w-0">
                            <p className="font-medium text-gray-800">
                              {item.room_no ? `Oda ${item.room_no}` : item.room_id ? "Oda kaydı mevcut" : "Oda atanmamış"} · Rezervasyon {item.booking_id || "-"}
                            </p>
                            <p className={item.status === "skipped" ? "text-amber-700" : "text-gray-500"}>
                              {item.status === "skipped"
                                ? ({
                                    complimentary_accommodation: "Ücretsiz konaklama olduğu için atlanacak",
                                    zero_or_missing_rate: "Oda fiyatı sıfır veya eksik olduğu için atlanacak",
                                    no_open_folio: "Açık misafir folyosu olmadığı için atlanacak",
                                    already_posted_for_business_date: "Bu iş günü için masraf daha önce işlendiği için atlanacak",
                                  }[item.reason] || `Atlanacak: ${item.reason || "neden belirtilmedi"}`)
                                : item.posting_type === "no_show" ? "No-show masrafı yazılacak" : "Oda masrafı yazılacak"}
                            </p>
                          </div>
                          <strong className="whitespace-nowrap text-gray-900">
                            {money(item.total, item.currency)}
                          </strong>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
                <div className="flex flex-wrap justify-end gap-2">
                  <Button onClick={() => setSimulationResult(null)}>Kapat</Button>
                  {businessDateCatchupRequired && canManageSchedule && hasCatchupSimulation && (
                    <Button
                      data-testid="review-controlled-close"
                      disabled={Boolean(simulationResult.blockers?.length)}
                      onClick={() => {
                        setSimulationResult(null);
                        openRunDialog({ dryRun: false });
                      }}
                    >
                      {businessDate} için kontrollü kapatmaya geç
                    </Button>
                  )}
                </div>
              </div>
            )}
          </DialogContent>
        </Dialog>
      </div>
    </>
  );
};

export default NightAuditDashboard;
