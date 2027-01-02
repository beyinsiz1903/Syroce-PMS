import { describe, expect, it } from 'vitest';

import { executiveOpsRoutes } from '../executiveOps';
import { mobileRoutes } from '../mobile';
import { operaParityRoutes } from '../operaParity';

const helpers = {
  p: (component) => ({ component }),
  pa: (component) => ({ component }),
  pm: (component, moduleKey) => ({ component, moduleKey }),
};

describe('application shell routes', () => {
  it.each([
    ['/executive', executiveOpsRoutes, 'gm_dashboards'],
    ['/mobile/gm', mobileRoutes, 'pms_mobile'],
    ['/hurdle-rates', operaParityRoutes, 'hurdle_rates'],
  ])('keeps the global application header on %s', (path, factory, layoutModule) => {
    const route = factory(helpers).find((item) => item.path === path);

    expect(route).toMatchObject({ wrapLayout: true, layoutModule });
  });
});
