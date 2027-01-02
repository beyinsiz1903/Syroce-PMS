import { NAV_ITEMS } from '@/config/navItems';
import {
  canAccessNavItem,
  hasSuperAdminRole,
  roleValue,
  supplementalModuleNavItems,
} from '@/utils/moduleAccess';

// What the page's own data needs on the server. Without this a role saw menu
// entries and home shortcuts that opened to an empty or refused page. A value
// is a permission, or a list of roles where the server checks the role.
// Administrators always pass, as on the server.
const HOTEL_MANAGERS = ['supervisor'];
const MAINTENANCE_TEAM = ['supervisor', 'maintenance_technician'];
const RECEPTION = ['supervisor', 'front_desk', 'night_auditor'];
export const NAV_DATA_ACCESS = Object.freeze({
  ai_zeka: 'view_financial_reports',
  analitik_raporlar: 'view_financial_reports',
  agency_pending: HOTEL_MANAGERS,
  agency_readiness: HOTEL_MANAGERS,
  agency_requests: HOTEL_MANAGERS,
  agency_statements: HOTEL_MANAGERS,
  b2b_analytics: 'system_settings',
  block_management: 'create_booking',
  deposit_tracking: 'view_folio',
  early_late_pricing: 'override_rate',
  hurdle_rates: 'override_rate',
  fnb_costing: HOTEL_MANAGERS,
  hotel_network: ['supervisor', 'front_desk', 'night_auditor', 'sales', 'finance', 'revenue_manager'],
  id_photo_admin: RECEPTION,
  id_photo_view_report: 'view_audit_log',
  long_stay: 'view_financial_reports',
  maintenance_assets: MAINTENANCE_TEAM,
  maintenance_plans: MAINTENANCE_TEAM,
  // Reception and housekeeping report faults from their own screens.
  maintenance_work_orders: MAINTENANCE_TEAM,
  integration_hub: 'system_settings',
  mevzuat_raporlari: 'system_settings',
  module_store: 'system_settings',
  multi_property: 'system_settings',
  onboarding_wizard: 'system_settings',
  operational_events: ['supervisor', 'front_desk', 'night_auditor', 'housekeeping'],
  pci_compliance: 'system_settings',
  recalled_messages_report: 'view_audit_log',
  report_scheduler: 'system_settings',
  room_map: 'checkin',
  room_mapping_wizard: 'system_settings',
  security_hub: 'view_financial_reports',
  stock_rehber: 'view_procurement',
  urgent_message_report: 'view_audit_log',
  urgent_permission_admin: 'system_settings',
  xchange: 'system_settings',
});

function lacksDataAccess(user, item) {
  const need = NAV_DATA_ACCESS[item.key];
  if (!need || hasSuperAdminRole(user) || roleValue(user) === 'admin') return false;
  if (Array.isArray(need)) return !need.includes(roleValue(user));
  // Permissions arrive with /auth/me; do not blank the menu before that.
  return Array.isArray(user?.effective_permissions) && !user.effective_permissions.includes(need);
}

/**
 * Otel kabuğu ile Uygulama Merkezi'nin kullandığı tek navigasyon kaynağı.
 * Yetki, lisans, tesis görünürlüğü ve zincir kapsamı burada birlikte uygulanır;
 * böylece bir kullanıcı üst menüde farklı, uygulama merkezinde farklı bir liste
 * görmez.
 */
// Why a page is not in the menu, checked in this order (first failing rule
// wins). Module screens show the same reason next to the module, so "I
// enabled it but it is not in the menu" is answered where it is asked.
export const NAV_HIDDEN_REASONS = {
  hidden_link: 'Menüde gösterilmeyen bağlantı',
  staff_scope: 'Personelin yetki kapsamı dışında',
  hidden_item: 'Tesis menüsünde gizlenmiş',
  not_in_property_list: 'Tesis profilinin menü listesinde yok',
  hidden_group: 'Menü grubu gizlenmiş',
  platform_only: 'Yalnız platform yöneticisi',
  chain_only: 'Yalnız zincir otellerde',
  role: 'Kullanıcının rolü uygun değil',
  not_in_plan: 'Pakette yok',
  module_disabled: 'Yönetici modülü kapattı',
  module_off: 'Modül kapalı',
};

function navigationContext({ user, tenant, isSuperAdmin = false, hasModule = () => true, moduleOffReason }) {
  return {
    user,
    tenant,
    isSuperAdmin,
    hasModule,
    moduleOffReason: moduleOffReason || (() => 'module_off'),
    hiddenGroups: new Set(tenant?.hidden_nav_groups || []),
    hiddenItems: new Set(tenant?.hidden_nav_items || []),
    visibleItems: new Set(tenant?.visible_nav_items || []),
    userRoles: new Set([
      user?.role,
      ...(Array.isArray(user?.roles) ? user.roles : []),
    ].filter(Boolean).map((role) => String(role).trim().toLowerCase())),
  };
}

function hiddenReason(item, ctx) {
  // canAccessNavItem bundles several refusals; name the general ones first so
  // a deliberately hidden link or a role limit is not reported as a missing
  // staff scope. Visibility is unchanged: every rule still has to pass.
  if (!item || item.hidden) return 'hidden_link';
  const platformUser = hasSuperAdminRole(ctx.user);
  if (item.requireSuperAdmin && !platformUser) return 'platform_only';
  if (item.allowedRoles?.length && !platformUser && !item.allowedRoles.includes(roleValue(ctx.user))) return 'role';
  if (!canAccessNavItem(ctx.user, item)) return 'staff_scope';
  if (lacksDataAccess(ctx.user, item)) return 'role';
  // Property-level navigation choices describe the hotel's workspace and
  // must be honoured for administrators too. Platform-only entries remain
  // available through their explicit super-admin routes.
  if (ctx.hiddenItems.has(item.key)) return 'hidden_item';
  if (ctx.visibleItems.size > 0 && !ctx.visibleItems.has(item.key)) return 'not_in_property_list';
  if (item.navGroup && ctx.hiddenGroups.has(item.navGroup)) return 'hidden_group';
  if (item.requireSuperAdmin && !ctx.isSuperAdmin) return 'platform_only';
  if (item.requireChain && !ctx.tenant?.chain_id) return 'chain_only';
  if (
    Array.isArray(item.allowedRoles)
    && !ctx.isSuperAdmin
    && !item.allowedRoles.some((role) => ctx.userRoles.has(String(role).trim().toLowerCase()))
  ) return 'role';
  if (Array.isArray(item.anyModuleKeys) && item.anyModuleKeys.length) {
    if (!item.anyModuleKeys.some((key) => ctx.hasModule(key))) return ctx.moduleOffReason(item.anyModuleKeys[0]);
  } else if (item.moduleKey && !(ctx.isSuperAdmin && item.requireSuperAdmin) && !ctx.hasModule(item.moduleKey)) {
    return ctx.moduleOffReason(item.moduleKey);
  }
  return null;
}

/** One menu decision with its reason: { visible, reason, reasonLabel }. */
export function explainNavigationItem(item, options) {
  const reason = hiddenReason(item, navigationContext(options));
  return { visible: !reason, reason, reasonLabel: reason ? NAV_HIDDEN_REASONS[reason] || reason : null };
}

/**
 * Menu pages a module opens, each with its decision: pages tied to the module
 * (moduleKey / anyModuleKeys) and the module's own workspace (``modulePath``,
 * e.g. the module store, which has no moduleKey). Hidden links and platform
 * pages are not hotel menu pages.
 */
export function moduleNavigationStatus(moduleKey, options, { modulePath } = {}) {
  const ctx = navigationContext(options);
  const pathOf = (path) => String(path || '').split('?')[0];
  return NAV_ITEMS
    .filter((item) => item.moduleKey === moduleKey
      || (item.anyModuleKeys || []).includes(moduleKey)
      || (modulePath && pathOf(item.path) === pathOf(modulePath)))
    .filter((item) => !item.hidden && !item.requireSuperAdmin)
    .map((item) => {
      const reason = hiddenReason(item, ctx);
      return { key: item.key, label: item.label, path: item.path, visible: !reason, reason, reasonLabel: reason ? NAV_HIDDEN_REASONS[reason] || reason : null };
    });
}

export function accessibleNavigationItems(options) {
  const ctx = navigationContext(options);
  const itemLabels = options?.tenant?.nav_item_labels || {};
  return [...NAV_ITEMS, ...supplementalModuleNavItems(options?.user)]
    .filter((item) => !hiddenReason(item, ctx))
    .map((item) => itemLabels[item.key] ? { ...item, label: itemLabels[item.key] } : item);
}

export function navigationItemsByGroup(items) {
  return items.reduce((groups, item) => {
    if (!item.navGroup) return groups;
    (groups[item.navGroup] ||= []).push(item);
    return groups;
  }, {});
}
