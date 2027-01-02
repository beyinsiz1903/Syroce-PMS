import { describe, expect, it } from 'vitest';
import { executiveOpsRoutes } from '../sections/executiveOps';
import { infrastructureRoutes } from '../sections/infrastructure';
import { mobileRoutes } from '../sections/mobile';
import { securityAdminRoutes } from '../sections/securityAdmin';

const helpers = {
  p: () => ({ type: 'protected' }),
  pa: () => ({ type: 'protected', requireSuperAdmin: true }),
  pm: () => ({ type: 'module' }),
};
const routes = [executiveOpsRoutes, infrastructureRoutes, mobileRoutes, securityAdminRoutes].flatMap(build => build(helpers));

// Their data is closed to hotel accounts; an open page would only show errors.
describe('platform screens', () => {
  it.each([
    '/data-pipeline', '/event-bus', '/system-health', '/runtime-infrastructure', '/platform-scaling', '/pii-strict-mode',
    '/pilot-readiness', '/incident-dashboard', '/golive-dashboard', '/production-rollout', '/soak-test',
    '/system/logs', '/system/network', '/mobile/logs', '/mobile/security', '/admin/voice-numbers',
  ])('%s opens for the platform administrator only', path => {
    expect(routes.find(route => route.path === path)?.requireSuperAdmin).toBe(true);
  });
});
