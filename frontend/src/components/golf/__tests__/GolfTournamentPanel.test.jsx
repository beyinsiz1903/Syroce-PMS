import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import axios from 'axios';
import GolfTournamentPanel from '../GolfTournamentPanel';

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }));

it('registers a member on the selected tournament course with its quoted fee', async () => {
  const tee = '2026-12-09T07:00:00+00:00';
  const courses = [
    { id: 'a', name: 'East', green_fee: 1800, currency: 'TRY' },
    { id: 'b', name: 'West', green_fee: 1800, member_green_fee: 1200.50, currency: 'TRY' },
  ];
  const players = [{ id: 'm', name: 'Member', member_tier: 'member' }];
  const tournament = { id: 'cup', name: 'Cup', day: '2026-12-09', course_ids: ['a', 'b'] };
  const bookings = [];
  axios.get.mockImplementation(async (path, options) => {
    if (path.endsWith('/tournaments')) return { data: { tournaments: [tournament] } };
    if (path.endsWith('/bookings')) return { data: { bookings: [...bookings] } };
    return { data: { slots: [{ tee_time: tee, booked: options.params.course_id === 'b' ? 0 : 1, capacity: 1 }] } };
  });
  axios.post.mockImplementation(async (_, row) => {
    bookings.push({ ...row, id: 'reservation', course_name: 'West', currency: 'TRY', price: row.expected_price, status: 'confirmed' });
    return { data: bookings[0] };
  });
  render(<GolfTournamentPanel courses={courses} players={players} timezone="Europe/Istanbul" />);
  expect(await screen.findByRole('option', { name: '10:00 · 0 yer' })).toBeDisabled();
  fireEvent.change(screen.getByLabelText(/Oyuncunun sahası/), { target: { value: 'b' } });
  await screen.findByRole('option', { name: '10:00 · 1 yer' });
  fireEvent.change(screen.getByLabelText(/Turnuva tee saati/), { target: { value: tee } });
  fireEvent.change(screen.getByLabelText(/Turnuva oyuncusu/), { target: { value: 'm' } });
  expect(screen.getByText(/Üye · .*1.200,50/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Oyuncuyu tee saatine kaydet' }));
  await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/golf/bookings', expect.objectContaining({
    tournament_id: 'cup', tee_time: tee, player_ids: ['m'], course_id: 'b', expected_price: 1200.5, request_id: expect.any(String),
  })));
  expect(await screen.findByText(/Member · West · 10:00 · .*1.200,50/)).toBeInTheDocument();
});
