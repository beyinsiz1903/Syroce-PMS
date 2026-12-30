import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import turkish from '@/locales/tr.json';

const { axiosGet, axiosPost, toast } = vi.hoisted(() => ({
  axiosGet: vi.fn(),
  axiosPost: vi.fn(),
  toast: { error: vi.fn(), success: vi.fn() },
}));

vi.mock('axios', () => ({
  default: { get: axiosGet, post: axiosPost },
}));

vi.mock('sonner', () => ({ toast }));

vi.mock('react-i18next', () => ({
  useTranslation: (_ns, options) => ({
    t: (key, params) => {
      if (!options?.keyPrefix) return key;
      const label = key.split('.').reduce((value, part) => value?.[part], turkish.maintenance.assetPage);
      return label ?? params?.defaultValue ?? key;
    },
  }),
}));

vi.mock('@/components/ui/select', () => ({
  Select: ({ value, onValueChange, children }) => (
    <select aria-label="test-select" value={value} onChange={(event) => onValueChange(event.target.value)}>
      {children}
    </select>
  ),
  SelectContent: ({ children }) => <>{children}</>,
  SelectItem: ({ value, children }) => <option value={value}>{children}</option>,
  SelectTrigger: ({ children }) => <>{children}</>,
  SelectValue: ({ placeholder }) => <option value="">{placeholder}</option>,
}));

import MaintenanceAssets from '@/pages/MaintenanceAssets';
import MaintenancePlans from '@/pages/MaintenancePlans';

const assets = [
  { id: 'asset-1', name: 'Test HVAC', asset_type: 'hvac', room_number: '101' },
  { id: 'asset-2', name: 'Test Plumbing', asset_type: 'plumbing', room_number: '102' },
];

describe('maintenance asset and plan controls', () => {
  beforeEach(() => {
    axiosGet.mockReset();
    axiosPost.mockReset();
    toast.error.mockReset();
    toast.success.mockReset();
  });

  afterEach(() => cleanup());

  it('lets the maintenance team read but not add records', async () => {
    axiosGet.mockResolvedValue({ data: { items: assets } });
    const technician = { role: 'maintenance_technician', effective_permissions: ['view_hk_board'] };
    const { unmount } = render(<MaintenanceAssets user={technician} />);
    expect(await screen.findByText('Test HVAC')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: turkish.maintenance.assetPage.new_asset })).not.toBeInTheDocument();
    unmount();
    render(<MaintenanceAssets user={{ role: 'admin', effective_permissions: [] }} />);
    expect(await screen.findByRole('button', { name: turkish.maintenance.assetPage.new_asset })).toBeInTheDocument();
  });

  it('reloads assets when the type filter changes', async () => {
    axiosGet
      .mockResolvedValueOnce({ data: { items: assets } })
      .mockResolvedValueOnce({ data: { items: [assets[1]] } });

    render(<MaintenanceAssets />);
    expect(await screen.findByText('Test HVAC')).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('test-select'), { target: { value: 'plumbing' } });

    await waitFor(() => expect(axiosGet).toHaveBeenLastCalledWith(
      '/maintenance/assets',
      { params: { asset_type: 'plumbing' }, signal: expect.objectContaining({ aborted: false }) },
    ));
    expect(await screen.findByText('Test Plumbing')).toBeInTheDocument();
    expect(screen.queryByText('Test HVAC')).not.toBeInTheDocument();
  });

  it('saves a named asset once and reads it back from the list', async () => {
    const newAsset = { id: 'asset-3', name: 'Klima 305', asset_type: 'hvac', serial_number: 'TEST-305' };
    axiosGet
      .mockResolvedValueOnce({ data: { items: assets } })
      .mockResolvedValueOnce({ data: { items: [...assets, newAsset] } });
    let finishSave;
    axiosPost.mockReturnValue(new Promise((resolve) => { finishSave = resolve; }));

    render(<MaintenanceAssets />);
    expect(await within(await screen.findByTestId('asset-asset-1')).findByText('Isıtma ve Klima')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Yeni Varlık' }));
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getByRole('button', { name: 'Kaydet' })).toBeDisabled();
    fireEvent.change(dialog.getByLabelText('Varlık Adı'), { target: { value: ' Klima 305 ' } });
    fireEvent.change(dialog.getByLabelText('Seri Numarası'), { target: { value: 'TEST-305' } });
    fireEvent.click(dialog.getByRole('button', { name: 'Kaydet' }));
    const saving = dialog.getByRole('button', { name: 'Kaydediliyor…' });
    expect(saving).toBeDisabled();
    fireEvent.click(saving);
    expect(axiosPost).toHaveBeenCalledTimes(1);
    expect(axiosPost).toHaveBeenCalledWith('/maintenance/assets', expect.objectContaining({
      name: 'Klima 305', asset_type: 'hvac', serial_number: 'TEST-305',
    }));

    await act(async () => finishSave({ data: newAsset }));
    const card = await screen.findByTestId('asset-asset-3');
    expect(within(card).getByText('TEST-305')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('preserves the draft and shows a clear permission error when saving is denied', async () => {
    axiosGet.mockResolvedValue({ data: { items: assets } });
    axiosPost.mockRejectedValue({ response: { status: 403 } });

    render(<MaintenanceAssets />);
    fireEvent.click(screen.getByRole('button', { name: 'Yeni Varlık' }));
    const dialog = within(screen.getByRole('dialog'));
    fireEvent.change(dialog.getByLabelText('Varlık Adı'), { target: { value: 'Klima 305' } });
    fireEvent.click(dialog.getByRole('button', { name: 'Kaydet' }));

    expect(await dialog.findByRole('alert')).toHaveTextContent('Bu hesap yeni varlık kaydedemiyor.');
    expect(dialog.getByLabelText('Varlık Adı')).toHaveValue('Klima 305');
    expect(toast.success).not.toHaveBeenCalled();
  });

  it('creates a plan with a real selected asset id', async () => {
    axiosGet.mockImplementation((url) => Promise.resolve({
      data: { items: url === '/maintenance/assets' ? assets : [] },
    }));
    axiosPost.mockResolvedValue({ data: { id: 'plan-1' } });

    render(<MaintenancePlans />);
    fireEvent.click(await screen.findByRole('button', { name: 'new' }));

    fireEvent.change(screen.getAllByLabelText('test-select')[0], { target: { value: 'asset-1' } });
    fireEvent.change(document.querySelector('input[type="date"]'), { target: { value: '2026-08-20' } });
    fireEvent.click(screen.getByRole('button', { name: /^(save|Kaydet)$/ }));

    await waitFor(() => expect(axiosPost).toHaveBeenCalledWith(
      '/maintenance/plans',
      expect.objectContaining({
        asset_id: 'asset-1',
        next_due_date: new Date('2026-08-20').toISOString(),
      }),
    ));
    expect(toast.success).toHaveBeenCalledWith('saved');
  });

  it('reports scheduler output instead of failing silently', async () => {
    let finishInitialLoad;
    axiosGet.mockReturnValue(new Promise(resolve => { finishInitialLoad = resolve; }));
    axiosPost.mockResolvedValue({ data: { created_count: 2, skipped_count: 1 } });

    render(<MaintenancePlans />);
    const runButton = screen.getByRole('button', { name: 'run' });
    expect(runButton).toBeDisabled();
    fireEvent.click(runButton);
    expect(axiosPost).not.toHaveBeenCalled();
    await act(async () => finishInitialLoad({ data: { items: [] } }));
    await waitFor(() => expect(runButton).toBeEnabled());
    fireEvent.click(runButton);
    await waitFor(() => expect(axiosPost).toHaveBeenCalledWith('/maintenance/plans/run-scheduler'));

    expect(await screen.findByText('orders_created')).toBeInTheDocument();
    expect(screen.getByText('plans_skipped')).toBeInTheDocument();
  });
});
