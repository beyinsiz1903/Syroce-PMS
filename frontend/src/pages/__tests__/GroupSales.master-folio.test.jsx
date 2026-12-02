import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import axios from 'axios';
import GroupSales from '../GroupSales';

vi.mock('axios', () => ({ default: { get: vi.fn() } }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: key => key }) }));

it('loads the posted banquet amount when Master Folio opens even if the group has no room pickup', async () => {
  const block = { id: 'block', group_name: 'Kongre', organization: 'Kurum', currency: 'TRY', total_rooms: 4,
    rooms_picked_up: 0, check_in: '2026-12-01', check_out: '2026-12-02', status: 'definite' };
  const responses = {
    '/groups/blocks': { blocks: [block] },
    '/groups/block/block': { block, pickup: { total_rooms: 4, rooms_picked_up: 0, rooms_remaining: 4 }, bookings: [], bookings_count: 0 },
    '/groups/master-folio/block': { organization: 'Kurum', block_name: 'Kongre', charges: [{ id: 'c', description: 'Banket', total: 3240 }],
      folio: { id: 'f', currency: 'TRY', total_charges: 3240, balance: 3240 } },
  };
  axios.get.mockImplementation(async url => ({ data: responses[url] }));
  render(<MemoryRouter><GroupSales user={{ role: 'finance', effective_permissions: ['view_folio', 'post_charge'] }} /></MemoryRouter>);
  fireEvent.click(await screen.findByRole('heading', { name: 'Kongre' }));
  const dialog = await screen.findByRole('dialog');
  expect(axios.get).not.toHaveBeenCalledWith('/groups/master-folio/block');
  fireEvent.mouseDown(within(dialog).getByRole('tab', { name: 'Master Folio' }), { button: 0 });
  expect(await within(dialog).findByText(/Fatura toplamı/)).toHaveTextContent(/3[.,]240/);
  expect(within(dialog).getByText('Oda rezervasyonları toplamı').parentElement).toHaveTextContent(/0/);
  expect(within(dialog).getByRole('button', { name: 'Grup için iç fatura oluştur' })).toBeEnabled();
});

it.each([
  [[{ id: 'released', total_rooms: 0, rooms_picked_up: 0 }], '—'],
  [[{ id: 'released', total_rooms: 0, rooms_picked_up: 0 }, { id: 'active', total_rooms: 4, rooms_picked_up: 1 }], '25%'],
])('excludes released inventory from the average pickup rate', async (groups, expected) => {
  axios.get.mockResolvedValue({ data: { blocks: groups.map(group => ({ ...group, group_name: group.id, status: 'definite',
    currency: 'TRY', check_in: '2026-12-01', check_out: '2026-12-02' })) } });
  render(<MemoryRouter><GroupSales user={{ role: 'admin' }} /></MemoryRouter>);
  const average = await screen.findByText('Ort. Pickup');
  expect(average.parentElement).toHaveTextContent(expected);
  expect(screen.queryByText('NaN%')).toBeNull();
});
