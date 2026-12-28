import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const { http, toast, enqueue } = vi.hoisted(() => ({
  http: { get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() },
  toast: Object.assign(vi.fn(), { error: vi.fn(), info: vi.fn(), success: vi.fn(), warning: vi.fn(), message: vi.fn() }),
  enqueue: vi.fn(),
}));

vi.mock('axios', () => ({ default: http }));
vi.mock('sonner', () => ({ toast }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key) => key }) }));
vi.mock('@/utils/offlineQueueDB', () => ({ enqueueMediaUpload: enqueue }));

import PlDetailModal from '@/components/mobile-finance/dialogs/PlDetailModal';
import HousekeepingQualityPanel from '@/components/HousekeepingQualityPanel';
import useMediaCapture from '@/hooks/useMediaCapture';
import { kbsCheckinWarning, warnKbsAfterCheckin } from '@/lib/kbsIdentity';
import OTAMessagingHub from '@/pages/OTAMessagingHub';
import TemplateManager from '@/pages/TemplateManager';

const source = (path) => readFileSync(fileURLToPath(new URL(path, import.meta.url)), 'utf8');

beforeEach(() => vi.clearAllMocks());
afterEach(cleanup);

describe('KBS warning after check-in', () => {
  it('names the missing fields and unregistered occupants', () => {
    const response = { data: { kbs_missing_fields: ['id_number', 'gender'], kbs_unregistered_occupants: 1 } };
    warnKbsAfterCheckin(response);
    expect(toast.warning.mock.calls[0][0]).toContain('Kimlik numarası, Cinsiyet');
    expect(toast.warning.mock.calls[0][0]).toContain('1 konaklayanın kaydı yok');
  });

  it.each([undefined, {}, { recovered: true }, { data: { kbs_missing_fields: [], kbs_unregistered_occupants: 0 } }])(
    'stays silent when nothing is missing: %o', (response) => expect(kbsCheckinWarning(response)).toBeNull(),
  );
});

describe('room photo upload', () => {
  const file = new File(['x'], 'oda.jpg', { type: 'image/jpeg' });

  it('sends the photo to the housekeeping endpoint', async () => {
    http.post.mockResolvedValue({ data: { photo_id: 'p1' } });
    const { result } = renderHook(() => useMediaCapture());
    const outcome = await result.current.uploadRoomPhoto({ file, roomId: 'r1', photoType: 'after', qualityScore: 8 });
    const [url, form] = http.post.mock.calls[0];
    expect(url).toBe('/housekeeping/upload-photo');
    expect([form.get('room_id'), form.get('photo_type'), form.get('quality_score')]).toEqual(['r1', 'after', '8']);
    expect(outcome).toMatchObject({ offlineQueued: false, photoId: 'p1' });
  });

  it('reports a rejected or unsendable photo instead of pretending it was queued', async () => {
    const { result } = renderHook(() => useMediaCapture());
    http.post.mockRejectedValueOnce({ response: { status: 400 } });
    await expect(result.current.uploadRoomPhoto({ file, roomId: 'r1' })).rejects.toBeTruthy();
    http.post.mockRejectedValueOnce(new Error('Network Error')); // No background sync in this browser.
    await expect(result.current.uploadRoomPhoto({ file, roomId: 'r1' })).rejects.toThrow('Network Error');
    expect(enqueue).not.toHaveBeenCalled();
  });

  it('records a quality decision for a waiting photo', async () => {
    http.get.mockResolvedValue({ data: { photos: [{ id: 'p1', room_number: '101', photo_type: 'after', qa_status: 'qa_pending', quality_score: 7 }] } });
    http.post.mockResolvedValue({ data: {} });
    render(<HousekeepingQualityPanel rooms={[{ id: 'r1', room_number: '101' }]} />);
    fireEvent.click(await screen.findByText('cm.components_HousekeepingQualityPanel.onayla'));
    await waitFor(() => expect(http.post).toHaveBeenCalledWith('/housekeeping/photos/p1/review', { action: 'approve', score: 7 }));
  });
});

describe('message templates', () => {
  it('stores the template where the messaging centre reads it', async () => {
    http.get.mockResolvedValue({ data: { templates: [{ id: 't1', name: 'Hoş geldiniz', channel: 'sms', category: 'checkin', body_template: 'Merhaba {{guest_name}}' }] } });
    http.put.mockResolvedValue({ data: {} });
    render(<TemplateManager />);
    fireEvent.click(await screen.findByText(/^(Edit|Düzenle)$/));
    fireEvent.click(await screen.findByText('Save Template'));
    await waitFor(() => expect(http.put).toHaveBeenCalledWith('/messaging-center/templates/t1', expect.objectContaining({
      body_template: 'Merhaba {{guest_name}}', variables: ['guest_name'], channel: 'sms',
    })));
  });

  it('fills a message only with known values', async () => {
    http.get.mockImplementation((url) => Promise.resolve({ data: {
      '/ota/conversations': { conversations: [{ id: 'c1', guest_name: 'Ada', booking_id: 'b1', ota_platform: 'airbnb' }] },
      '/messaging-center/templates': { templates: [{ name: 'Selam', channel: 'sms', body_template: 'Sayın {{guest_name}}, {HOTEL_NAME} - {PRICE}' }] },
      '/ai/upsell/offers': { offers: [{ booking_id: 'other', price: 99 }] },
    }[url] || { messages: [] } }));
    render(<OTAMessagingHub tenant={{ property_name: 'Deniz Otel' }} />);
    fireEvent.click(await screen.findByText('Ada'));
    fireEvent.click(await screen.findByText(/Mesaj şablonları/));
    expect(screen.queryByText('Bekleyen teklif')).toBeNull();
    fireEvent.click(await screen.findByText('Selam'));
    expect(screen.getByRole('textbox').value).toBe('Sayın Ada, Deniz Otel - {PRICE}');
  });
});

describe('profit and loss detail', () => {
  it('shows the server figures and keeps currencies apart', () => {
    render(<PlDetailModal plDetailModalOpen setPlDetailModalOpen={vi.fn()} plData={{
      period: { start: '2026-12-01', end: '2026-12-28' },
      revenue_breakdown_by_currency: { Konaklama: { TRY: 1000, EUR: 50 } },
      expense_breakdown_by_currency: { utilities: { TRY: 1200 } },
      total_revenue_by_currency: { TRY: 1000, EUR: 50 }, total_expenses_by_currency: { TRY: 1200 },
      gross_profit_by_currency: { TRY: -200, EUR: 50 }, profit_margin_by_currency: { TRY: -20, EUR: 100 },
    }} />);
    expect(screen.getByText('01.12.2026 – 28.12.2026')).toBeInTheDocument();
    expect(screen.getByText('Konaklama')).toBeInTheDocument();
    expect(screen.getAllByTestId('pl-result').map((row) => row.textContent.includes('ZARAR'))).toEqual([true, false]);
  });
});

describe('calls to routes the server does not have', () => {
  it.each([
    ['../../components/QuickIdScanDialog.jsx', '/photo`'],
    ['../MobileFrontDesk.jsx', 'useMediaCapture'],
    ['../MobileFinance.jsx', 'pl-detail'],
    ['../AfsadakatLauncher.jsx', '/loyalty/members/earn'],
    ['../maintenance/index.jsx', '`/tasks/${taskId}'],
    ['../../../public/service-worker.js', '/api/media/'],
  ])('%s no longer uses %s', (path, call) => expect(source(path)).not.toContain(call));
});
