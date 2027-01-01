import { lazy } from 'react';

const CashierWorkspace = lazy(() => import('@/pages/CashierWorkspace'));
const MyHrPage = lazy(() => import('@/pages/MyHrPage'));
const SupplyRequestsPage = lazy(() => import('@/pages/SupplyRequestsPage'));
const TasksWorkspace = lazy(() => import('@/pages/TasksWorkspace'));

export function moduleWorkspaceRoutes({ p }) {
  return [
    { path: '/app/cashier', ...p(CashierWorkspace), wrapLayout: false, moduleScopes: ['cashier'] },
    { path: '/app/tasks', ...p(TasksWorkspace), wrapLayout: false, moduleScopes: ['tasks'] },
    { path: '/app/izin-avans', ...p(MyHrPage), wrapLayout: true, layoutModule: 'my_hr', moduleScopes: [] },
    { path: '/app/malzeme-talebi', ...p(SupplyRequestsPage), wrapLayout: true, layoutModule: 'supply_requests', moduleScopes: [] },
  ];
}
