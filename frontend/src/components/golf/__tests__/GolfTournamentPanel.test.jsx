import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import axios from 'axios';
import GolfTournamentPanel from '../GolfTournamentPanel';

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn(), put: vi.fn() } }));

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
    if (path.endsWith('/standings')) return { data: { standings: [] } };
    return { data: { slots: [{ tee_time: tee, booked: options.params.course_id === 'b' ? 0 : 1, capacity: 1 }] } };
  });
  axios.post.mockImplementation(async (_, row) => {
    bookings.push({ ...row, id: 'reservation', course_name: 'West', currency: 'TRY', price: row.expected_price, status: 'confirmed' });
    return { data: bookings[0] };
  });
  render(<GolfTournamentPanel courses={courses} players={players} timezone="Europe/Istanbul" />);
  expect(await screen.findByRole('option', { name: '10:00 · Dolu' })).toBeDisabled();
  fireEvent.change(screen.getByLabelText(/Turnuva Sahası/), { target: { value: 'b' } });
  await screen.findByRole('option', { name: '10:00 · 1 kişilik yer' });
  fireEvent.change(screen.getByLabelText(/Başlangıç Saati/), { target: { value: tee } });
  fireEvent.change(screen.getByLabelText(/^Oyuncu$/), { target: { value: 'm' } });
  expect(screen.getByText(/Üye tarifesi · .*1.200,50/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Oyuncuyu Turnuvaya Kaydet' }));
  await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/golf/bookings', expect.objectContaining({
    tournament_id: 'cup', tee_time: tee, player_ids: ['m'], course_id: 'b', expected_price: 1200.5, request_id: expect.any(String),
  })));
  const roster = within(screen.getByRole('region', { name: 'Turnuva çizelgesi' }));
  const row = within(await roster.findByRole('listitem'));
  for (const value of ['Member', 'West', '10:00', 'Onaylandı']) {
    expect(row.getByText(value, { exact: true })).toBeInTheDocument();
  }
  expect(row.getByText(/1.200,50/)).toBeInTheDocument();
});

it('records a tournament score and refreshes the standings', async () => {
  const booking = {
    id: 'booking', player_ids: ['player'], status: 'checked_in', lead_player: 'Ada',
    course_name: 'East', tee_time: '2026-12-09T07:00:00+00:00', price: 100, currency: 'TRY',
  };
  let standings = [];
  axios.get.mockImplementation(async path => {
    if (path.endsWith('/tournaments')) {
      return { data: { tournaments: [{ id: 'cup', name: 'Cup', day: '2026-12-09', course_ids: ['a'] }] } };
    }
    if (path.endsWith('/bookings')) return { data: { bookings: [booking] } };
    if (path.endsWith('/standings')) return { data: { standings } };
    return { data: { slots: [] } };
  });
  axios.put.mockImplementation(async (_, { strokes }) => {
    standings = [{ holes: 18, rows: [{ booking_id: 'booking', player_id: 'player', player_name: 'Ada', course_name: 'East', rank: 1, strokes, to_par: strokes - 72 }] }];
    return { data: { ok: true } };
  });

  render(<GolfTournamentPanel courses={[{ id: 'a', name: 'East' }]} players={[{ id: 'player', name: 'Ada' }]} timezone="Europe/Istanbul" />);
  fireEvent.click(await screen.findByRole('button', { name: 'Skor gir' }));
  fireEvent.change(screen.getByRole('spinbutton'), { target: { value: '73' } });
  fireEvent.click(screen.getByRole('button', { name: 'Skoru kaydet' }));
  expect(axios.put).toHaveBeenCalledWith('/golf/tournaments/cup/scores', { booking_id: 'booking', player_id: 'player', strokes: 73 });
  const table = within(await screen.findByRole('table', { name: '18 Delik Sıralaması' }));
  expect(table.getByRole('cell', { name: '+1' })).toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Skoru düzenle' }));
  expect(screen.getByRole('spinbutton')).toHaveValue(73);
});
