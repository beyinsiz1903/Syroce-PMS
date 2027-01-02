import accessCatalog from '@/config/userAccessCatalog.json';
// Canonical top-level module access helper.
//
// Explicit `module_scopes` is authoritative. When the field is absent we use
// conservative role defaults for backwards compatibility. An explicit empty
// array means the user has no module access.

export const MODULE_SCOPES = Object.freeze([
  'cashier',
  'channel_manager',
  'finance',
  'frontdesk',
  'housekeeping',
  'hr',
  'invoice',
  'maintenance',
  'multi_property',
  'pos',
  'kitchen',
  'spa',
  'procurement',
  'reports',
  'sales',
  'stock',
  'tasks',
  'night_audit',
  'contact_center',
]);

const MODULE_SCOPE_SET = new Set(MODULE_SCOPES);
const LEGACY_UNSCOPED_SURFACE = '__legacy_unscoped_surface__';

const ROLE_DEFAULT_MODULE_SCOPES = Object.freeze({
  admin: MODULE_SCOPES,
  supervisor: MODULE_SCOPES,
  front_desk: ['frontdesk', 'cashier', 'night_audit', 'contact_center'],
  housekeeping: ['housekeeping', 'tasks'],
  sales: ['sales', 'reports'],
  // Finance consumes finalized payroll and its accounting export. Backend
  // already grants VIEW_HR (read-only); keep the route gate aligned so the
  // payroll screen is reachable while manage_hr mutations remain forbidden.
  finance: ['cashier', 'finance', 'hr', 'invoice', 'procurement', 'reports', 'night_audit'],
  procurement: ['procurement', 'stock'],
  staff: [],
  call_center_agent: ['contact_center'],
  maintenance_technician: ['maintenance', 'tasks'],
  revenue_manager: ['channel_manager', 'reports'],
  waiter: ['pos', 'tasks'],
  kitchen: ['kitchen', 'tasks'],
  spa_staff: ['spa', 'tasks'],
  hr_manager: ['hr', 'tasks'],
  night_auditor: ['frontdesk', 'cashier', 'night_audit', 'reports', 'contact_center'],
});

const COMMON_ROUTE_PATHS = new Set([
  '/admin/otel-kullanicilari', // Account administration: page + API admin gates, no HR subscription.
  '/app/dashboard',
  '/dashboard-simple',
  '/app/profile',
  '/profile',
  '/app/izin-avans', // Own leave and advance requests, not the HR module.
  '/app/malzeme-talebi', // Every department may ask for supplies.
]);

const COMMON_NAV_KEYS = new Set(['dashboard', 'tenant_users', 'supply_requests', 'my_hr']);

const EXACT_ROUTE_SCOPES = Object.freeze({
  '/app/pms': ['frontdesk'],
  '/pms': ['frontdesk'],
  '/pms-operations': ['frontdesk'],
  // Migration is a PMS workspace; its route and API retain separate admin gates.
  '/app/data-migration': ['frontdesk'],
  '/app/reservation-calendar': ['frontdesk'],
  '/reservation-calendar': ['frontdesk'],
  '/agency-requests': ['frontdesk'],
  '/walkin': ['frontdesk'],
  '/room-map': ['frontdesk'],
  '/frontdesk/audit-checklist': ['frontdesk'],
  '/shift-handover': ['frontdesk'],
  '/settings/early-late-pricing': ['frontdesk'],
  '/eod-report': ['frontdesk'],
  '/wake-up-calls': ['frontdesk'],
  '/departure-list': ['frontdesk'],
  '/no-show-today': ['frontdesk'],
  '/transfer-parking': ['frontdesk'],
  '/guest-journey': ['frontdesk'],

  // Arıza bildirimi/izleme resepsiyon ve kat hizmetlerine de açık; durum
  // değişikliği ekranda ve API'de teknik servis yetkisine bağlı kalır.
  '/maintenance/work-orders': ['maintenance', 'frontdesk', 'housekeeping'],

  '/housekeeping': ['housekeeping'],
  '/housekeeping-status': ['housekeeping'],
  '/lost-found': ['housekeeping'],

  '/app/cashier': ['cashier'],
  '/folio-detail': ['cashier'],
  '/group-folio': ['cashier'],

  '/invoices': ['invoice'],
  '/app/invoices': ['invoice'],
  '/efatura': ['invoice'],
  '/app/konaklama-vergisi': ['invoice'],

  '/app/general-ledger': ['finance'],
  '/app/bank-reconciliation': ['finance'],
  '/app/fnb-costing': ['finance'],
  '/pending-ar': ['finance'],
  '/city-ledger': ['finance'],

  '/app/procurement': ['procurement'],
  '/app/supplies-market': ['procurement'],
  '/app/stock-rehber': ['stock', 'procurement'],
  '/hotel-inventory': ['stock'],
  '/hotel-inventory/transfers': ['stock'],

  '/sales': ['sales'],
  '/group-sales': ['sales'],
  '/sales-crm': ['sales'],
  '/crm': ['sales'],
  '/quality-management': ['reports', 'housekeeping'],
  '/group-bookings-manage': ['sales'],
  '/block-management': ['sales'],
  '/deposit-tracking': ['sales'],
  '/service-recovery': ['sales'],

  '/hr': ['hr'],
  '/app/hr': ['hr'],
  '/hr/shifts': ['hr'],
  '/staff-management': ['hr'],

  '/reports': ['reports'],
  '/app/reports': ['reports'],
  '/app/raporlar': ['reports'],
  '/app/gelismis-raporlar': ['reports'],
  '/reports/builder': ['reports'],
  '/app/rapor-olusturucu': ['reports'],
  '/reports/official-guest-list': ['reports'],
  '/reports/corporate-contracts': ['reports'],
  '/reports/corporate-contract-approvals': ['reports'],
  '/report-scheduler': ['reports'],
  '/audit-timeline': ['reports'],
  '/urgent-message-report': ['reports'],
  '/recalled-messages-report': ['reports'],
  '/id-photo-view-report': ['reports'],
  '/no-show-analytics': ['reports'],
  '/app/sustainability': ['reports'],
  '/app/migration-observability': ['reports'],
  '/app/mevzuat-raporlari': ['reports'],

  '/channel-manager': ['channel_manager'],
  '/app/channel-manager': ['channel_manager'],
  '/channels': ['channel_manager'],
  '/app/channels': ['channel_manager'],
  '/cm-dashboard': ['channel_manager'],
  '/go-live-readiness': ['channel_manager'],
  '/mapping-manager': ['channel_manager'],
  '/room-mapping-wizard': ['channel_manager'],
  '/unified-rate-manager': ['channel_manager'],
  '/channel-connections': ['channel_manager'],
  '/channel-ops': ['channel_manager'],
  '/wire-failures': ['channel_manager'],
  '/ari-push': ['channel_manager'],
  '/travel-agent-arap': ['channel_manager'],
  '/agency-management': ['channel_manager'],
  '/app/incoming-agency-contracts': ['channel_manager'],
  '/app/agency-statements': ['channel_manager'],
  '/app/agency-readiness': ['channel_manager'],
  '/app/agency-pending': ['channel_manager'],
  '/agency-content': ['channel_manager'],
  '/b2b-analytics': ['channel_manager'],
  '/app/integration-hub': ['channel_manager', 'invoice'],

  '/pos': ['pos'],
  '/pos/terminal': ['pos'],
  '/pos-extensions': ['pos'],
  '/staff/room-service': ['pos'],
  '/app/mice/kitchen': ['pos'],
  '/minibar': ['frontdesk', 'housekeeping'],
  '/reservation-waitlist': ['frontdesk'],
  '/long-stay': ['cashier', 'finance'],
  '/turndown': ['housekeeping'],
  '/golf': ['frontdesk'],

  '/app/tasks': ['tasks'],
  '/app/multi-property': ['multi_property'],
});

const PREFIX_ROUTE_SCOPES = Object.freeze([
  ['/maintenance/', ['maintenance']],
  ['/staff/', ['hr']],
]);

// Routes outside the main operational workspaces still need an explicit
// ownership decision.  Keep this policy path-based (rather than falling back
// to an administrator-only legacy surface) so the route-coverage test can
// make new, unclassified routes fail in CI.
//
// The normal shared/self-service routes are listed in COMMON_ROUTE_PATHS.
// Every route listed here maps to a real operational scope, so an omitted
// policy remains visible as the legacy sentinel and fails CI.
const ROUTE_SCOPE_OVERRIDES = Object.freeze(Object.fromEntries([
  [['frontdesk'], [
    '/activities', '/arrival-list', '/departure-list', '/no-show-today',
    '/online-checkin', '/online-checkin/:bookingId', '/guest/digital-key/:bookingId',
    '/guest/upsell/:bookingId', '/app/hotel-network', '/guest-journey',
    '/housekeeping-mobile-app', '/mobile', '/mobile/frontdesk', '/mobile/gm',
  ]],
  [['housekeeping'], ['/housekeeping-mobile-app', '/mobile/housekeeping']],
  [['maintenance'], ['/mobile/maintenance', '/mobile/maintenance/priority-visual']],
  [['finance'], [
    '/trial-balance', '/app/folio-management', '/mobile/finance', '/app/cost-management',
  ]],
  [['invoice'], ['/app/konaklama-vergisi']],
  [['stock'], ['/mobile/inventory']],
  [['pos'], [
    '/fnb-complete', '/fnb/beo-generator', '/catering',
    '/spa-dining-packages', '/app/room-requests',
    '/mobile/fnb', '/mobile/order-tracking',
  ]],
  [['sales'], [
    '/app/mice', '/app/afsadakat', '/loyalty', '/group-reservations',
    '/function-space', '/suite-connecting', '/mobile/sales', '/mobile/corporate',
    '/sales-crm', '/group-sales', '/service-recovery', '/travel-agent-arap',
    '/app/travel-agent-arap', '/app/incoming-agency-contracts', '/app/agency-statements', '/app/agency-readiness', '/app/agency-pending', '/agency-management',
    '/agency-content', '/b2b-analytics', '/profile-udf', '/app/mailing',
  ]],
  [['reports'], [
    '/app/analitik', '/app/academy', '/app/academy/simulator', '/app/academy-report',
    '/app/academy-manage', '/app/mevzuat-raporlari', '/analytics-export',
    '/data-intelligence', '/data-model', '/data-pipeline', '/forecast-reports',
    '/flash-report', '/hurdle-rates', '/ml-dashboard', '/ml-scheduler',
    '/predictive-analytics', '/revenue-engine', '/revenue-autopilot',
    '/revenue-autopilot-v2', '/revenue-autopilot/monitor', '/social-media-radar',
    '/app/sustainability', '/app/migration-observability', '/mobile/revenue',
    '/mobile/rates', '/app/ai', '/ai-pms', '/ai-whatsapp-concierge',
  ]],
  [['channel_manager'], [
    '/app/revenue-hub', '/app/rms', '/rms', '/hotelrunner', '/exely',
    '/integration-observability', '/integration-credentials',
    '/app/channels', '/mobile/channels', '/rate-manager', '/hr-rate-manager',
    '/unified-rate-manager', '/central-pricing', '/go-live-readiness',
    '/room-mapping-wizard', '/reservation-lineage',
  ]],
  [['channel_manager', 'invoice'], ['/app/integration-hub']],
  [['hr'], ['/hrv2-ops', '/staff/:id']],
  [['contact_center'], [
    '/app/call-center', '/messaging-center', '/messaging-dashboard', '/ota-messaging-hub',
  ]],
  [['multi_property'], [
    '/multi-property-dashboard', '/central-office', '/cross-property-guests',
  ]],
  [['reports'], [
    '/app/dashboard', '/dashboard-simple', '/app/profile', '/profile', '/app/help',
    '/app/applications', '/app/onboarding', '/app/module-store', '/module-store',
    '/app/wbe-settings', '/app/xchange', '/app/compliance/pci', '/features',
    '/app/admin-control-panel', '/app/admin-hub', '/app/admin/leads',
    '/app/physical-security', '/app/security', '/security', '/security-center',
    '/gdpr-compliance', '/encryption-management', '/app/settings', '/settings',
    '/app/guest-relations', '/app/marketplace', '/marketplace', '/app/academy-manage',
    '/app/academy-report', '/app/academy/simulator', '/executive', '/golive-dashboard',
    '/production-golive', '/production-rollout', '/pilot-readiness', '/soak-test',
    '/incident-dashboard', '/incidents', '/lockdown', '/runtime-cockpit',
    '/runtime-infrastructure', '/control-plane', '/platform-scaling', '/observability',
    '/system-health', '/system/performance', '/system/logs', '/system/network',
    '/event-bus', '/operational-events', '/infra-hardening', '/pii-strict-mode', '/templates',
    '/encryption-management', '/app/admin-hub', '/admin/otel-kullanicilari',
    '/admin/tenants', '/admin/agencies', '/admin/agency-integrations', '/admin/agency-sales-locks', '/admin/autonomous-collection',
    '/admin/capx-integration', '/admin/early-warning', '/admin/features',
    '/admin/governance', '/admin/housekeeping', '/admin/integration-credentials',
    '/admin/integrations-overview', '/admin/module-control', '/admin/module-requests', '/admin/module-discovery',
    '/admin/module-health', '/admin/module-report', '/admin/pos', '/admin/quick-id',
    '/admin/rnl-auto-resolve-runs', '/admin/rnl-duplicates', '/admin/room-qr-codes',
    '/admin/site-content', '/admin/urgent-permissions', '/admin/user-roles',
    '/admin/vendors', '/admin/voice-numbers', '/admin/webhook-outbox',
    '/b2b/docs', '/central-office', '/control-plane', '/data-model', '/data-pipeline',
    '/dynamic-pricing', '/encryption-management', '/event-bus', '/executive',
    '/features', '/folio-routing', '/gdpr-compliance', '/id-photo-admin',
    '/incident-dashboard', '/infra-hardening', '/integration-credentials',
    '/ml-scheduler', '/mobile/approvals', '/mobile/logs',
    '/mobile/security', '/module-store', '/observability', '/operational-events',
    '/pii-strict-mode', '/platform-scaling', '/production-golive',
    '/production-rollout', '/runtime-infrastructure', '/security', '/soak-test',
    '/system-health', '/system/logs', '/system/network', '/system/performance',
  ]],
].flatMap(([scopes, paths]) => paths.map((path) => [path, scopes]))));

const NAV_KEY_SCOPES = Object.freeze({
  pms: ['frontdesk'],
  pms_operations: ['frontdesk'],
  reservation_calendar: ['frontdesk'],
  agency_requests: ['frontdesk'],
  shift_handover: ['frontdesk'],
  early_late_pricing: ['frontdesk'],
  walkin: ['frontdesk'],
  room_map: ['frontdesk'],
  wake_up_calls: ['frontdesk'],
  transfer_parking: ['frontdesk'],
  housekeeping_status: ['housekeeping'],
  maintenance_work_orders: ['maintenance', 'frontdesk', 'housekeeping'],
  lost_found: ['housekeeping'],
  invoices: ['invoice'],
  konaklama_vergisi: ['invoice'],
  general_ledger: ['finance'],
  bank_reconciliation: ['finance'],
  fnb_costing: ['finance'],
  procurement: ['procurement'],
  supplies_market: ['procurement'],
  stock_rehber: ['stock', 'procurement'],
  group_bookings: ['sales'],
  block_management: ['sales'],
  deposit_tracking: ['sales'],
  group_folio: ['cashier'],
  channel_manager: ['channel_manager'],
  channels_hub: ['channel_manager'],
  cm_dashboard: ['channel_manager'],
  go_live_readiness: ['channel_manager'],
  unified_rate_manager: ['channel_manager'],
  rate_manager: ['channel_manager'],
  room_mapping_wizard: ['channel_manager'],
  travel_agent_arap: ['channel_manager'],
  agency_management: ['channel_manager'],
  incoming_agency_contracts: ['channel_manager'],
  agency_content: ['channel_manager'],
  b2b_analytics: ['channel_manager'],
  integration_hub: ['channel_manager', 'invoice'],
  multi_property: ['multi_property'],
  reports: ['reports'],
  reports_basic: ['reports'],
  report_builder: ['reports'],
  report_scheduler: ['reports'],
  audit_timeline: ['reports'],
  urgent_message_report: ['reports'],
  recalled_messages_report: ['reports'],
  id_photo_view_report: ['reports'],
  no_show_analytics: ['reports'],
  sustainability_report: ['reports'],
  pos_dashboard: ['pos'],
  kitchen_display: ['kitchen', 'pos'],
  spa_wellness: ['spa', 'frontdesk'],
  hr_hub: ['hr'],
  sales: ['sales'],
  sales_crm: ['sales'],
});

const MODULE_KEY_SCOPES = Object.freeze({
  pms: ['frontdesk'],
  reservation_calendar: ['frontdesk'],
  agency_requests: ['frontdesk'],
  invoices: ['invoice'],
  channel_manager: ['channel_manager'],
  basic_reporting: ['reports'],
  reports: ['reports'],
  hr: ['hr'],
});

export const PMS_TAB_SCOPES = Object.freeze({
  frontdesk: ['frontdesk'],
  rooms: ['frontdesk'],
  guests: ['frontdesk'],
  bookings: ['frontdesk'],
  allotment: ['frontdesk'],
  concierge: ['frontdesk'],
  kbs: ['frontdesk'],
  kvkk: ['frontdesk'],
  housekeeping: ['housekeeping'],
  laundry: ['housekeeping'],
  cashier: ['cashier'],
  upsell: ['sales'],
  reports: ['reports'],
  flash: ['reports'],
  manager_report: ['reports'],
  revenue: ['reports'],
  tasks: ['tasks'],
  pos: ['pos'],
  feedback: ['sales'],
});

export const SUPPLEMENTAL_MODULE_NAV_ITEMS = Object.freeze([
  { key: 'cashier_workspace', label: 'Kasa', path: '/app/cashier', navGroup: 'backoffice', moduleScopes: ['cashier'] },
  { key: 'tasks_workspace', label: 'Görevler', path: '/app/tasks', navGroup: 'operations', navSection: 'daily', moduleScopes: ['tasks'] },
]);

export function roleValue(user) {
  const rawRole = typeof user?.role === 'string' ? user.role : user?.role?.value;
  return typeof rawRole === 'string' ? rawRole.trim().toLowerCase() : '';
}

export function hasSuperAdminRole(user) {
  if (roleValue(user) === 'super_admin') return true;
  if (!Array.isArray(user?.roles)) return false;

  return user.roles.some((role) => {
    const value = typeof role === 'string' ? role : role?.value;
    return typeof value === 'string' && value.trim().toLowerCase() === 'super_admin';
  });
}

export function hasEffectivePermission(user, permission) {
  return hasSuperAdminRole(user) || user?.effective_permissions?.includes(permission) === true;
}

/**
 * For hiding a button or tab whose server call this user may not make. Before
 * /auth/me delivers the permission list nothing is hidden.
 */
export function lacksPermission(user, permission) {
  return Array.isArray(user?.effective_permissions) && !hasEffectivePermission(user, permission);
}

export function hasHousekeepingWorkRole(user) {
  return hasSuperAdminRole(user) || ['admin', 'supervisor', 'housekeeping'].includes(roleValue(user));
}

export function canManagePosChecks(user) {
  return hasSuperAdminRole(user) || (
    ['admin', 'supervisor', 'fnb_manager'].includes(roleValue(user)) &&
    hasEffectivePermission(user, 'post_charge')
  );
}

export function hasExplicitModuleScopes(user) {
  return !!user && user.module_scopes != null;
}

export function normalizeModuleScope(scope) {
  if (typeof scope !== 'string') return null;
  let normalized = scope.trim().toLowerCase().replaceAll('-', '_');
  if (normalized.endsWith('.*')) normalized = normalized.slice(0, -2);
  if (normalized === '*') return normalized;
  return MODULE_SCOPE_SET.has(normalized) ? normalized : null;
}

export function effectiveModuleScopes(user) {
  if (!user) return [];
  const role = roleValue(user);
  if (hasSuperAdminRole(user)) return ['*'];

  if (hasExplicitModuleScopes(user)) {
    if (!Array.isArray(user.module_scopes)) return [];
    return [...new Set(user.module_scopes.map(normalizeModuleScope).filter(Boolean))];
  }

  return ROLE_DEFAULT_MODULE_SCOPES[role] || [];
}

export function hasModuleAccess(user, scope) {
  const granted = effectiveModuleScopes(user);
  if (granted.includes('*')) return true;
  const normalized = normalizeModuleScope(scope);
  if (!normalized) return false;
  return granted.includes(normalized);
}

export function hasAnyModuleAccess(user, scopes) {
  if (!Array.isArray(scopes) || scopes.length === 0) return true;
  if (scopes.includes(LEGACY_UNSCOPED_SURFACE)) {
    return hasSuperAdminRole(user) || (roleValue(user) === 'admin' && !hasExplicitModuleScopes(user));
  }
  return scopes.some((scope) => hasModuleAccess(user, scope));
}

export function moduleScopesForPath(path) {
  if (typeof path !== 'string' || !path) return [LEGACY_UNSCOPED_SURFACE];
  const page = accessPageForPath(path);
  if (page) return [page.module];
  const pathname = path.split('?')[0].split('#')[0];
  if (['/pms', '/app/pms'].includes(pathname)) return [...new Set(Object.values(PMS_TAB_SCOPES).flat())];
  if (COMMON_ROUTE_PATHS.has(pathname)) return [];
  if (Object.hasOwn(ROUTE_SCOPE_OVERRIDES, pathname)) return [...ROUTE_SCOPE_OVERRIDES[pathname]];
  if (EXACT_ROUTE_SCOPES[pathname]) return [...EXACT_ROUTE_SCOPES[pathname]];

  if (pathname.startsWith('/folio-detail/')) return ['cashier'];
  for (const [prefix, scopes] of PREFIX_ROUTE_SCOPES) {
    if (pathname.startsWith(prefix)) return [...scopes];
  }
  return [LEGACY_UNSCOPED_SURFACE];
}

export function moduleScopesForRoute(routeConfig) {
  if (!routeConfig || routeConfig.type === 'public' || routeConfig.type === 'redirect') return [];
  if (Array.isArray(routeConfig.moduleScopes)) {
    if (routeConfig.moduleScopes.length === 0) return [];
    const scopes = routeConfig.moduleScopes.map(normalizeModuleScope).filter(Boolean);
    return scopes.length ? scopes : [LEGACY_UNSCOPED_SURFACE];
  }
  return moduleScopesForPath(routeConfig.path || routeConfig.to || '');
}

export function moduleScopesForNavItem(item) {
  if (!item) return [LEGACY_UNSCOPED_SURFACE];
  if (COMMON_NAV_KEYS.has(item.key)) return [];
  if (Array.isArray(item.moduleScopes)) {
    const scopes = item.moduleScopes.map(normalizeModuleScope).filter(Boolean);
    return scopes.length ? scopes : [LEGACY_UNSCOPED_SURFACE];
  }
  if (NAV_KEY_SCOPES[item.key]) return [...NAV_KEY_SCOPES[item.key]];

  const pathScopes = moduleScopesForPath(item.path || '');
  if (!pathScopes.includes(LEGACY_UNSCOPED_SURFACE)) return pathScopes;

  if (MODULE_KEY_SCOPES[item.moduleKey]) return [...MODULE_KEY_SCOPES[item.moduleKey]];
  return [LEGACY_UNSCOPED_SURFACE];
}

export function moduleScopesForPmsTab(tabKey) {
  return [...(PMS_TAB_SCOPES[tabKey] || ['frontdesk'])];
}

export function supplementalModuleNavItems(user) {
  return SUPPLEMENTAL_MODULE_NAV_ITEMS.filter((item) => hasAnyModuleAccess(user, item.moduleScopes));
}

export function accessPageForPath(path = '') {
  const url = new URL(path, 'https://pms.invalid');
  const pathname = url.pathname.replace(/^\/app\/pms$/, '/pms');
  const tab = url.searchParams.get('tab') || url.hash.slice(1);
  const canonical = pathname === '/pms' && tab ? `/pms?tab=${tab}` : pathname;
  return accessCatalog.pages
    .flatMap(page => page.paths.map(route => ({ page, route })))
    .filter(({ route }) => canonical === route || (!route.includes('?') && canonical.startsWith(route + '/')))
    .sort((a, b) => b.route.length - a.route.length)[0]?.page;
}

// Sayfa, birden fazla çalışma alanının ortak ekranı: backend'deki
// user_access_policy istisnasıyla aynı kural (arıza bildir/izle).
const SHARED_PAGE_PATHS = Object.freeze({
  '/maintenance/work-orders': ['maintenance', 'frontdesk', 'housekeeping'],
  '/kitchen-display': ['kitchen', 'pos'],
  '/spa-wellness': ['spa', 'frontdesk'],
});

export function canAccessPage(user, page) {
  if (hasSuperAdminRole(user)) return true;
  if (!page || !hasModuleAccess(user, page.module) || user?.page_access?.[page.key] === false) return false;
  if (roleValue(user) === 'admin') return true;
  // /auth/me supplies the effective, server-derived permission set.
  // An unhydrated user must not gain access merely by possessing a scope.
  return page.permissions.every(permission => user?.effective_permissions?.includes(permission))
    && (!page.any_permissions?.length || page.any_permissions.some(permission => user?.effective_permissions?.includes(permission)));
}

export function canAccessPath(user, path) {
  if (!user) return false;
  if (hasSuperAdminRole(user)) return true;
  const pathname = path.split('?')[0].split('#')[0];
  if (['/admin/otel-kullanicilari', '/app/settings', '/settings'].includes(pathname)) {
    return roleValue(user) === 'admin';
  }
  const sharedPages = SHARED_PAGE_PATHS[pathname];
  if (sharedPages) {
    return sharedPages.some(key => canAccessPage(user, accessCatalog.pages.find(page => page.key === key)));
  }
  const page = accessPageForPath(path);
  if (page) return canAccessPage(user, page);
  return hasAnyModuleAccess(user, moduleScopesForPath(path));
}

export function canAccessNavItem(user, item) {
  if (!item || item.hidden) return false;
  if (hasSuperAdminRole(user)) return true;
  if (item.requireSuperAdmin) return false;
  if (item.allowedRoles?.length && !item.allowedRoles.includes(roleValue(user))) return false;
  return canAccessPath(user, item.path || '')
    && hasAnyModuleAccess(user, moduleScopesForNavItem(item));
}

export function canAccessPmsTab(user, tab) {
  // Consent records and retention rules answer to the administrator alone.
  if (tab === 'kvkk' && lacksPermission(user, 'system_settings')) return false;
  const page = accessPageForPath(`/pms?tab=${tab}`);
  return page ? canAccessPage(user, page) : hasAnyModuleAccess(user, moduleScopesForPmsTab(tab));
}
