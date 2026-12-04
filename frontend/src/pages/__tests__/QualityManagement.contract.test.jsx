import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import axios from 'axios';
import QualityManagement from '@/pages/QualityManagement';

vi.mock('axios');
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

describe('QualityManagement contracts', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    axios.get.mockImplementation((url) => {
      if (url === '/quality/dashboard') return Promise.resolve({ data: { summary: { open: 2, overdue: 1, critical: 1, closed: 3, closure_rate: 60, by_kind: {}, by_department: {} } } });
      if (url === '/quality/records') return Promise.resolve({ data: { records: [{ id: 'q1', _kind: 'quality_capa', title: 'Tekrarlayan temizlik hatası', department: 'Kat Hizmetleri', severity: 'high', status: 'open' }] } });
      if (url === '/quality/staff') return Promise.resolve({ data: { staff: [] } });
      if (url === '/quality/notifications') return Promise.resolve({ data: { notifications: [] } });
      if (url === '/quality/documents') return Promise.resolve({ data: { documents: [] } });
      return Promise.resolve({ data: { entries: [], summary: {} } });
    });
  });

  it('renders operational quality metrics and records', async () => {
    render(<QualityManagement />);
    expect(screen.getByRole('heading', { name: 'Kalite Yönetimi' })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText('Tekrarlayan temizlik hatası')).toBeInTheDocument());
    expect(screen.getByText('Kapanış oranı')).toBeInTheDocument();
  });

  it('edits a note without shifting or truncating the original deadline', async () => {
    const dueAt = new Date(2026, 11, 4, 20, 0, 35, 200).toISOString();
    const record = { id: 'c1', _kind: 'quality_capa', title: 'Pilot', department: 'Operasyon', status: 'open', due_at: dueAt };
    axios.get.mockImplementation(async url => ({ data: url === '/quality/records' ? { records: [record] } : {} }));
    axios.put.mockResolvedValue({ data: {} });
    render(<QualityManagement />);
    fireEvent.click(await screen.findByRole('button', { name: 'Düzenle' }));
    const dialog = screen.getByRole('dialog');
    expect(dialog.querySelector('input[type="datetime-local"]')).toHaveValue('2026-12-04T20:00');
    const note = screen.getByText('Doğrulama notu').parentElement.querySelector('textarea');
    fireEvent.change(note, { target: { value: 'Kontrol edildi' } });
    fireEvent.click(screen.getByRole('button', { name: 'Değişiklikleri kaydet' }));
    await waitFor(() => expect(axios.put).toHaveBeenCalledWith('/quality/records/c1', expect.objectContaining({
      verification_note: 'Kontrol edildi', due_at: dueAt,
    })));
  });

  it('loads dashboard, register and feedback without serial blocking', async () => {
    render(<QualityManagement />);
    await waitFor(() => expect(axios.get).toHaveBeenCalledTimes(6));
    expect(axios.get).toHaveBeenCalledWith('/quality/dashboard');
    expect(axios.get).toHaveBeenCalledWith('/quality/records', { params: { limit: 500 } });
    expect(axios.get).toHaveBeenCalledWith('/quality/staff');
    expect(axios.get).toHaveBeenCalledWith('/quality/notifications');
    expect(axios.get).toHaveBeenCalledWith('/quality/documents');
  });
});
