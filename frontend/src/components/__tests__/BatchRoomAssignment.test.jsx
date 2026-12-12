import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import axios from 'axios';
import BatchRoomAssignment from '@/components/BatchRoomAssignment';

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: key => key.split('.').at(-1) }) }));

describe('arrival room assignment', () => {
  it('previews a dated plan and confirms only selected room assignments', async () => {
    axios.get.mockResolvedValue({ data: { rows: [
      { booking_id: 'one', room_id: 'a', room_number: '101', room_ready: true, status: 'proposed' },
      { booking_id: 'two', room_id: 'b', room_number: '102', room_ready: true, status: 'proposed' },
      { booking_id: 'three', status: 'no_available_room' },
    ] } });
    axios.post.mockResolvedValue({ data: { rows: [{ booking_id: 'one', room_number: '101', status: 'assigned' }] } });
    const refresh = vi.fn();
    render(<BatchRoomAssignment initialDay="2026-12-12" arrivals={[]} onClose={vi.fn()} onApplied={refresh} />);
    fireEvent.click(screen.getByRole('button', { name: 'preview' }));
    expect(await screen.findByText('no_available_room')).toBeInTheDocument();
    const rowControls = screen.getAllByRole('checkbox', { name: 'selectReservation' });
    expect(rowControls[2]).toBeDisabled();
    fireEvent.click(rowControls[1]);
    fireEvent.click(screen.getByRole('button', { name: 'apply' }));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/pms/arrivals/room-assignment', {
      arrival_date: '2026-12-12', include_not_ready: false, assignments: [{ booking_id: 'one', room_id: 'a' }],
    }));
    expect(await screen.findByText('assigned')).toBeInTheDocument();
    expect(refresh).toHaveBeenCalledOnce();
  });
});
