import { describe, expect, it, vi } from 'vitest';

vi.mock('../lazyPages', () => ({
  OnlineCheckin: 'OnlineCheckin',
  FlashReport: 'FlashReport',
  GroupSales: 'GroupSales',
  SalesCRM: 'SalesCRM',
  CRMWorkspace: 'CRMWorkspace',
  ServiceRecovery: 'ServiceRecovery',
  SpaWellness: 'SpaWellness',
  SpaDiningPackages: 'SpaDiningPackages',
  MultiProperty: 'MultiProperty',
  StaffManagement: 'StaffManagement',
  StaffProfile: 'StaffProfile',
  ShiftPlannerPage: 'ShiftPlannerPage',
  HRHub: 'HRHub',
  FnBComplete: 'FnBComplete',
  FnbBeoGenerator: 'FnbBeoGenerator',
  KitchenDisplay: 'KitchenDisplay',
  AIChatbot: 'AIChatbot',
  DynamicPricing: 'DynamicPricing',
  AIWhatsAppConcierge: 'AIWhatsAppConcierge',
  PredictiveAnalytics: 'PredictiveAnalytics',
  SocialMediaRadar: 'SocialMediaRadar',
  RevenueAutopilot: 'RevenueAutopilot',
  RevenueAutopilotMonitor: 'RevenueAutopilotMonitor',
  QualityManagement: 'QualityManagement',
}));

import { getRequiredModule } from '@/components/PlanRouteGuard';
import { hotelFeaturesAiRoutes } from '../hotelFeaturesAi';

describe('multi-property navigation', () => {
  const helpers = {
    p: (component) => ({ component }),
    pm: (component, moduleKey) => ({ component, moduleKey }),
  };

  it('uses the plan-guarded app path as the canonical chain dashboard URL', () => {
    const routes = hotelFeaturesAiRoutes(helpers);
    const canonical = routes.find((route) => route.path === '/app/multi-property');
    const legacy = routes.find((route) => route.path === '/multi-property');

    expect(canonical.component).toBe('MultiProperty');
    expect(canonical).toMatchObject({
      wrapLayout: true,
      layoutModule: 'multi-property',
    });
    expect(getRequiredModule(canonical.path)).toBe('multi_property');
    expect(legacy).toMatchObject({
      type: 'redirect',
      to: '/app/multi-property',
    });
  });

  it('redirects the legacy sales CRM route into the unified CRM sales tab', () => {
    const routes = hotelFeaturesAiRoutes(helpers);
    expect(routes.find((route) => route.path === '/sales-crm')).toMatchObject({
      type: 'redirect',
      to: '/crm?tab=sales',
    });
    expect(routes.find((route) => route.path === '/crm')).toMatchObject({
      component: 'CRMWorkspace',
      wrapLayout: true,
    });
  });

  it('redirects legacy complaint management into CRM guest relations', () => {
    const routes = hotelFeaturesAiRoutes(helpers);
    expect(routes.find((route) => route.path === '/service-recovery')).toMatchObject({
      type: 'redirect',
      to: '/crm?tab=relations',
    });
  });

  it('exposes the quality management workspace', () => {
    const route = hotelFeaturesAiRoutes(helpers).find((item) => item.path === '/quality-management');
    expect(route).toMatchObject({ component: 'QualityManagement', wrapLayout: true });
  });
});

it('keeps the Autopilot results in the application shell with the same module entitlement', () => {
  const route = hotelFeaturesAiRoutes({
    p: (component) => ({ component }),
    pm: (component, moduleKey) => ({ component, moduleKey }),
  }).find((item) => item.path === '/revenue-autopilot/monitor');

  expect(route).toMatchObject({
    component: 'RevenueAutopilotMonitor',
    moduleKey: 'ai_revenue_autopilot',
    wrapLayout: true,
    layoutModule: 'revenue_autopilot_monitor',
  });
});
