import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const { apiGet, apiPost, toast } = vi.hoisted(() => ({ apiGet: vi.fn(), apiPost: vi.fn(), toast: vi.fn() }));

vi.mock('@/api/axios', () => ({
  default: {
    get: apiGet,
    post: apiPost,
  },
}));

vi.mock('@/hooks/use-toast', () => ({
  useToast: () => ({ toast }),
}));

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key) => key }),
}));

import ActivitySchedulerPage from '@/pages/ActivitySchedulerPage';

describe('ActivitySchedulerPage', () => {
  beforeEach(() => {
    apiGet.mockReset();
  });

  afterEach(() => cleanup());

  it('explains the module and guides an unconfigured hotel through setup', async () => {
    apiGet.mockImplementation((url) => {
      if (url === '/night-audit/business-date') return Promise.resolve({ data: { business_date: '2026-08-29' } });
      if (url === '/activities' || url === '/activities/resources' || url === '/activities/bookings') {
        return Promise.resolve({ data: [] });
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<ActivitySchedulerPage />);

    expect(await screen.findByText('Bu ekran oda rezervasyonu için değildir.')).toBeInTheDocument();
    expect(screen.getByTestId('activity-setup-empty-state')).toBeInTheDocument();
    expect(screen.getByTestId('button-new-activity-booking')).toBeDisabled();
    await waitFor(() => expect(screen.getByTestId('input-schedule-date')).toHaveValue('2026-08-29'));
  });

  it('shows the resolved PMS guest name instead of a technical guest id', async () => {
    apiGet.mockImplementation((url) => {
      if (url === '/night-audit/business-date') return Promise.resolve({ data: { business_date: '2026-08-29' } });
      if (url === '/activities') {
        return Promise.resolve({ data: [{ id: 'activity-1', name: 'Tenis Dersi', type: 'tennis' }] });
      }
      if (url === '/activities/resources') {
        return Promise.resolve({ data: [{ id: 'resource-1', name: 'Kort 1', kind: 'venue' }] });
      }
      if (url === '/activities/bookings') {
        return Promise.resolve({ data: [{
          id: 'booking-1',
          activity_id: 'activity-1',
          resource_id: 'resource-1',
          guest_id: 'guest-technical-id',
          guest_name: 'Özgür Aslan',
          starts_at: '2026-08-29T10:00:00+03:00',
          ends_at: '2026-08-29T11:00:00+03:00',
          status: 'booked',
        }] });
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<ActivitySchedulerPage />);

    expect(await screen.findByTitle(/Özgür Aslan/)).toBeInTheDocument();
    expect(screen.queryByTitle(/guest-technical-id/)).not.toBeInTheDocument();
  });
  it('posts the edited hotel wall time instead of the selected grid hour', async () => {
    const responses = {
      '/night-audit/business-date': { business_date: '2026-11-14' },
      '/activities/timezone': { timezone: 'Europe/Istanbul' },
      '/activities': [{ id: 'tennis', name: 'Tenis', type: 'tennis' }],
      '/activities/resources': [{ id: 'court', name: 'Kort', kind: 'venue' }],
      '/activities/bookings': [],
      '/pms/guests/search': [{ id: 'guest', name: 'Pilot Misafiri' }],
    };
    apiGet.mockImplementation(async url => ({ data: responses[url] }));
    apiPost.mockResolvedValue({ data: {} });
    render(<ActivitySchedulerPage />);
    await waitFor(() => expect(screen.getByTestId('input-schedule-date')).toHaveValue('2026-11-14'));
    fireEvent.click(screen.getAllByRole('button', { name: '+' })[2]);
    const start = screen.getByTestId('input-booking-start');
    expect(start.value).toBe('2026-11-14T10:00');
    fireEvent.input(start, { target: { value: '2026-11-14T08:30' } });
    fireEvent.change(screen.getByTestId('input-booking-guest'), { target: { value: 'Pilot' } });
    fireEvent.click(await screen.findByRole('button', { name: 'Pilot Misafiri' }));
    fireEvent.click(screen.getByTestId('button-confirm-booking'));
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith('/activities/bookings',
      expect.objectContaining({ starts_at: '2026-11-14T05:30:00.000Z', guest_id: 'guest', resource_id: 'court' })));
  });
  it('books weekly tennis lessons with both the selected court and coach', async () => {
    const responses = {
      '/night-audit/business-date': { business_date: '2026-11-14' },
      '/activities/timezone': { timezone: 'Europe/Istanbul' },
      '/activities': [{ id: 'tennis', name: 'Tenis', type: 'tennis' }],
      '/activities/resources': [{ id: 'court', name: 'Kort', kind: 'venue' }, { id: 'coach', name: 'Antrenör', kind: 'instructor' }],
      '/activities/bookings': [],
      '/pms/guests/search': [{ id: 'guest', name: 'Pilot Misafiri' }],
    };
    apiGet.mockImplementation(async url => ({ data: responses[url] }));
    apiPost.mockResolvedValue({ data: {} });
    render(<ActivitySchedulerPage />);
    await waitFor(() => expect(screen.getByTestId('input-schedule-date')).toHaveValue('2026-11-14'));
    fireEvent.click(screen.getAllByRole('button', { name: '+' })[2]);
    fireEvent.change(screen.getByLabelText('Tenis antrenörü'), { target: { value: 'coach' } });
    fireEvent.change(screen.getByLabelText('Haftalık ders sayısı'), { target: { value: '3' } });
    const start = screen.getByTestId('input-booking-start');
    expect(start.value).toBe('2026-11-14T10:00');
    fireEvent.input(start, { target: { value: '2026-11-14T08:30' } });
    fireEvent.change(screen.getByTestId('input-booking-guest'), { target: { value: 'Pilot' } });
    fireEvent.click(await screen.findByRole('button', { name: 'Pilot Misafiri' }));
    fireEvent.click(screen.getByTestId('button-confirm-booking'));
    await waitFor(() => expect(apiPost).toHaveBeenCalledWith('/activities/tennis-series',
      expect.objectContaining({ starts_at: '2026-11-14T05:30:00.000Z', guest_id: 'guest', resource_id: 'court', instructor_id: 'coach', weeks: 3 })));
  });

  it('keeps the original date on conflict and opens the new date after a successful postponement', async () => {
    const day = '2026-12-07';
    const lesson = { id: 'lesson', series_id: 'series', weeks: 3, status: 'booked',
      guest_name: 'Pilot', starts_at: day + 'T12:30:00+03:00', ends_at: day + 'T13:30:00+03:00' };
    apiGet.mockImplementation(async url => ({ data: url === '/night-audit/business-date' ? { business_date: day }
      : url === '/activities/bookings' ? [lesson] : [] }));
    apiPost.mockRejectedValueOnce({ response: { data: { detail: 'Antrenör dolu' } } }).mockResolvedValueOnce({ data: {} });
    render(<ActivitySchedulerPage />);
    await waitFor(() => expect(screen.getByTestId('input-schedule-date')).toHaveValue(day));
    fireEvent.click(await screen.findByRole('button', { name: /Tenis serisini ertele/ }));
    const submit = screen.getByRole('button', { name: 'Dersleri taşı' });
    fireEvent.click(submit);
    expect(await screen.findByText('Antrenör dolu')).toBeVisible();
    expect(screen.getByTestId('input-schedule-date')).toHaveValue(day);
    fireEvent.click(submit);
    await waitFor(() => expect(screen.getByTestId('input-schedule-date')).toHaveValue('2026-12-08'));
    expect(apiPost).toHaveBeenLastCalledWith('/activities/tennis-series/series/postpone', expect.objectContaining({
      booking_id: 'lesson', expected_start: lesson.starts_at, days: 1, reason: 'Yağmur',
    }));
  });
});
