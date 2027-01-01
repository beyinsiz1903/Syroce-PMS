import {
  KonaklamaVergisiModule, HelpCenter, Academy, AcademyReport, AcademyManage, Simulator, MevzuatRaporlari, ExecutiveDashboard,
  AuditTimelinePage, UrgentMessageReportPage, RecalledMessagesReportPage,
  IdPhotoViewReportPage, IdPhotoAdminPage, UrgentPermissionAdminPage,
  PilotReadinessPage, IncidentDashboardPage, GoLiveDashboardPage,
  ProductionRolloutPage, SoakTestDashboard, SystemPerformanceMonitor,
  LogViewer, NetworkTestTools,
} from "./lazyPages";

export function executiveOpsRoutes({ p, pm, pa }) {
  const adminRoute = pa || p;
  return [
    // ── Executive & GM ─────────────────────────────────
    { path: "/app/konaklama-vergisi", ...pm(KonaklamaVergisiModule, "invoices"), wrapLayout: true, layoutModule: "konaklama-vergisi" },
    { path: "/app/help", ...p(HelpCenter), wrapLayout: true, layoutModule: "help" },
    { path: "/app/academy", ...pm(Academy, "academy"), wrapLayout: true, layoutModule: "academy" },
    { path: "/app/academy/simulator", ...pm(Simulator, "academy"), wrapLayout: false },
    { path: "/app/academy-report", ...pm(AcademyReport, "academy"), wrapLayout: true, layoutModule: "academy" },
    { path: "/app/academy-manage", ...pm(AcademyManage, "academy"), wrapLayout: true, layoutModule: "academy" },
    { path: "/app/mevzuat-raporlari", ...pm(MevzuatRaporlari, "basic_reporting"), wrapLayout: true, layoutModule: "mevzuat-raporlari" },
    { path: "/executive", ...pm(ExecutiveDashboard, "gm_dashboards"), wrapLayout: true, layoutModule: "gm_dashboards" },
    { path: "/gm/enhanced", type: "redirect", to: "/executive" },
    { path: "/gm-classic", type: "redirect", to: "/app/dashboard" },

    // ── Ops & Phases ───────────────────────────────────
    { path: "/audit-timeline", ...p(AuditTimelinePage, {}), wrapLayout: true, layoutModule: "audit-timeline" },
    { path: "/app/audit-logs", type: "redirect", to: "/audit-timeline" },
    { path: "/urgent-message-report", ...p(UrgentMessageReportPage, {}), wrapLayout: true, layoutModule: "urgent-message-report" },
    { path: "/recalled-messages-report", ...p(RecalledMessagesReportPage, {}), wrapLayout: true, layoutModule: "recalled_messages_report" },
    { path: "/id-photo-view-report", ...p(IdPhotoViewReportPage, {}), wrapLayout: true, layoutModule: "id-photo-view-report" },
    { path: "/id-photo-admin", ...p(IdPhotoAdminPage, {}), wrapLayout: true, layoutModule: "id-photo-admin" },
    { path: "/admin/urgent-permissions", ...p(UrgentPermissionAdminPage, {}), wrapLayout: true, layoutModule: "urgent_permission_admin" },
    { path: "/pilot-readiness", ...pa(PilotReadinessPage, {}) },
    { path: "/incident-dashboard", ...pa(IncidentDashboardPage, {}) },
    { path: "/golive-dashboard", ...pa(GoLiveDashboardPage, {}) },
    { path: "/production-rollout", ...pa(ProductionRolloutPage, {}) },
    { path: "/soak-test", ...pa(SoakTestDashboard, {}) },

    // ── System Tools ───────────────────────────────────
    { path: "/system/performance", ...adminRoute(SystemPerformanceMonitor) },
    { path: "/system/logs", ...pa(LogViewer) },
    { path: "/system/network", ...pa(NetworkTestTools) },
  ];
}
