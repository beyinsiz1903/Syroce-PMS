import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({ get: vi.fn(), put: vi.fn(), success: vi.fn(), warning: vi.fn() }));
vi.mock('axios', () => ({ default: { get: mocks.get, put: mocks.put } }));
vi.mock('sonner', () => ({ toast: { success: mocks.success, warning: mocks.warning, error: vi.fn() } }));
vi.mock('@/lib/websocket', () => ({ websocket: { connect: vi.fn().mockRejectedValue(new Error('offline test')) } }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key, options) => options?.room ? `${options.room} numaralı odayı seç` : key.split('.').at(-1) }) }));

import HousekeepingRoomGrid from '@/components/pms/HousekeepingRoomGrid';

describe('housekeeping bulk conflict readback', () => {
  it('reports the actual changed count and refreshes instead of presenting stale rooms as cleaned', async () => {
    mocks.success.mockClear();
    mocks.warning.mockClear();
    mocks.get.mockResolvedValue({ data: { rooms: [
      { id: 'r1', room_number: '101', housekeeping_status: 'dirty' },
      { id: 'r2', room_number: '102', housekeeping_status: 'dirty' },
    ] } });
    mocks.put.mockResolvedValue({ data: { success: false, updated_count: 1, conflicted_room_ids: ['r2'] } });
    const changed = vi.fn();
    render(<HousekeepingRoomGrid user={{ role: 'super_admin' }} onChange={changed} />);
    fireEvent.click(await screen.findByLabelText('101 numaralı odayı seç'));
    fireEvent.click(screen.getByLabelText('102 numaralı odayı seç'));
    fireEvent.click(screen.getByTestId('bulk-update-btn'));
    fireEvent.click(within(screen.getByTestId('bulk-update-btn').parentElement).getByRole('button', { name: 'clean' }));
    await waitFor(() => expect(mocks.warning).toHaveBeenCalledWith('1 oda güncellendi. 1 odanın durumu değişti; listeyi kontrol edin.'));
    expect(mocks.success).not.toHaveBeenCalled();
    expect(mocks.put).toHaveBeenCalledWith('/pms/housekeeping/rooms/bulk-status', null, { params: { room_ids: ['r1', 'r2'], status: 'clean' } });
    await waitFor(() => expect(changed).toHaveBeenCalledOnce());
    expect(mocks.get.mock.calls.length).toBeGreaterThan(1);
  });
});

it('keeps ordinary housekeeping actions available without bulk administration', async () => {
  mocks.get.mockResolvedValue({ data: { rooms: [
    { id: 'r1', room_number: '101', housekeeping_status: 'dirty' },
  ] } });
  render(<HousekeepingRoomGrid user={{ role: 'housekeeping', effective_permissions: ['view_hk_board', 'update_room_status'] }} />);
  expect(await screen.findByTestId('next-status-101')).toBeInTheDocument();
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
});

it('shows a reconciliation warning instead of inventing the guest for ambiguous occupancy', async () => {
  mocks.get.mockResolvedValue({ data: { rooms: [
    { id: 'conflict', room_number: '117', housekeeping_status: 'clean', current_booking: null, booking_conflict: true },
  ], summary: { clean: 1 } } });
  render(<HousekeepingRoomGrid />);
  expect(await screen.findByText('Konaklama eşleşmesi kontrol edilmeli')).toBeInTheDocument();
});

it('keeps other status actions usable on an inspected room without a primary action', async () => {
  mocks.get.mockResolvedValue({ data: { rooms: [
    { id: 'r1', room_number: '104', housekeeping_status: 'inspected', current_booking: { guest_name: 'Demo Misafir' } },
  ] } });
  mocks.put.mockResolvedValue({ data: { success: true } });

  render(<HousekeepingRoomGrid user={{ role: 'housekeeping', effective_permissions: ['view_hk_board', 'update_room_status'] }} />);

  const card = await screen.findByTestId('room-card-104');
  expect(within(card).getByText('Demo Misafir')).toBeInTheDocument();
  expect(within(card).queryByTestId('next-status-104')).not.toBeInTheDocument();
  fireEvent.keyDown(within(card).getByRole('button', { name: '104 · other' }), { key: 'Enter' });
  fireEvent.click(await screen.findByRole('menuitem', { name: 'dirty' }));

  await waitFor(() => expect(mocks.put).toHaveBeenCalledWith('/pms/housekeeping/rooms/r1/status', { status: 'dirty' }));
});
