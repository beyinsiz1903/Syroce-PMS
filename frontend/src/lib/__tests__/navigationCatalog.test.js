import { describe, expect, it } from 'vitest';

import { NAV_DATA_ACCESS, accessibleNavigationItems, explainNavigationItem, moduleNavigationStatus } from '@/lib/navigationCatalog';
import { NAV_ITEMS as NAV_ITEMS_FOR_TEST } from '@/config/navItems';

const admin = {
  role: 'admin',
  module_scopes: [
    'frontdesk', 'cashier', 'finance', 'reports', 'sales', 'channel_manager',
    'night_audit',
  ],
};

describe('accessibleNavigationItems compact workspace', () => {
  it('fails closed to the Sapanca-Kartepe allow-list and applies its labels', () => {
    const items = accessibleNavigationItems({
      user: admin,
      tenant: {
        visible_nav_items: [
          'dashboard', 'reservation_calendar', 'pms', 'cashier_workspace',
          'unified_rate_manager', 'settings',
        ],
        nav_item_labels: { settings: 'Yönetim' },
      },
      hasModule: () => true,
    });

    expect(items.map(({ key }) => key)).toEqual([
      'dashboard', 'reservation_calendar', 'pms', 'unified_rate_manager',
      'settings', 'cashier_workspace',
    ]);
    expect(items.find(({ key }) => key === 'settings')?.label).toBe('Yönetim');
    expect(items.some(({ key }) => key === 'room_mapping_wizard')).toBe(false);
  });

  it('keeps the legacy catalogue behavior when no allow-list is configured', () => {
    const items = accessibleNavigationItems({
      user: admin,
      tenant: {},
      hasModule: () => true,
    });

    expect(items.some(({ key }) => key === 'dashboard')).toBe(true);
    expect(items.some(({ key }) => key === 'room_mapping_wizard')).toBe(true);
  });
});

describe('Agency Extranet is licensed apart from the OTA channel manager', () => {
  const keysFor = modules => accessibleNavigationItems({ user: admin, tenant: {}, hasModule: key => modules.includes(key) })
    .map(({ key }) => key);

  it('an agency-only hotel sees the agency pages and shares rates, not the OTA pages', () => {
    const keys = keysFor(['agency_extranet']);
    expect(keys).toEqual(expect.arrayContaining(['incoming_agency_contracts', 'agency_statements', 'unified_rate_manager']));
    expect(keys).not.toContain('channel_connections');
  });

  it('an OTA-only hotel keeps the rate manager but not the agency pages', () => {
    const keys = keysFor(['channel_manager']);
    expect(keys).toContain('unified_rate_manager');
    expect(keys).not.toContain('incoming_agency_contracts');
  });
});

describe('explainNavigationItem: one menu decision with its reason', () => {
  const page = (key) => NAV_ITEMS_FOR_TEST.find((item) => item.key === key);
  const options = (extra = {}) => ({ user: admin, tenant: {}, hasModule: () => true, ...extra });

  it('says why a page is not in the menu, in rule order', () => {
    const statements = page('agency_statements');
    expect(explainNavigationItem(statements, options())).toEqual({ visible: true, reason: null, reasonLabel: null });
    expect(explainNavigationItem(statements, options({ tenant: { hidden_nav_items: ['agency_statements'] } })).reason).toBe('hidden_item');
    expect(explainNavigationItem(statements, options({ tenant: { visible_nav_items: ['dashboard'] } })).reason).toBe('not_in_property_list');
    expect(explainNavigationItem(statements, options({ tenant: { hidden_nav_groups: [statements.navGroup] } })).reason).toBe(statements.navGroup ? 'hidden_group' : null);
    const off = explainNavigationItem(statements, options({ hasModule: () => false, moduleOffReason: () => 'not_in_plan' }));
    expect(off).toMatchObject({ visible: false, reason: 'not_in_plan', reasonLabel: 'Pakette yok' });
    expect(explainNavigationItem(statements, options({ hasModule: () => false })).reason).toBe('module_off');
  });

  it('agrees with the menu for every page', () => {
    const tenant = { visible_nav_items: ['dashboard', 'agency_statements', 'settings'], hidden_nav_items: ['settings'] };
    const hasModule = (key) => key !== 'agency_extranet';
    const shown = new Set(accessibleNavigationItems({ user: admin, tenant, hasModule }).map(({ key }) => key));
    for (const item of NAV_ITEMS_FOR_TEST) {
      expect(explainNavigationItem(item, { user: admin, tenant, hasModule }).visible).toBe(shown.has(item.key));
    }
  });

  it('answers "enabled but not in the menu" per module (property allow-list)', () => {
    const pages = moduleNavigationStatus('agency_extranet', options({ tenant: { visible_nav_items: ['dashboard', 'incoming_agency_contracts'] } }));
    expect(pages.length).toBeGreaterThan(1);
    expect(pages.find((row) => row.key === 'incoming_agency_contracts').visible).toBe(true);
    expect(pages.find((row) => row.key === 'agency_statements')).toMatchObject({ visible: false, reason: 'not_in_property_list' });
    // Shared pages count for each module that opens them.
    expect(moduleNavigationStatus('agency_extranet', options()).some((row) => row.key === 'unified_rate_manager')).toBe(true);
  });
});

describe('menu explanations: review cases', () => {
  const page = (key) => NAV_ITEMS_FOR_TEST.find((item) => item.key === key);
  const fullAdmin = { user: admin, tenant: {}, hasModule: () => true };

  it('reports a deliberately hidden link as such, not as a missing staff scope', () => {
    expect(explainNavigationItem(page('cm_dashboard'), fullAdmin)).toMatchObject({ visible: false, reason: 'hidden_link' });
  });

  it('maps modules to their real workspace pages', () => {
    const mailing = moduleNavigationStatus('mailing', fullAdmin, { modulePath: '/app/mailing' });
    expect(mailing.map(({ key }) => key)).toContain('mailing');
    expect(mailing.find(({ key }) => key === 'mailing').visible).toBe(true);
    const store = moduleNavigationStatus('marketplace', fullAdmin, { modulePath: '/app/module-store' });
    expect(store.map(({ key }) => key)).toEqual(['module_store']);
  });
});

describe('menu entries follow the data the page needs', () => {
  const keysFor = (role, permissions) => accessibleNavigationItems({
    user: { role, effective_permissions: permissions }, tenant: {}, hasModule: () => true,
  }).map(({ key }) => key);

  it('keeps sales away from pages the server refuses', () => {
    const keys = keysFor('sales', ['view_bookings', 'create_booking', 'view_companies', 'create_company', 'edit_company', 'view_reports']);
    expect(keys).toContain('block_management');
    for (const key of ['hurdle_rates', 'deposit_tracking', 'agency_statements', 'urgent_message_report', 'xchange']) expect(keys).not.toContain(key);
  });

  it('shows the room map to reception and agency work to supervisors', () => {
    expect(keysFor('front_desk', ['view_bookings', 'checkin', 'view_folio', 'view_reports'])).toContain('room_map');
    expect(keysFor('front_desk', ['view_bookings', 'checkin', 'view_folio', 'view_reports'])).not.toContain('long_stay');
    expect(keysFor('supervisor', ['view_bookings', 'checkin', 'view_folio', 'view_reports', 'view_financial_reports'])).toContain('long_stay');
  });

  it('shows equipment and planned maintenance to the maintenance team', () => {
    for (const role of ['supervisor', 'maintenance_technician']) {
      expect(keysFor(role, ['view_hk_board'])).toEqual(expect.arrayContaining(['maintenance_assets', 'maintenance_plans']));
    }
  });

  it('names only entries that exist and never limits an administrator', () => {
    const all = accessibleNavigationItems({ user: { role: 'admin', effective_permissions: [] }, tenant: { chain_id: 'c' }, hasModule: () => true }).map(({ key }) => key);
    expect(Object.keys(NAV_DATA_ACCESS).filter((key) => !all.includes(key))).toEqual([]);
  });
});
