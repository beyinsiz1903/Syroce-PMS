import turkish from '@/locales/tr.json';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import MaintenanceWorkOrders from '@/pages/MaintenanceWorkOrders';

const { get, patch, toast } = vi.hoisted(() => ({
  get: vi.fn(),
  patch: vi.fn(),
  toast: { error: vi.fn(), success: vi.fn() },
}));

vi.mock('axios', () => ({ default: { get, patch } }));
vi.mock('sonner', () => ({ toast }));
vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    i18n: { language: 'tr' },
    t: (key, options) => {
      const labels = turkish.maintenance.workOrderPage;
      const value = key.split('.').reduce((item, part) => item?.[part], labels) ?? options?.defaultValue ?? key;
      return Object.entries(options || {}).reduce((text, [name, replacement]) => text.replace(`{{${name}}}`, replacement), value);
    },
  }),
}));

afterEach(() => cleanup());

describe('MaintenanceWorkOrders status actions', () => {
  beforeEach(() => {
    get.mockReset();
    patch.mockReset();
    toast.error.mockReset();
    toast.success.mockReset();
    const list = {
      data: {
        // Status buttons are shown only to users who may manage work orders.
        can_manage: true,
        items: [{
          id: 'work-order-test',
          room_number: 'QT2ED0',
          issue_type: 'housekeeping_damage',
          description: 'TST maintenance',
          source: 'housekeeping',
          reported_by_role: 'super_admin',
          priority: 'normal',
          status: 'open',
        }],
      },
    };
    get.mockImplementation((url) => Promise.resolve(
      url === '/maintenance/assignees' ? { data: { items: [] } } : list,
    ));
  });

  it('sends Start using the query-parameter contract and verifies the durable update', async () => {
    patch.mockResolvedValue({ data: { updated: true } });
    render(<MaintenanceWorkOrders />);

    fireEvent.click(await screen.findByRole('button', { name: 'Başlat' }));

    await waitFor(() => expect(patch).toHaveBeenCalledWith(
      '/maintenance/work-orders/work-order-test',
      null,
      { params: { status: 'in_progress', expected_status: 'open' } },
    ));
    expect(toast.success).toHaveBeenCalledWith('İş emri başlatıldı');
  });

  it('does not report success when the backend did not modify the work order', async () => {
    patch.mockResolvedValue({ data: { updated: false } });
    render(<MaintenanceWorkOrders />);

    fireEvent.click(await screen.findByRole('button', { name: 'Tamamla' }));

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('İş emri durumu güncellenemedi'));
    expect(toast.success).not.toHaveBeenCalled();
  });
});
