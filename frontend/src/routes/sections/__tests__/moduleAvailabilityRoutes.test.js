import { describe, expect, it } from "vitest";

import { channelManagerRoutes } from "../channelManager";
import { hotelFeaturesAiRoutes } from "../hotelFeaturesAi";
import { marketplaceLoyaltyRoutes } from "../marketplaceLoyalty";
import { revenueRmsRoutes } from "../revenueRms";
import { AnalitikRaporlarPage } from "../lazyPages";
import { coreOperationsRoutes } from "../coreOperations";
import { getRouteConfigs } from "../../routeDefinitions";

const p = (component) => ({ type: "protected", component });
const pm = (component, moduleKey) => ({ type: "module", component, moduleKey });
const pa = p;

describe("module availability route gates", () => {
  it("guards HR entry points through the entitlement registry", () => {
    const routes = hotelFeaturesAiRoutes({ p, pm });
    for (const path of ["/hr", "/app/hr", "/staff-management", "/hr/shifts"]) {
      expect(routes.find((route) => route.path === path)).toMatchObject({
        type: "module",
        moduleKey: "hr",
      });
    }
  });

  it("keeps staff self-service outside the HR module gate", () => {
    const route = hotelFeaturesAiRoutes({ p, pm }).find((item) => item.path === "/staff/:id");

    expect(route).toMatchObject({
      type: "protected",
      wrapLayout: true,
      layoutModule: "hr",
      skipModuleScopeBoundary: true,
    });
    expect(route.component).toBeTruthy();
    expect(route).not.toHaveProperty("moduleKey");

    const composed = getRouteConfigs({
      user: { role: "staff", module_scopes: [] },
      tenant: {},
      modules: {},
      isAuthenticated: true,
      onLogout: () => {},
      hasFeature: () => false,
    }).find((item) => item.path === "/staff/:id");
    // The self-service route deliberately skips the visual module boundary,
    // but it is still classified for the route-scope CI inventory.
    expect(composed.moduleScopes).toEqual(['hr']);
  });

  it("opens hotel-owned setup workspaces through their licensed module gates", () => {
    const routes = coreOperationsRoutes({ p, pa, pm, modules: {} });

    expect(routes.find((route) => route.path === "/app/wbe-settings")).toMatchObject({
      type: "module",
      moduleKey: "booking_engine",
    });
    expect(routes.find((route) => route.path === "/app/folio-management")).toMatchObject({
      type: "module",
      moduleKey: "folio_management",
    });
  });

  it("opens advanced analytics with the session, tenant entitlement and reporting scope", () => {
    const path = "/app/analitik";
    const route = revenueRmsRoutes({ p, pm }).find((item) => item.path === path);
    expect(route).toMatchObject({
      type: "module",
      moduleKey: "advanced_analytics",
      component: AnalitikRaporlarPage,
    });

    const session = {
      user: { role: "manager", module_scopes: ["reports"] },
      tenant: { id: "demo" },
      modules: { advanced_analytics: true },
      isAuthenticated: true,
    };
    const composed = getRouteConfigs(session).find((item) => item.path === path);
    expect(composed.moduleScopes).toEqual(["reports"]);
    expect(composed.props).toMatchObject({
      user: session.user,
      tenant: session.tenant,
      modules: session.modules,
    });
  });

  it("preserves feature route type after composing protected props", () => {
    const revenueHub = channelManagerRoutes({ p, pa }).find((route) => route.path === "/app/revenue-hub");
    const rms = revenueRmsRoutes({ p, pm }).find((route) => route.path === "/app/rms");
    const marketplace = marketplaceLoyaltyRoutes({ p }).find((route) => route.path === "/app/marketplace");

    expect(revenueHub).toMatchObject({ type: "feature", featureKey: "hidden_rms" });
    expect(rms).toMatchObject({ type: "feature", featureKey: "hidden_rms" });
    expect(marketplace).toMatchObject({ type: "feature", featureKey: "hidden_marketplace" });
  });
});
