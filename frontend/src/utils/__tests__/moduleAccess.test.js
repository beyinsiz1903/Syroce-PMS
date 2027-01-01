import { describe, expect, it } from 'vitest';

import {
  canAccessPath,
  effectiveModuleScopes,
  hasAnyModuleAccess,
  hasExplicitModuleScopes,
  hasModuleAccess,
  moduleScopesForNavItem,
  moduleScopesForPath,
  moduleScopesForPmsTab,
  supplementalModuleNavItems,
} from '../moduleAccess';

describe('moduleAccess', () => {
  it('treats explicit module_scopes as authoritative', () => {
    const user = { role: 'admin', module_scopes: ['cashier'] };
    expect(hasExplicitModuleScopes(user)).toBe(true);
    expect(effectiveModuleScopes(user)).toEqual(['cashier']);
    expect(hasModuleAccess(user, 'cashier')).toBe(true);
    expect(hasModuleAccess(user, 'finance')).toBe(false);
  });

  it('fails closed for malformed explicit scopes', () => {
    expect(effectiveModuleScopes({ role: 'admin', module_scopes: 'cashier' })).toEqual([]);
    expect(hasModuleAccess({ role: 'staff', module_scopes: ['made-up'] }, 'cashier')).toBe(false);
  });

  it('preserves super-admin wildcard access', () => {
    const user = { role: 'super_admin', module_scopes: [] };
    expect(hasModuleAccess(user, 'channel_manager')).toBe(true);
    expect(hasAnyModuleAccess(user, ['cashier', 'reports'])).toBe(true);
    expect(hasAnyModuleAccess(user, moduleScopesForPath('/app/ai'))).toBe(true);
  });

  it('recognizes super-admin roles supplied in the roles list', () => {
    const user = { role: 'operator', roles: ['super_admin'], module_scopes: [] };

    expect(hasModuleAccess(user, 'frontdesk')).toBe(true);
    expect(hasAnyModuleAccess(user, moduleScopesForPath('/app/reservation-calendar'))).toBe(true);
  });

  it('lets legacy finance users reach read-only HR payroll', () => {
    const finance = { role: 'finance' };
    expect(hasModuleAccess(finance, 'hr')).toBe(true);
    expect(hasAnyModuleAccess(finance, moduleScopesForPath('/hr'))).toBe(true);
  });

  it('maps protected routes to the expected user module scope', () => {
    expect(moduleScopesForPath('/app/procurement')).toEqual(['procurement']);
    expect(moduleScopesForPath('/maintenance/work-orders')).toEqual(['maintenance']);
    expect(moduleScopesForPath('/app/cashier')).toEqual(['cashier']);
    expect(moduleScopesForPath('/app/tasks')).toEqual(['tasks']);
    expect(moduleScopesForPath('/agency-requests')).toEqual(['frontdesk']);
    expect(moduleScopesForPath('/app/dashboard')).toEqual([]);
  });

  it('lets a front desk operator with POS scope open the kitchen display', () => {
    const path = '/kitchen-display';
    expect(moduleScopesForPath(path)).toEqual(['kitchen']);
    expect(canAccessPath({ role: 'kitchen' }, path)).toBe(true);
    expect(canAccessPath({ role: 'kitchen' }, '/pos')).toBe(false);
    expect(canAccessPath({ role: 'front_desk', module_scopes: ['pos'] }, path)).toBe(true);
    expect(canAccessPath({ role: 'front_desk', module_scopes: ['reports'] }, path)).toBe(false);
    expect(canAccessPath({ role: 'super_admin', module_scopes: [] }, path)).toBe(true);
  });

  it.each([
    '/app/data-migration',
    '/app/data-migration?batch=batch-1',
    '/app/data-migration#cutover',
  ])('classifies the migration workspace under PMS access: %s', (path) => {
    const scopes = moduleScopesForPath(path);
    expect(scopes).toEqual(['frontdesk']);
    expect(hasAnyModuleAccess({ role: 'admin', module_scopes: ['frontdesk'] }, scopes)).toBe(true);
    expect(hasAnyModuleAccess({ role: 'admin', module_scopes: [] }, scopes)).toBe(false);
    expect(hasAnyModuleAccess({ role: 'admin', module_scopes: ['reports'] }, scopes)).toBe(false);
    expect(moduleScopesForNavItem({ path, moduleKey: 'pms' })).toEqual(scopes);
  });

  it('denies unclassified routes to explicit module users but preserves legacy users', () => {
    const scopedUser = { role: 'staff', module_scopes: ['tasks'] };
    const legacyAdmin = { role: 'admin' };
    const scopes = moduleScopesForPath('/app/ai');

    expect(scopes.length).toBe(1);
    expect(hasAnyModuleAccess(scopedUser, scopes)).toBe(false);
    expect(hasAnyModuleAccess(legacyAdmin, scopes)).toBe(true);
  });

  it('maps navigation items and PMS tabs to user scopes', () => {
    expect(moduleScopesForNavItem({ key: 'invoices', path: '/app/invoices' })).toEqual(['invoice']);
    expect(moduleScopesForNavItem({ key: 'shift_handover', path: '/shift-handover', moduleKey: 'pms' })).toEqual(['frontdesk']);
    expect(moduleScopesForNavItem({ key: 'agency_requests', path: '/agency-requests', moduleKey: 'agency_requests' })).toEqual(['frontdesk']);
    expect(moduleScopesForPmsTab('housekeeping')).toEqual(['housekeeping']);
    expect(moduleScopesForPmsTab('cashier')).toEqual(['cashier']);
    expect(moduleScopesForPmsTab('unknown-tab')).toEqual(['frontdesk']);
  });

  it('denies unclassified navigation to explicit module users', () => {
    const scopedUser = { role: 'staff', module_scopes: ['cashier'] };
    const legacyAdmin = { role: 'admin' };
    const scopes = moduleScopesForNavItem({ key: 'ai_zeka', path: '/app/ai', moduleKey: 'ai' });

    expect(hasAnyModuleAccess(scopedUser, scopes)).toBe(false);
    expect(hasAnyModuleAccess(legacyAdmin, scopes)).toBe(true);
  });

  it('only supplies module workspaces granted to the user', () => {
    const user = { role: 'staff', module_scopes: ['tasks'] };
    const items = supplementalModuleNavItems(user);
    expect(items.map((item) => item.key)).toEqual(['tasks_workspace']);
  });
});
