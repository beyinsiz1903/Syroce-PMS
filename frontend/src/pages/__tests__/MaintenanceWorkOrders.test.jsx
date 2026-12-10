import turkish from '@/locales/tr.json';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import axios from 'axios';
import { toast } from 'sonner';

import MaintenanceWorkOrders from '../MaintenanceWorkOrders';

vi.mock('axios', () => ({
  default: {
    get: vi.fn(),
    patch: vi.fn(),
    post: vi.fn(),
  },
}));

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), message: vi.fn() },
}));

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

const OPEN_WORK_ORDER = {
  id: 'work-order-1',
  room_number: '101',
  issue_type: 'electrical',
  description: 'Test issue',
  source: 'housekeeping',
  reported_by_role: 'super_admin',
  priority: 'high',
  status: 'open',
  created_at: '2026-08-15T10:00:00Z',
};

describe('MaintenanceWorkOrders status actions', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    axios.get.mockResolvedValue({ data: { items: [OPEN_WORK_ORDER] } });
  });

  it('sends the status using the backend query contract', async () => {
    axios.patch.mockResolvedValue({ data: { updated: true } });
    axios.get.mockResolvedValueOnce({ data: { items: [OPEN_WORK_ORDER] } }).mockResolvedValueOnce({
      data: { items: [{ ...OPEN_WORK_ORDER, status: 'in_progress' }] },
    });
    render(<MaintenanceWorkOrders />);

    fireEvent.click(await screen.findByRole('button', { name: 'Başlat' }));

    await waitFor(() => {
      expect(axios.patch).toHaveBeenCalledWith(
        '/maintenance/work-orders/work-order-1',
        null,
        { params: { status: 'in_progress', expected_status: 'open' } },
      );
    });
    expect(await within(await screen.findByTestId('work-order-work-order-1')).findByText('Devam Ediyor')).toBeInTheDocument();
    expect(toast.success).toHaveBeenCalledWith('İş emri başlatıldı');
  });

  it('reports a controlled failure when the backend changes nothing', async () => {
    axios.patch.mockResolvedValue({ data: { updated: false } });
    render(<MaintenanceWorkOrders />);

    fireEvent.click(await screen.findByRole('button', { name: 'Tamamla' }));

    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith('İş emri durumu güncellenemedi');
    });
    expect(toast.success).not.toHaveBeenCalled();
  });
});

it('opens the selected work order and attaches a photo through its own endpoint', async () => {
  axios.get
    .mockResolvedValueOnce({ data: { items: [OPEN_WORK_ORDER] } })
    .mockResolvedValueOnce({ data: { items: [] } });
  axios.post.mockResolvedValueOnce({
    data: { id: 'photo-1', media_type: 'photo', metadata: { photo_type: 'before' } },
  });
  render(<MaintenanceWorkOrders />);

  expect(await screen.findByText('Elektrik')).toBeInTheDocument();
  expect(screen.getByText('Kat Hizmetleri')).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Fotoğraf ve Videolar' }));
  expect(await screen.findByText('Bu iş emrine henüz dosya eklenmedi.')).toBeInTheDocument();
  const file = new File(['image'], 'room.png', { type: 'image/png' });
  fireEvent.change(screen.getByTestId('work-order-media-input'), { target: { files: [file] } });

  expect(await screen.findByText('Fotoğraf · Bakım öncesi')).toBeInTheDocument();
  expect(axios.get).toHaveBeenCalledWith('/maintenance/work-orders/work-order-1/media', expect.any(Object));
  const [path, form] = axios.post.mock.calls[0];
  expect(path).toBe('/maintenance/work-orders/work-order-1/media');
  expect(form.get('file')).toBe(file);
  expect(form.get('photo_type')).toBe('before');
});
