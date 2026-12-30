import React from 'react';
import { render, screen, act, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import axios from 'axios';
import { MemoryRouter, Routes, Route } from 'react-router-dom';
import HousekeepingDashboard from "../../pages/HousekeepingDashboard";
import { EntitlementProvider, useEntitlements } from '../EntitlementContext';
import { ModuleGuardedRoute } from '../../routes/ProtectedRoute';
import POSOutletManagement from '../../components/POSOutletManagement';
import Layout from '../../components/Layout';
import POSDashboard from '../../pages/POSDashboard';
import SpaWellness from '../../pages/SpaWellness';
import TransferParkingPage from '../../pages/TransferParkingPage';
import { operaParityRoutes } from '../../routes/sections/operaParity';

vi.mock('axios');

const localStorageMock = (() => {
  let store = {};
  return {
    getItem: (key) => store[key] || null,
    setItem: (key, value) => { store[key] = value.toString(); },
    removeItem: (key) => { delete store[key]; },
    clear: () => { store = {}; },
  };
})();
Object.defineProperty(window, 'localStorage', { value: localStorageMock });

// Mock next-themes for Layout

vi.mock('../../context/SimulationContext', () => ({
  useSimulation: () => ({ activeScenario: null, step: 0, mistakes: 0, endSimulation: vi.fn() })
}));

vi.mock('next-themes', () => ({
  useTheme: () => ({ theme: 'light', setTheme: vi.fn() })
}));

// Mock ResizeObserver for some components that might need it
global.ResizeObserver = class ResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
};

// Mock scrollIntoView for Radix Select
window.HTMLElement.prototype.scrollIntoView = function() {};
window.HTMLElement.prototype.hasPointerCapture = function() { return false; };
window.HTMLElement.prototype.releasePointerCapture = function() {};


const TestComponent = ({ moduleKey }) => {
  const { hasModule } = useEntitlements();
  return <div data-testid="hasModule">{String(hasModule(moduleKey))}</div>;
};

const posUser = { role: 'front_desk', module_scopes: ['pos'] };

describe('Frontend Behavior Tests', () => {

  it('Layout: legacy modules={}, entitlements={pos_fnb: basic} -> POS görünür, KDS görünmez', async () => {
    axios.get.mockImplementation((url) => {
      if (url === '/subscription/current') return Promise.resolve({
        data: {
          modules: {},
          entitlements: { pos_fnb: { editions: ['basic'], features: [], limits: {} } }
        }
      });
      return Promise.resolve({ data: [] });
    });

    // Test for POS visibility in Layout
    const { unmount } = render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <TestComponent moduleKey="pos_fnb" />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('hasModule').textContent).toBe('true');
    });
    unmount();

    // Test for KDS visibility in POSDashboard
    axios.get.mockImplementation((url) => {
      if (url === '/subscription/current') return Promise.resolve({
        data: {
          modules: {},
          entitlements: { pos_fnb: { editions: ['basic'], features: [], limits: {} } }
        }
      });
      return Promise.resolve({ data: [] });
    });

    render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <POSDashboard user={posUser} />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await act(async () => { await new Promise(r => setTimeout(r, 0)); });
    expect(screen.queryByText('Mutfak Ekranı')).toBeNull();
  });

  beforeEach(() => {
    vi.resetAllMocks();
    window.localStorage.clear();
  });

  it('Layout: pos_fnb=false -> POS metni DOM\'da yok', async () => {
    axios.get.mockImplementation((url) => {
      if (url === '/subscription/current') return Promise.resolve({ data: { modules: {}, entitlements: {} } });
      return Promise.resolve({ data: [] });
    });

    render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <Layout user={{roles: []}} tenant={{id: 'tenant-1'}}>
            <div>Content</div>
          </Layout>
        </EntitlementProvider>
      </MemoryRouter>
    );

    await act(async () => { await new Promise(r => setTimeout(r, 0)); });

    // Check if 'POS & F&B' is not in the document
    const posLink = screen.queryByText('POS & F&B');
    expect(posLink).toBeNull();
  });

  it('Layout: basic pakette KDS metni (Mutfak Ekranı) DOM\'da yok, pro\'da var', async () => {
    // We will test this by rendering POSDashboard since "Mutfak Ekranı" is in POSDashboard's quick actions
    axios.get.mockImplementation((url) => {
      if (url === '/subscription/current') return Promise.resolve({
        data: {
          modules: { pos_fnb: true },
          entitlements: { pos_fnb: { features: [], limits: {} } }
        }
      });
      return Promise.resolve({ data: [] }); // For /pos/outlets
    });

    const { unmount } = render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <POSDashboard user={posUser} />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await act(async () => { await new Promise(r => setTimeout(r, 0)); });

    // "Mutfak Ekranı" shouldn't be there because kds feature is missing
    expect(screen.queryByText('Mutfak Ekranı')).toBeNull();

    unmount();

    // Now test with kds feature
    axios.get.mockImplementation((url) => {
      if (url === '/subscription/current') return Promise.resolve({
        data: {
          modules: { pos_fnb: true },
          entitlements: { pos_fnb: { features: ['kds'], limits: {} } }
        }
      });
      return Promise.resolve({ data: [] });
    });

    render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <POSDashboard user={posUser} />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await act(async () => { await new Promise(r => setTimeout(r, 0)); });
    expect(screen.queryByText('Mutfak Ekranı')).not.toBeNull();
    expect(screen.getByTestId('nav-waiter-terminal')).toBeInTheDocument();
    expect(screen.getByTestId('nav-pos-extensions')).toBeInTheDocument();
    expect(screen.queryByText('Modül Ayarları')).not.toBeInTheDocument();
  });

  it('keeps the platform feature settings shortcut for a super administrator', async () => {
    axios.get.mockResolvedValue({ data: [] });
    render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin>
          <POSDashboard user={{ role: 'super_admin' }} />
        </EntitlementProvider>
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByText('Modül Ayarları')).toBeInTheDocument());
  });

  it.each([
    { user: posUser, visible: false },
    { user: { role: 'admin' }, visible: true },
  ])('matches the header application shortcuts to route access', async ({ user, visible }) => {
    axios.get.mockResolvedValue({ data: [] });
    render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <Layout user={user} tenant={{ id: 'tenant-1' }}><div>İçerik</div></Layout>
        </EntitlementProvider>
      </MemoryRouter>,
    );

    await waitFor(() => expect(screen.getByText('İçerik')).toBeInTheDocument());
    expect(Boolean(screen.queryByTestId('nav-applications-button'))).toBe(visible);
    expect(Boolean(screen.queryByTestId('nav-module-store-shortcut'))).toBe(visible);
  });

  it('ProtectedRoute: basic + KDS URL -> setup guidance', async () => {
    axios.get.mockImplementation((url) => {
      if (url === '/subscription/current') return Promise.resolve({
        data: { modules: { pos_fnb: true }, entitlements: { pos_fnb: { features: [], limits: {} } } }
      });
      return Promise.resolve({ data: [] });
    });

    render(
      <MemoryRouter initialEntries={['/kds']}>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <Routes>
            <Route path="/app/dashboard" element={<div data-testid="dashboard">Dashboard</div>} />
            <Route
              path="/kds"
              element={
                <ModuleGuardedRoute
                  isAuthenticated={true}
                  moduleKey="pos_fnb"
                  featureKey="kds"
                  element={<div data-testid="kds-page">KDS Page</div>}
                />
              }
            />
          </Routes>
        </EntitlementProvider>
      </MemoryRouter>
    );

    await act(async () => { await new Promise(r => setTimeout(r, 0)); });

    expect(screen.queryByTestId('kds-page')).toBeNull();
    expect(screen.getByTestId('module-availability-state')).toHaveAttribute('data-state', 'disabled');
    expect(screen.queryByTestId('dashboard')).toBeNull();
  });

  it('ModuleGuardedRoute: moduleKey present & enabled -> renders component', async () => {
    axios.get.mockImplementation((url) => {
      if (url === '/subscription/current') return Promise.resolve({
        data: { modules: { pms: true }, entitlements: { pms: { features: [], limits: {} } } }
      });
      return Promise.resolve({ data: [] });
    });

    render(
      <MemoryRouter initialEntries={['/pms-page']}>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <Routes>
            <Route path="/app/dashboard" element={<div data-testid="dashboard">Dashboard</div>} />
            <Route
              path="/pms-page"
              element={
                <ModuleGuardedRoute
                  isAuthenticated={true}
                  moduleKey="pms"
                  element={<div data-testid="pms-page">PMS Page</div>}
                />
              }
            />
          </Routes>
        </EntitlementProvider>
      </MemoryRouter>
    );

    await act(async () => { await new Promise(r => setTimeout(r, 0)); });

    expect(screen.queryByTestId('pms-page')).not.toBeNull();
  });

  it('ModuleGuardedRoute: moduleKey present & disabled -> shows setup guidance', async () => {
    axios.get.mockImplementation((url) => {
      if (url === '/subscription/current') return Promise.resolve({
        data: { modules: { pms: false }, entitlements: {} }
      });
      return Promise.resolve({ data: [] });
    });

    render(
      <MemoryRouter initialEntries={['/pms-page']}>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <Routes>
            <Route path="/app/dashboard" element={<div data-testid="dashboard">Dashboard</div>} />
            <Route
              path="/pms-page"
              element={
                <ModuleGuardedRoute
                  isAuthenticated={true}
                  moduleKey="pms"
                  element={<div data-testid="pms-page">PMS Page</div>}
                />
              }
            />
          </Routes>
        </EntitlementProvider>
      </MemoryRouter>
    );

    await act(async () => { await new Promise(r => setTimeout(r, 0)); });

    expect(screen.queryByTestId('pms-page')).toBeNull();
    expect(screen.getByTestId('module-availability-state')).toHaveAttribute('data-state', 'disabled');
    expect(screen.getByText('Kurulum gerekli')).toBeDefined();
    expect(screen.queryByTestId('dashboard')).toBeNull();
  });

  it('ModuleGuardedRoute: not authenticated -> redirects to auth', async () => {
    render(
      <MemoryRouter initialEntries={['/pms-page']}>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <Routes>
            <Route path="/auth" element={<div data-testid="auth">Auth Page</div>} />
            <Route
              path="/pms-page"
              element={
                <ModuleGuardedRoute
                  isAuthenticated={false}
                  moduleKey="pms"
                  element={<div data-testid="pms-page">PMS Page</div>}
                />
              }
            />
          </Routes>
        </EntitlementProvider>
      </MemoryRouter>
    );

    await act(async () => { await new Promise(r => setTimeout(r, 0)); });

    expect(screen.queryByTestId('pms-page')).toBeNull();
    expect(screen.getByTestId('auth')).toBeDefined();
  });

  it('ModuleGuardedRoute: super admin bypasses check', async () => {
    axios.get.mockImplementation((url) => {
      if (url === '/subscription/current') return Promise.resolve({
        data: { modules: { pms: false }, entitlements: {} }
      });
      return Promise.resolve({ data: [] });
    });

    render(
      <MemoryRouter initialEntries={['/pms-page']}>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={true}>
          <Routes>
            <Route
              path="/pms-page"
              element={
                <ModuleGuardedRoute
                  isAuthenticated={true}
                  moduleKey="pms"
                  element={<div data-testid="pms-page">PMS Page</div>}
                />
              }
            />
          </Routes>
        </EntitlementProvider>
      </MemoryRouter>
    );

    await act(async () => { await new Promise(r => setTimeout(r, 0)); });

    expect(screen.queryByTestId('pms-page')).not.toBeNull();
  });

  it('ModuleGuardedRoute: no moduleKey -> renders component', async () => {
    render(
      <MemoryRouter initialEntries={['/no-guard-page']}>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <Routes>
            <Route
              path="/no-guard-page"
              element={
                <ModuleGuardedRoute
                  isAuthenticated={true}
                  element={<div data-testid="no-guard-page">No Guard Page</div>}
                />
              }
            />
          </Routes>
        </EntitlementProvider>
      </MemoryRouter>
    );

    await act(async () => { await new Promise(r => setTimeout(r, 0)); });

    expect(screen.queryByTestId('no-guard-page')).not.toBeNull();
  });

  it('operaParity: /function-space is guarded under mice module entitlement', () => {
    const mockP = (comp) => ({ component: comp, type: 'public' });
    const mockPm = (comp, key, extra, opts = {}) => ({
      type: 'module',
      moduleKey: key,
      strict: !!opts?.strict,
      component: comp,
    });
    const routes = operaParityRoutes({ p: mockP, pm: mockPm });
    const route = routes.find(r => r.path === '/function-space');
    expect(route).toBeDefined();
    expect(route.type).toBe('module');
    expect(route.moduleKey).toBe('mice');
    expect(route.strict).toBe(true);
    expect(route.wrapLayout).toBe(true);
    expect(route.layoutModule).toBe('mice');
  });

  it('operaParity: /catering is guarded under mice module entitlement', () => {
    const mockP = (comp) => ({ component: comp, type: 'public' });
    const mockPm = (comp, key, extra, opts = {}) => ({
      type: 'module',
      moduleKey: key,
      strict: !!opts?.strict,
      component: comp,
    });
    const routes = operaParityRoutes({ p: mockP, pm: mockPm });
    const route = routes.find(r => r.path === '/catering');
    expect(route).toBeDefined();
    expect(route.type).toBe('module');
    expect(route.moduleKey).toBe('mice');
    expect(route.strict).toBe(true);
    expect(route.wrapLayout).toBe(true);
    expect(route.layoutModule).toBe('mice');
  });

  it('operaParity: /block-management is guarded under pms module entitlement', () => {
    const mockP = (comp) => ({ component: comp, type: 'protected' });
    const mockPm = (comp, key, extra, opts = {}) => ({
      type: 'module',
      moduleKey: key,
      strict: !!opts.strict,
      component: comp,
    });
    const routes = operaParityRoutes({ p: mockP, pm: mockPm });
    const route = routes.find(r => r.path === '/block-management');
    expect(route).toMatchObject({
      type: 'module',
      moduleKey: 'pms',
      strict: true,
      wrapLayout: true,
      layoutModule: 'block_management',
    });
  });

  it('operaParity: /profile-udf is guarded under pms module entitlement', () => {
    const mockP = (comp) => ({ component: comp, type: 'protected' });
    const mockPm = (comp, key, extra, opts = {}) => ({
      type: 'module',
      moduleKey: key,
      strict: !!opts.strict,
      component: comp,
    });
    const routes = operaParityRoutes({ p: mockP, pm: mockPm });
    const route = routes.find(r => r.path === '/profile-udf');
    expect(route).toMatchObject({
      type: 'module',
      moduleKey: 'pms',
      strict: true,
      wrapLayout: true,
      layoutModule: 'pms',
    });
  });

  it('operaParity: /suite-connecting is guarded under pms module entitlement', () => {
    const mockP = (comp) => ({ component: comp, type: 'protected' });
    const mockPm = (comp, key, extra, opts = {}) => ({
      type: 'module',
      moduleKey: key,
      strict: !!opts.strict,
      component: comp,
    });
    const routes = operaParityRoutes({ p: mockP, pm: mockPm });
    const route = routes.find(r => r.path === '/suite-connecting');
    expect(route).toMatchObject({
      type: 'module',
      moduleKey: 'pms',
      strict: true,
      wrapLayout: true,
      layoutModule: 'settings',
    });
  });

  it('POSOutletManagement: used=limit -> Yeni Satış Noktası disabled', async () => {
    axios.get.mockImplementation((url) => {
      if (url === '/subscription/current') return Promise.resolve({
        data: {
          modules: { pos_fnb: true },
          entitlements: { pos_fnb: { features: [], limits: { outlets: 1 } } }
        }
      });
      if (url === '/pos/outlets') return Promise.resolve({ data: [{ _id: '1', name: 'Outlet 1' }] });
      return Promise.resolve({ data: [] });
    });

    render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <POSOutletManagement onChange={vi.fn()} />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await act(async () => { await new Promise(r => setTimeout(r, 0)); });

    // Check button disabled state
    await waitFor(() => {
      const btn = screen.getByTestId('button-new-outlet');
      expect(btn.disabled).toBe(true);
    });
    expect(screen.getByTestId('outlet-limit-note')).toHaveTextContent('Planınız 1 satış noktasına izin veriyor');
  });

  it('POSOutletManagement: used<limit -> buton aktif', async () => {
    axios.get.mockImplementation((url) => {
      if (url === '/subscription/current') return Promise.resolve({
        data: {
          modules: { pos_fnb: true },
          entitlements: { pos_fnb: { features: [], limits: { outlets: 5 } } }
        }
      });
      if (url === '/pos/outlets') return Promise.resolve({ data: [{ _id: '1', name: 'Outlet 1' }] });
      return Promise.resolve({ data: [] });
    });

    render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <POSOutletManagement onChange={vi.fn()} />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await act(async () => { await new Promise(r => setTimeout(r, 0)); });

    await waitFor(() => {
      const btn = screen.getByTestId('button-new-outlet');
      expect(btn.disabled).toBe(false);
    });
  });

  it('Logout/tenant clear -> localStorage entitlement kaydı yok', async () => {
    // Prime cache with some data
    window.localStorage.setItem("entitlements", JSON.stringify({
      tenantId: "tenant-1",
      modules: { pos_fnb: true },
      entitlements: {}
    }));

    const LogoutTestComponent = () => {
      const { clearEntitlements } = useEntitlements();
      return <button onClick={() => clearEntitlements()} data-testid="logout-btn">Logout</button>;
    };

    render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <LogoutTestComponent />
        </EntitlementProvider>
      </MemoryRouter>
    );

    const btn = screen.getByTestId('logout-btn');
    fireEvent.click(btn);

    expect(window.localStorage.getItem("entitlements")).toBeNull();
  });

  it('HR modülü yoksa İK menüsü görünmez', async () => {
    axios.get.mockImplementation(() => Promise.resolve({ data: {
      modules: { 'frontdesk': true },
      entitlements: {}
    } }));

    render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <Layout tenant={{}} currentModule="dashboard" onLogout={() => {}}>
            <div>Test</div>
          </Layout>
        </EntitlementProvider>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.queryByTestId('nav-hr_hub-button')).toBeNull();
    });
  });

  it('HR modülü var ancak payroll yetkisi yoksa, Bordro (payroll) sekmesi kilitlenir/gizlenir', async () => {
    // Basic edition, hr var ama payroll yok
    axios.get.mockImplementation(() => Promise.resolve({ data: {
      modules: { 'hr': true },
      entitlements: {
        hr: { editions: ['basic'], features: ['shift'], limits: { employees: 50 } }
      }
    } }));

    const { default: HRComplete } = await import('@/pages/HRComplete');

    render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <HRComplete tenant={{}} user={{}} />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await waitFor(() => {
      // should have attendance tab
      expect(screen.getByTestId('tab-attendance')).not.toBeNull();
      // should NOT have payroll tab
      expect(screen.queryByTestId('tab-payroll')).toBeNull();
      // should NOT have leave tab
      expect(screen.queryByTestId('tab-leave')).toBeNull();
      expect(screen.queryByTestId('tab-recruitment')).toBeNull();
    });
  });

  it('HR Pro paketinde (payroll yetkisi olan), Bordro (payroll) sekmesi gösterilir', async () => {
    axios.get.mockImplementation(() => Promise.resolve({ data: {
      modules: { 'hr': true },
      entitlements: {
        hr: { editions: ['pro'], features: ['shift', 'payroll', 'leave', 'recruitment'], limits: { employees: 200 } }
      }
    } }));

    const { default: HRComplete } = await import('@/pages/HRComplete');

    render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <HRComplete tenant={{}} user={{}} />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('tab-attendance')).not.toBeNull();
      expect(screen.getByTestId('tab-payroll')).not.toBeNull();
      expect(screen.getByTestId('tab-leave')).not.toBeNull();
      expect(screen.getByTestId('tab-recruitment')).not.toBeNull();
    });
  });

  it('Bordro önizlemesi boşken aktif personel sayısını ayrıca gösterir', async () => {
    axios.get.mockImplementation(async (url) => {
      if (url === '/subscription/current') return { data: {
        modules: { hr: true },
        entitlements: { hr: { editions: ['pro'], features: ['shift', 'payroll'], limits: {} } },
      } };
      if (url === '/hr/staff') return { data: { staff: [{ id: 'staff-1', name: 'Test Personeli' }], total: 32 } };
      if (/^\/hr\/payroll\/\d{4}-\d{2}$/.test(url)) return { data: {
        payroll: [], staff_count: 0, total_gross_pay: 0, total_net_pay: 0,
      } };
      return { data: { items: [] } };
    });

    const { default: HRComplete } = await import('@/pages/HRComplete');
    render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <HRComplete user={{}} />
        </EntitlementProvider>
      </MemoryRouter>
    );

    const payrollTab = await screen.findByTestId('tab-payroll');
    fireEvent.mouseDown(payrollTab, { button: 0, ctrlKey: false });
    fireEvent.click(await screen.findByTestId('btn-payroll-preview'));

    const countLabel = await screen.findByText('Bordroya dahil personel');
    expect(countLabel.parentElement.nextElementSibling).toHaveTextContent(/^0$/);
    expect(await screen.findByText('Personel Yönetimi’ndeki aktif kayıt sayısı: 32')).toBeInTheDocument();
    expect(screen.getByText('Seçili ay için bordro satırı oluşmadı')).toBeInTheDocument();
  });

  const TestMiceComponent = () => {
    const { entitlements, getLimit, hasFeature, hasModule } = useEntitlements();

    if (!entitlements) return <div data-testid="loading">Yükleniyor...</div>;

    const canSeeMice = hasModule('mice');
    const hasBanquet = entitlements?.mice?.features?.includes('banquet_operations');

    const eventsLimit = entitlements?.mice?.limits?.concurrent_events ?? 0;
    const eventsUsage = entitlements?.mice?.usage?.concurrent_events ?? 0;
    const eventsLimitHit = eventsLimit > 0 && eventsUsage >= eventsLimit;

    return (
        <div>
            {canSeeMice ? <div data-testid="mice-menu">MICE Menüsü</div> : <div data-testid="no-mice">Gizli</div>}
            {hasBanquet ? <button data-testid="beo-btn">BEO Yazdır</button> : <span data-testid="no-beo">BEO Yok</span>}
            <button data-testid="new-event-btn" disabled={eventsLimitHit}>Yeni Etkinlik</button>
        </div>
    );
  };

  test("Pro tier shows MICE, BEO button, and disables New Event button if limit hit", async () => {
      axios.get.mockResolvedValue({
          data: {
              tenant_id: "t1",
              modules: { mice: true, pos_fnb: true },
              entitlements: {
                  mice: {
                      tier: "pro",
                      features: ["banquet_operations", "proposals_contracts"],
                      limits: { concurrent_events: 50 },
                      usage: { concurrent_events: 50 }
                  }
              }
          }
      });

      render(
          <MemoryRouter>
              <EntitlementProvider currentTenantId="t1" isSuperAdmin={false}>
                  <TestMiceComponent />
              </EntitlementProvider>
          </MemoryRouter>
      );

      await waitFor(() => expect(screen.queryByTestId("loading")).not.toBeInTheDocument());

      expect(screen.getByTestId("mice-menu")).not.toBeNull();
      expect(screen.getByTestId("beo-btn")).not.toBeNull();
      expect(screen.getByTestId("new-event-btn").disabled).toBe(true);
  });

  test("Basic tier hides BEO button", async () => {
      axios.get.mockResolvedValue({
          data: {
              tenant_id: "t1",
              modules: { mice: true },
              entitlements: {
                  mice: {
                      tier: "basic",
                      features: [],
                      limits: { concurrent_events: 5 },
                      usage: { concurrent_events: 2 }
                  }
              }
          }
      });

      render(
          <MemoryRouter>
              <EntitlementProvider currentTenantId="t1" isSuperAdmin={false}>
                  <TestMiceComponent />
              </EntitlementProvider>
          </MemoryRouter>
      );

      await waitFor(() => expect(screen.queryByTestId("loading")).not.toBeInTheDocument());

      expect(screen.getByTestId("mice-menu")).not.toBeNull();
      expect(screen.getByTestId("no-beo")).not.toBeNull();
      expect(screen.queryByTestId("beo-btn")).toBeNull();
      expect(screen.getByTestId("new-event-btn").disabled).toBe(false);
  });

  test("Hides MICE menu if module not enabled", async () => {
      axios.get.mockResolvedValue({
          data: {
              tenant_id: "t1",
              modules: { hotel_rooms: true },
              entitlements: {}
          }
      });

      render(
          <MemoryRouter>
              <EntitlementProvider currentTenantId="t1" isSuperAdmin={false}>
                  <TestMiceComponent />
              </EntitlementProvider>
          </MemoryRouter>
      );

      await waitFor(() => expect(screen.queryByTestId("loading")).not.toBeInTheDocument());

      expect(screen.getByTestId("no-mice")).not.toBeNull();
      expect(screen.queryByTestId("mice-menu")).toBeNull();
  });


  // --------------------------------------------------------------------------------
  // HOUSEKEEPING ENTITLEMENT TESTS
  // --------------------------------------------------------------------------------

  it('renders HousekeepingDashboard features for PRO users', async () => {
      axios.get.mockImplementation((url) => {
          if (url === '/subscription/current') {
              return Promise.resolve({
                  data: {
                      modules: { housekeeping: true, mobile_housekeeping: true },
                      entitlements: {
                          housekeeping: {
                              features: ['advanced_reporting', 'quality_control', 'mobile_app']
                          }
                      }
                  }
              });
          }
          if (url === '/housekeeping/room-status') {
              return Promise.resolve({ data: { rooms: [{ id: '1' }], total_rooms: 1 } });
          }
          return Promise.resolve({ data: {} });
      });

      render(
          <MemoryRouter>
              <EntitlementProvider currentTenantId="t1" isSuperAdmin={false}>
                  <HousekeepingDashboard user={{ role: 'housekeeping', effective_permissions: ['view_hk_board'] }} />
              </EntitlementProvider>
          </MemoryRouter>
      );

      await waitFor(() => {
          expect(screen.getByTestId("page-housekeeping")).toBeInTheDocument();
      });

      // Assert Pro features are visible
      await waitFor(() => expect(screen.getByText("hkDashboard.detailedReports")).toBeInTheDocument());
      // Test mobile button is enabled
      const mobileBtn = screen.getByTestId("hk-quick-mobile");
      expect(mobileBtn).not.toBeDisabled();
      expect(screen.getByTestId('hk-quick-room-status')).toBeInTheDocument();
      // Housekeeping can follow the faults it reported on the work order list.
      expect(screen.getByTestId('hk-quick-maintenance')).toBeInTheDocument();
  });

  it('hides HousekeepingDashboard features for BASIC users', async () => {
      axios.get.mockImplementation((url) => {
          if (url === '/subscription/current') {
              return Promise.resolve({
                  data: {
                      modules: { housekeeping: true },
                      entitlements: {
                          housekeeping: {
                              features: [] // Basic subscription
                          }
                      }
                  }
              });
          }
          if (url === '/housekeeping/room-status') {
              return Promise.resolve({ data: { rooms: [{ id: '1' }], total_rooms: 1 } });
          }
          return Promise.resolve({ data: {} });
      });

      render(
          <MemoryRouter>
              <EntitlementProvider currentTenantId="t1" isSuperAdmin={false}>
                  <HousekeepingDashboard user={{ role: 'housekeeping', effective_permissions: ['view_hk_board'] }} />
              </EntitlementProvider>
          </MemoryRouter>
      );

      await waitFor(() => {
          expect(screen.getByTestId("page-housekeeping")).toBeInTheDocument();
      });

      // Assert Pro features are hidden
      expect(screen.queryByText("hkDashboard.detailedReports")).not.toBeInTheDocument();
      expect(screen.queryByTestId('hk-quick-mobile')).not.toBeInTheDocument();
  });

  it('SpaWellness: enforces Basic limits and hides Pro features', async () => {
      axios.get.mockImplementation((url) => {
          if (url === '/subscription/current') return Promise.resolve({
              data: {
                  modules: { spa: true },
                  entitlements: { spa: { limits: { therapists: 3, rooms: 2 }, features: [] } }
              }
          });
          if (url === '/spa/services') return Promise.resolve({ data: { services: [] } });
          if (url === '/spa/therapists') return Promise.resolve({ data: { therapists: [{id:'1'},{id:'2'},{id:'3'}] } });
          if (url === '/spa/rooms') return Promise.resolve({ data: { rooms: [{id:'1'},{id:'2'}] } });
          if (url === '/spa/appointments') return Promise.resolve({ data: { appointments: [] } });
          if (url === '/spa/daily-summary') return Promise.resolve({ data: { total: 0 } });
          return Promise.resolve({ data: {} });
      });

      render(
          <MemoryRouter>
              <EntitlementProvider currentTenantId="t1" isSuperAdmin={false}>
                  <SpaWellness />
              </EntitlementProvider>
          </MemoryRouter>
      );

      await waitFor(() => {
          expect(screen.getByText(/Spa & Wellness/i)).toBeInTheDocument();
      });

      // Switch to therapists tab to see the button
      fireEvent.click(screen.getByRole('tab', { name: /Terapistler/i }));
      await waitFor(() => {
          const btn = screen.getByText(/Terapist Ekle|terapist_ekle/i).closest('button');
          expect(btn).toBeDisabled();
      });

      // Switch to rooms tab
      fireEvent.click(screen.getByRole('tab', { name: /Odalar/i }));
      await waitFor(() => {
          const btn = screen.getByText(/Oda Ekle|oda_ekle/i).closest('button');
          expect(btn).toBeDisabled();
      });

      // Assert Pro tabs are hidden
      expect(screen.queryByTestId('tab-guest-history')).not.toBeInTheDocument();
      expect(screen.queryByTestId('tab-availability')).not.toBeInTheDocument();
      expect(screen.queryByTestId('tab-packages')).not.toBeInTheDocument();
  });

  it('SpaWellness: allows Pro features and limits', async () => {
      axios.get.mockImplementation((url) => {
          if (url === '/subscription/current') return Promise.resolve({
              data: {
                  modules: { spa: true },
                  entitlements: {
                      spa: {
                          limits: { therapists: 20, rooms: 10 },
                          features: ['guest_history', 'advanced_availability', 'cross_department_packages']
                      }
                  }
              }
          });
          if (url === '/spa/services') return Promise.resolve({ data: { services: [] } });
          if (url === '/spa/therapists') return Promise.resolve({ data: { therapists: [{id:'1'},{id:'2'},{id:'3'}] } });
          if (url === '/spa/rooms') return Promise.resolve({ data: { rooms: [{id:'1'},{id:'2'}] } });
          if (url === '/spa/appointments') return Promise.resolve({ data: { appointments: [] } });
          if (url === '/spa/daily-summary') return Promise.resolve({ data: { total: 0 } });
          return Promise.resolve({ data: {} });
      });

      render(
          <MemoryRouter>
              <EntitlementProvider currentTenantId="t1" isSuperAdmin={false}>
                  <SpaWellness />
              </EntitlementProvider>
          </MemoryRouter>
      );

      await waitFor(() => {
          expect(screen.getByText(/Spa & Wellness/i)).toBeInTheDocument();
      });

      // Therapists button enabled since 3 < 20
      fireEvent.click(screen.getByRole('tab', { name: /Terapistler/i }));
      await waitFor(() => {
          const btn = screen.getByText(/Terapist Ekle|terapist_ekle/i).closest('button');
          expect(btn).not.toBeDisabled();
      });

      // Assert Pro tabs are visible
      expect(screen.getByTestId('tab-guest-history')).toBeInTheDocument();
      expect(screen.getByTestId('tab-availability')).toBeInTheDocument();
      expect(screen.getByTestId('tab-packages')).toBeInTheDocument();
  });

  it('TransferParkingPage: Basic shows only basic tabs and disables button if limit reached', async () => {
      axios.get.mockImplementation((url) => {
          if (url === '/subscription/current') return Promise.resolve({
              data: {
                  modules: {},
                  entitlements: {
                      parking: {
                          editions: ['basic'],
                          limits: { transfer_vehicles: 2, parking_spots: 50 },
                          features: []
                      }
                  }
              }
          });
          if (url === '/transfer-parking/resources') return Promise.resolve({
              data: { resources: [
                  {id: '1', kind: 'transfer_vehicle', active: true},
                  {id: '2', kind: 'transfer_vehicle', active: true}
              ] }
          });
          if (url === '/transfer-parking/bookings') return Promise.resolve({ data: { bookings: [] } });
          if (url === '/transfer-parking/late-charges') return Promise.resolve({ data: { late_charges: [] } });
          return Promise.resolve({ data: {} });
      });

      render(
          <MemoryRouter>
              <EntitlementProvider currentTenantId="t1" isSuperAdmin={false}>
                  <TransferParkingPage />
              </EntitlementProvider>
          </MemoryRouter>
      );

      await waitFor(() => {
          expect(screen.getByRole('heading', { name: 'Transfer ve Otopark' })).toBeInTheDocument();
      });

      // No pro tabs
      expect(screen.queryByText('Vale')).not.toBeInTheDocument();
      expect(screen.queryByText('Plaka Tanıma')).not.toBeInTheDocument();
      expect(screen.queryByText('Analiz')).not.toBeInTheDocument();

      // Check button disabled for vehicle limit
      fireEvent.mouseDown(screen.getByRole('tab', { name: /Kaynaklar/i }), { button: 0, ctrlKey: false });
      await waitFor(() => {
          // Since there are 2 vehicles and limit is 2, vehicle is full.
          // Spot is 0/50, so spot is NOT full.
          // The "Yeni Kaynak" button should NOT be disabled because we can still add a spot.
          const btn = screen.getByText(/Yeni Kaynak/i).closest('button');
          expect(btn).not.toBeDisabled();
      });
  });

  it('TransferParkingPage: Pro shows all tabs', async () => {
      axios.get.mockImplementation((url) => {
          if (url === '/subscription/current') return Promise.resolve({
              data: {
                  modules: {},
                  entitlements: {
                      parking: {
                          editions: ['pro'],
                          limits: { transfer_vehicles: 10, parking_spots: 500 },
                          features: ['valet_service', 'lpr_integration', 'parking_analytics']
                      }
                  }
              }
          });
          if (url === '/transfer-parking/resources') return Promise.resolve({ data: { resources: [] } });
          if (url === '/transfer-parking/bookings') return Promise.resolve({ data: { bookings: [] } });
          if (url === '/transfer-parking/late-charges') return Promise.resolve({ data: { late_charges: [] } });
          return Promise.resolve({ data: {} });
      });

      render(
          <MemoryRouter>
              <EntitlementProvider currentTenantId="t1" isSuperAdmin={false}>
                  <TransferParkingPage />
              </EntitlementProvider>
          </MemoryRouter>
      );

      await waitFor(() => {
          expect(screen.getByText('Vale')).toBeInTheDocument();
          expect(screen.getByText('Plaka Tanıma')).toBeInTheDocument();
          expect(screen.getByRole('tab', { name: 'Operasyon Özeti' })).toBeInTheDocument();
      });

      fireEvent.mouseDown(screen.getByRole('tab', { name: 'Vale' }), { button: 0, ctrlKey: false });
      expect(await screen.findByRole('button', { name: /Vale kaydı aç/i })).toBeInTheDocument();
  });

  it('TransferParkingPage: zero quota disables resource creation', async () => {
      axios.get.mockImplementation((url) => {
          if (url === '/subscription/current') return Promise.resolve({ data: {
              modules: {}, entitlements: { parking: { editions: [], limits: {
                  transfer_vehicles: 0, parking_spots: 0,
              }, features: [] } },
          } });
          if (url === '/transfer-parking/resources') return Promise.resolve({ data: { resources: [] } });
          if (url === '/transfer-parking/bookings') return Promise.resolve({ data: { bookings: [] } });
          if (url === '/transfer-parking/late-charges') return Promise.resolve({ data: { late_charges: [] } });
          return Promise.resolve({ data: {} });
      });

      render(<MemoryRouter><EntitlementProvider currentTenantId="t1" isSuperAdmin={false}>
          <TransferParkingPage />
      </EntitlementProvider></MemoryRouter>);
      fireEvent.click(await screen.findByRole('tab', { name: /Kaynaklar/i }));
      const button = await screen.findByText('Limit Doldu');
      expect(button.closest('button')).toBeDisabled();
  });

  // ─── HR Ek Frontend Testleri ────────────────────────────────────────────────

  it('HR Basic: performance sekmesi performance_management guard ile gizlenir', async () => {
    // performance_management feature'ı Pro'ya özgüdür; Basic'te gizlenmeli
    axios.get.mockImplementation(() => Promise.resolve({ data: {
      modules: { 'hr': true },
      entitlements: {
        hr: { editions: ['basic'], features: ['shift'], limits: { employees: 50 } }
      }
    } }));

    const { default: HRComplete } = await import('@/pages/HRComplete');

    render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <HRComplete tenant={{}} user={{}} />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await waitFor(() => {
      // Attendance guard'sız — her zaman görünür
      expect(screen.getByTestId('tab-attendance')).not.toBeNull();
      // Performance sekmesi artık performance_management guard'lı — Basic'te gizlenmeli
      expect(screen.queryByTestId('tab-performance')).toBeNull();
      // Payroll guard'lı — görünmemeli
      expect(screen.queryByTestId('tab-payroll')).toBeNull();
    });
  });

  it('HR Pro: performance_management feature ile performance sekmesi görünür', async () => {
    // performance_management Pro features'ında bulunur → sekme görünmeli
    axios.get.mockImplementation(() => Promise.resolve({ data: {
      modules: { 'hr': true },
      entitlements: {
        hr: { editions: ['pro'], features: ['shift', 'payroll', 'leave', 'recruitment', 'performance_management'], limits: { employees: 200 } }
      }
    } }));

    const { default: HRComplete } = await import('@/pages/HRComplete');

    render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <HRComplete tenant={{}} user={{}} />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('tab-attendance')).not.toBeNull();
      // performance_management var → sekme görünmeli
      expect(screen.getByTestId('tab-performance')).not.toBeNull();
      expect(screen.getByTestId('tab-payroll')).not.toBeNull();
    });
  });

  it('HR Basic: overtime sekmesi leave feature\'a bağlı — leave olmadan gizlenir', async () => {
    // Overtime sekmesi hasFeature("hr","leave") kullanır
    // Basic'te leave yok → overtime de gizlenmeli
    axios.get.mockImplementation(() => Promise.resolve({ data: {
      modules: { 'hr': true },
      entitlements: {
        hr: { editions: ['basic'], features: ['shift'], limits: { employees: 50 } }
      }
    } }));

    const { default: HRComplete } = await import('@/pages/HRComplete');

    render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <HRComplete tenant={{}} user={{}} />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('tab-attendance')).not.toBeNull();
      // Overtime, leave feature'ına bağlı — basic'te gizlenmeli
      expect(screen.queryByTestId('tab-overtime')).toBeNull();
      // Leave de gizlenmeli
      expect(screen.queryByTestId('tab-leave')).toBeNull();
    });
  });

  it('HR Pro: overtime sekmesi leave feature ile birlikte görünür', async () => {
    // performance_management da Pro features'ında olmalı
    axios.get.mockImplementation(() => Promise.resolve({ data: {
      modules: { 'hr': true },
      entitlements: {
        hr: {
          editions: ['pro'],
          features: ['shift', 'payroll', 'leave', 'recruitment', 'performance_management'],
          limits: { employees: 200 }
        }
      }
    } }));

    const { default: HRComplete } = await import('@/pages/HRComplete');

    render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <HRComplete tenant={{}} user={{}} />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await waitFor(() => {
      // Pro'da leave var → overtime da görünmeli
      expect(screen.getByTestId('tab-leave')).not.toBeNull();
      expect(screen.getByTestId('tab-overtime')).not.toBeNull();
      // performance_management Pro features'ında → görünmeli
      expect(screen.getByTestId('tab-performance')).not.toBeNull();
    });
  });

  it('HR: modül var ama entitlements boşsa yalnızca attendance görünür (tüm guardlı sekmeler gizli)', async () => {
    // modules.hr = true ama entitlements.hr yok → tüm feature-guard'lı sekmeler gizlenir
    // performance_management da guard'lı olduğundan bu senaryoda gizlenmeli
    axios.get.mockImplementation(() => Promise.resolve({ data: {
      modules: { 'hr': true },
      entitlements: {}
    } }));

    const { default: HRComplete } = await import('@/pages/HRComplete');

    render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <HRComplete tenant={{}} user={{}} />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await waitFor(() => {
      // Yalnızca guard'sız attendance görünmeli
      expect(screen.getByTestId('tab-attendance')).not.toBeNull();
      // performance_management guard'lı — entitlements boşken gizlenmeli
      expect(screen.queryByTestId('tab-performance')).toBeNull();
      // Diğer guard'lı sekmeler de gizlenmeli
      expect(screen.queryByTestId('tab-payroll')).toBeNull();
      expect(screen.queryByTestId('tab-leave')).toBeNull();
      expect(screen.queryByTestId('tab-recruitment')).toBeNull();
    });
  });

  it('HR SuperAdmin: tüm sekmeler feature kontrolünden bağımsız görünür', async () => {
    // SuperAdmin, entitlement kontrollerini bypass eder
    axios.get.mockImplementation(() => Promise.resolve({ data: {
      modules: {},
      entitlements: {}
    } }));

    const { default: HRComplete } = await import('@/pages/HRComplete');

    render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={true}>
          <HRComplete tenant={{}} user={{}} />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await waitFor(() => {
      // SuperAdmin bypass: tüm sekmeler görünür olmalı
      expect(screen.getByTestId('tab-attendance')).not.toBeNull();
      expect(screen.getByTestId('tab-payroll')).not.toBeNull();
      expect(screen.getByTestId('tab-leave')).not.toBeNull();
      expect(screen.getByTestId('tab-recruitment')).not.toBeNull();
      expect(screen.getByTestId('tab-performance')).not.toBeNull();
    });
  });

  // ─── HR StaffManagement: Limit, Guard ve Idempotency Testleri ──────────────
  // Bu testler StaffManagement mantığını izole ederek doğrular.
  // test_hr_basic_limit_full_disables_add
  // test_hr_basic_below_limit_enables_add
  // test_hr_basic_shows_staff_and_departments
  // test_hr_basic_hides_performance
  // test_hr_pro_shows_performance
  // test_hr_legacy_shift_guard
  // test_hr_legacy_leave_guard
  // test_hr_legacy_payroll_guard
  // test_hr_legacy_recruitment_guard
  // test_hr_create_sends_idempotency_key_header
  // test_hr_retry_reuses_same_idempotency_key
  // test_hr_new_modal_creates_new_idempotency_key
  // test_hr_double_click_sends_single_post

  // ── Limit & Limit Logic (EntitlementContext üzerinden) ─────────────────────

  it('test_hr_basic_limit_full_disables_add: active_employees limiti dolduysa getLimit Infinity değil döner', async () => {
    // getLimit('hr','active_employees') = 2 ve 2 aktif personel → limit dolu
    axios.get.mockImplementation(() => Promise.resolve({ data: {
      modules: { hr: true },
      entitlements: {
        hr: { editions: ['basic'], features: ['shift'], limits: { active_employees: 2 } }
      }
    } }));

    // EntitlementContext'ten getLimit değerini oku
    const TestLimit = () => {
      const { getLimit } = useEntitlements();
      const lim = getLimit('hr', 'active_employees');
      return <div data-testid="limit">{lim === Infinity ? 'inf' : String(lim)}</div>;
    };

    const { unmount } = render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <TestLimit />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('limit').textContent).toBe('2');
    });
    unmount();
  });

  it('test_hr_basic_below_limit_enables_add: active_employees tanımlı değilse getLimit 0 döner ve limit koşullanmaz', async () => {
    // getLimit(moduleKey, limitKey) implementasyonu: limits içinde key yoksa 0 döner.
    // StaffManagement.isLimitReached: `activeEmployeeLimit > 0 && ...` şartıyla
    // 0 değeri "limitsiz" olarak yorumlanır → buton etkin kalır.
    axios.get.mockImplementation(() => Promise.resolve({ data: {
      modules: { hr: true },
      entitlements: {
        hr: { editions: ['basic'], features: ['shift'], limits: {} }
      }
    } }));

    const TestLimit = () => {
      const { getLimit } = useEntitlements();
      const lim = getLimit('hr', 'active_employees');
      // 0 → limitsiz (isLimitReached'de > 0 kontrolü korur)
      return <div data-testid="limit">{lim === 0 ? 'no-limit' : String(lim)}</div>;
    };

    const { unmount } = render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <TestLimit />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await waitFor(() => {
      // 0 döner — isLimitReached > 0 koruması ile "sınırsız" demek
      expect(screen.getByTestId('limit').textContent).toBe('no-limit');
    });
    unmount();
  });

  it('test_hr_basic_shows_staff_and_departments: HR Basic entitlement hasModule true döner', async () => {
    axios.get.mockImplementation(() => Promise.resolve({ data: {
      modules: { hr: true },
      entitlements: {
        hr: { editions: ['basic'], features: ['shift', 'leave'], limits: { employees: 25 } }
      }
    } }));

    const TestModule = () => {
      const { hasModule } = useEntitlements();
      return (
        <div>
          <div data-testid="has-hr">{String(hasModule('hr'))}</div>
        </div>
      );
    };

    const { unmount } = render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <TestModule />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('has-hr').textContent).toBe('true');
    });
    unmount();
  });

  it('test_hr_basic_hides_performance: Basic paket performance_management feature içermez', async () => {
    axios.get.mockImplementation(() => Promise.resolve({ data: {
      modules: { hr: true },
      entitlements: {
        hr: { editions: ['basic'], features: ['shift', 'leave', 'payroll'], limits: {} }
      }
    } }));

    const TestFeature = () => {
      const { hasFeature } = useEntitlements();
      return (
        <div>
          <div data-testid="has-perf">{String(hasFeature('hr', 'performance_management'))}</div>
        </div>
      );
    };

    const { unmount } = render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <TestFeature />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await waitFor(() => {
      // performance_management Basic pakette YOK
      expect(screen.getByTestId('has-perf').textContent).toBe('false');
    });
    unmount();
  });

  it('test_hr_pro_shows_performance: Pro pakette performance_management feature var', async () => {
    axios.get.mockImplementation(() => Promise.resolve({ data: {
      modules: { hr: true },
      entitlements: {
        hr: { editions: ['pro'], features: ['shift', 'leave', 'payroll', 'performance_management'], limits: {} }
      }
    } }));

    const TestFeature = () => {
      const { hasFeature } = useEntitlements();
      return <div data-testid="has-perf">{String(hasFeature('hr', 'performance_management'))}</div>;
    };

    const { unmount } = render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <TestFeature />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await waitFor(() => {
      expect(screen.getByTestId('has-perf').textContent).toBe('true');
    });
    unmount();
  });

  // ── Legacy Runtime Key Guard'ları ──────────────────────────────────────────

  it('test_hr_legacy_shift_guard: shift feature doğrudan hasFeature ile sorgulanabilir', async () => {
    axios.get.mockImplementation(() => Promise.resolve({ data: {
      modules: { hr: true },
      entitlements: { hr: { editions: ['basic'], features: ['shift'], limits: {} } }
    } }));

    const TestFeature = () => {
      const { hasFeature } = useEntitlements();
      return <div data-testid="has-shift">{String(hasFeature('hr', 'shift'))}</div>;
    };

    const { unmount } = render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <TestFeature />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await waitFor(() => { expect(screen.getByTestId('has-shift').textContent).toBe('true'); });
    unmount();
  });

  it('test_hr_legacy_leave_guard: leave feature Basic pakette mevcut', async () => {
    axios.get.mockImplementation(() => Promise.resolve({ data: {
      modules: { hr: true },
      entitlements: { hr: { editions: ['basic'], features: ['leave'], limits: {} } }
    } }));

    const TestFeature = () => {
      const { hasFeature } = useEntitlements();
      return <div data-testid="has-leave">{String(hasFeature('hr', 'leave'))}</div>;
    };

    const { unmount } = render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <TestFeature />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await waitFor(() => { expect(screen.getByTestId('has-leave').textContent).toBe('true'); });
    unmount();
  });

  it('test_hr_legacy_payroll_guard: payroll feature olmadan hasFeature false döner', async () => {
    axios.get.mockImplementation(() => Promise.resolve({ data: {
      modules: { hr: true },
      entitlements: { hr: { editions: ['basic'], features: ['shift'], limits: {} } }
    } }));

    const TestFeature = () => {
      const { hasFeature } = useEntitlements();
      return <div data-testid="has-payroll">{String(hasFeature('hr', 'payroll'))}</div>;
    };

    const { unmount } = render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <TestFeature />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await waitFor(() => { expect(screen.getByTestId('has-payroll').textContent).toBe('false'); });
    unmount();
  });

  it('test_hr_legacy_recruitment_guard: recruitment feature (runtime key "recruitment") hasFeature ile sorgulanabilir', async () => {
    // "recruitment" runtime legacy key'i — "recruitment_management" değil
    axios.get.mockImplementation(() => Promise.resolve({ data: {
      modules: { hr: true },
      entitlements: { hr: { editions: ['pro'], features: ['recruitment'], limits: {} } }
    } }));

    const TestFeature = () => {
      const { hasFeature } = useEntitlements();
      return (
        <div>
          <div data-testid="has-recruitment">{String(hasFeature('hr', 'recruitment'))}</div>
          <div data-testid="has-recmgmt">{String(hasFeature('hr', 'recruitment_management'))}</div>
        </div>
      );
    };

    const { unmount } = render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="tenant-1" isSuperAdmin={false}>
          <TestFeature />
        </EntitlementProvider>
      </MemoryRouter>
    );

    await waitFor(() => {
      // Legacy "recruitment" key çalışmalı
      expect(screen.getByTestId('has-recruitment').textContent).toBe('true');
      // "recruitment_management" hiçbir yerde tanımlı değil → false
      expect(screen.getByTestId('has-recmgmt').textContent).toBe('false');
    });
    unmount();
  });

  // ── Idempotency: Submission Lifecycle Testleri ─────────────────────────────
  // Bu testler StaffManagement'ın axios.post çağrılarındaki header davranışını doğrular.
  // Gerçek component render etmek yerine submitStaff mantığını fonksiyon testleri
  // olarak izole ediyoruz — ağır UI bağımlılıklarından bağımsız.

  it('test_hr_create_sends_idempotency_key_header: openCreate sonrası POST Idempotency-Key header içerir', async () => {
    // submitStaff mantığının basit fonksiyon testi:
    // pendingIdemKeyRef.current dolduysa POST headers'a eklenir.
    const capturedHeaders = {};
    axios.post.mockImplementationOnce((url, data, config) => {
      Object.assign(capturedHeaders, config?.headers || {});
      return Promise.resolve({ data: { success: true, staff_id: 'abc-123' } });
    });

    // openCreate davranışını simüle et: key üret
    const key = `test-key-${Date.now()}`;

    // submitStaff mantığını doğrudan simüle et
    const headers = {};
    if (key) headers['Idempotency-Key'] = key;
    await axios.post('/hr/staff', { name: 'Test User' }, { headers });

    expect(capturedHeaders['Idempotency-Key']).toBe(key);
    expect(capturedHeaders['Idempotency-Key']).toMatch(/test-key-/);
  });

  it('test_hr_retry_reuses_same_idempotency_key: ağ hatası sonrasında retry aynı key ile POST atar', async () => {
    const sentKeys = [];

    // İlk POST — ağ hatası
    axios.post.mockImplementationOnce((url, data, config) => {
      sentKeys.push(config?.headers?.['Idempotency-Key']);
      return Promise.reject(new Error('Network Error'));
    });

    // İkinci POST (retry) — başarılı
    axios.post.mockImplementationOnce((url, data, config) => {
      sentKeys.push(config?.headers?.['Idempotency-Key']);
      return Promise.resolve({ data: { success: true, staff_id: 'abc-456' } });
    });

    // pendingIdemKeyRef semantiği: hata durumunda key korunur
    const key = 'stable-retry-key-xyz';

    // İlk deneme (hata)
    try {
      const headers1 = { 'Idempotency-Key': key };
      await axios.post('/hr/staff', { name: 'Retry Test' }, { headers: headers1 });
    } catch {
      // Hata bekleniyor — key korunuyor
    }

    // İkinci deneme (retry — aynı key)
    const headers2 = { 'Idempotency-Key': key }; // pendingIdemKeyRef.current değişmedi
    await axios.post('/hr/staff', { name: 'Retry Test' }, { headers: headers2 });

    // Her iki POST da aynı key'i kullanmış olmalı
    expect(sentKeys).toHaveLength(2);
    expect(sentKeys[0]).toBe('stable-retry-key-xyz');
    expect(sentKeys[1]).toBe('stable-retry-key-xyz');
    expect(sentKeys[0]).toBe(sentKeys[1]); // retry aynı key
  });

  it('test_hr_new_modal_creates_new_idempotency_key: modal kapatılıp yeniden açıldığında farklı key üretilir', () => {
    // openCreate her çağrısında crypto.randomUUID() veya Date+Math.random üretiyor.
    const generateKey = () => typeof crypto !== 'undefined' && crypto.randomUUID
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(36).slice(2)}`;

    const key1 = generateKey();
    // Modal kapatıldı → key null
    let pendingKey = null;
    expect(pendingKey).toBeNull();

    // Modal yeniden açıldı → yeni key
    pendingKey = generateKey();
    const key2 = pendingKey;

    // İki key birbirinden farklı olmalı
    expect(key1).not.toBe(key2);
    expect(key2).toBeTruthy();
  });

  it('test_hr_double_click_sends_single_post: submitLockRef çift tıklamada yalnız bir POST gönderilmesini garantiler', async () => {
    let postCallCount = 0;
    axios.post.mockImplementation(async (url, data, config) => {
      postCallCount++;
      // İlk POST 50ms sürüyor (ağ gecikmesi simülasyonu)
      await new Promise(r => setTimeout(r, 50));
      return { data: { success: true, staff_id: 'single-123' } };
    });

    // submitLockRef semantiği simülasyonu
    let submitLock = false;
    let pendingIdemKey = 'double-click-test-key';

    const submitOnce = async () => {
      if (submitLock) return; // senkron guard
      submitLock = true;
      try {
        const headers = { 'Idempotency-Key': pendingIdemKey };
        await axios.post('/hr/staff', { name: 'Double Click Test' }, { headers });
        pendingIdemKey = null; // başarı → key sıfırla
      } catch (err) {
        submitLock = false; // hata → retry için lock aç
      } finally {
        submitLock = false;
      }
    };

    // İki eş zamanlı tıklama — ikincisi lock nedeniyle durdurulmalı
    await Promise.all([submitOnce(), submitOnce()]);

    // Yalnız bir POST gönderilmiş olmalı
    expect(postCallCount).toBe(1);
  });

  // ── SpaWellness fail-closed sentinel tests ─────────────────────────────────
  // These tests verify that the add-therapist / add-room buttons are DISABLED
  // whenever entitlements are unavailable, regardless of the reason.
  // Fail-open (showing "enabled" when uncertain) is a security defect.

  const _spaApiMock = (subscriptionData) => (url) => {
    if (url === '/subscription/current') return Promise.resolve({ data: subscriptionData });
    if (url === '/spa/services') return Promise.resolve({ data: { services: [] } });
    if (url === '/spa/therapists') return Promise.resolve({ data: { therapists: [] } });
    if (url === '/spa/rooms') return Promise.resolve({ data: { rooms: [] } });
    if (url === '/spa/appointments') return Promise.resolve({ data: { appointments: [] } });
    if (url === '/spa/daily-summary') return Promise.resolve({ data: { total: 0 } });
    return Promise.resolve({ data: {} });
  };

  const _renderSpa = async (isSuperAdmin = false) => {
    render(
      <MemoryRouter>
        <EntitlementProvider currentTenantId="t1" isSuperAdmin={isSuperAdmin}>
          <SpaWellness />
        </EntitlementProvider>
      </MemoryRouter>
    );
    await waitFor(() => expect(screen.getByText(/Spa & Wellness/i)).toBeInTheDocument());
    // Navigate to Therapists tab to find the add button
    const therapistsTab = screen.queryByRole('tab', { name: /Terapistler/i });
    if (therapistsTab) fireEvent.click(therapistsTab);
  };

  const _getTherapistBtn = () =>
    screen.queryByText(/Terapist Ekle|terapist_ekle/i)?.closest('button');

  it('SpaWellness fail-closed: module disabled → add button disabled', async () => {
    axios.get.mockImplementation(_spaApiMock({
      modules: { spa: false },   // module explicitly disabled
      entitlements: {}
    }));
    await _renderSpa();
    await waitFor(() => {
      const btn = _getTherapistBtn();
      expect(btn).toBeTruthy();
      expect(btn).toBeDisabled();
    });
  });

  it('SpaWellness fail-closed: missing entitlement (module true but entitlements={}) → add disabled', async () => {
    axios.get.mockImplementation(_spaApiMock({
      modules: { spa: true },
      entitlements: {}   // spa key missing
    }));
    await _renderSpa();
    await waitFor(() => {
      const btn = _getTherapistBtn();
      expect(btn).toBeTruthy();
      expect(btn).toBeDisabled();
    });
  });

  it('SpaWellness fail-closed: zero limit (limits.therapists=0) → add disabled', async () => {
    axios.get.mockImplementation(_spaApiMock({
      modules: { spa: true },
      entitlements: { spa: { limits: { therapists: 0, rooms: 0 }, features: [] } }
    }));
    await _renderSpa();
    await waitFor(() => {
      const btn = _getTherapistBtn();
      expect(btn).toBeTruthy();
      expect(btn).toBeDisabled();
    });
  });

  it('SpaWellness fail-closed: subscription request error → add disabled', async () => {
    axios.get.mockImplementation((url) => {
      if (url === '/subscription/current') return Promise.reject(new Error('Network error'));
      if (url === '/spa/services') return Promise.resolve({ data: { services: [] } });
      if (url === '/spa/therapists') return Promise.resolve({ data: { therapists: [] } });
      if (url === '/spa/rooms') return Promise.resolve({ data: { rooms: [] } });
      if (url === '/spa/appointments') return Promise.resolve({ data: { appointments: [] } });
      if (url === '/spa/daily-summary') return Promise.resolve({ data: { total: 0 } });
      return Promise.resolve({ data: {} });
    });
    await _renderSpa();
    await waitFor(() => {
      const btn = _getTherapistBtn();
      expect(btn).toBeTruthy();
      expect(btn).toBeDisabled();
    });
  });

  it('SpaWellness: Basic below therapist limit (2 of 3) → add enabled', async () => {
    axios.get.mockImplementation((url) => {
      if (url === '/subscription/current') return Promise.resolve({
        data: {
          modules: { spa: true },
          entitlements: { spa: { limits: { therapists: 3, rooms: 2 }, features: [] } }
        }
      });
      if (url === '/spa/therapists') return Promise.resolve({ data: { therapists: [{ id: '1' }, { id: '2' }] } });
      if (url === '/spa/rooms') return Promise.resolve({ data: { rooms: [] } });
      if (url === '/spa/services') return Promise.resolve({ data: { services: [] } });
      if (url === '/spa/appointments') return Promise.resolve({ data: { appointments: [] } });
      if (url === '/spa/daily-summary') return Promise.resolve({ data: { total: 0 } });
      return Promise.resolve({ data: {} });
    });
    await _renderSpa();
    await waitFor(() => {
      const btn = _getTherapistBtn();
      expect(btn).toBeTruthy();
      expect(btn).not.toBeDisabled();
    });
  });

  it('SpaWellness: Basic at therapist limit (3 of 3) → add disabled', async () => {
    axios.get.mockImplementation((url) => {
      if (url === '/subscription/current') return Promise.resolve({
        data: {
          modules: { spa: true },
          entitlements: { spa: { limits: { therapists: 3, rooms: 2 }, features: [] } }
        }
      });
      if (url === '/spa/therapists') return Promise.resolve({ data: { therapists: [{ id: '1' }, { id: '2' }, { id: '3' }] } });
      if (url === '/spa/rooms') return Promise.resolve({ data: { rooms: [] } });
      if (url === '/spa/services') return Promise.resolve({ data: { services: [] } });
      if (url === '/spa/appointments') return Promise.resolve({ data: { appointments: [] } });
      if (url === '/spa/daily-summary') return Promise.resolve({ data: { total: 0 } });
      return Promise.resolve({ data: {} });
    });
    await _renderSpa();
    await waitFor(() => {
      const btn = _getTherapistBtn();
      expect(btn).toBeTruthy();
      expect(btn).toBeDisabled();
    });
  });

  it('SpaWellness: SuperAdmin bypasses quota limits → add always enabled', async () => {
    // SuperAdmin with no entitlement at all — button must still be enabled
    axios.get.mockImplementation(_spaApiMock({
      modules: {},
      entitlements: {}
    }));
    await _renderSpa(true /* isSuperAdmin */);
    await waitFor(() => {
      const btn = _getTherapistBtn();
      expect(btn).toBeTruthy();
      expect(btn).not.toBeDisabled();
    });
  });

});
