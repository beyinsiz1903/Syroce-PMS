import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import axios from 'axios';
import HousekeepingWorkPlan from '../HousekeepingWorkPlan';
import tr from '@/locales/tr.json';

vi.mock('axios', () => ({ default: { get: vi.fn(), put: vi.fn(), post: vi.fn() } }));
vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key, values) => (key.split('.').reduce((parent, field) => parent?.[field], tr) || key)
      .replace(/{{(\w+)}}/g, (_, field) => values?.[field] ?? ''),
  }),
}));

it('saves room-specific minutes and requires a new capacity preview', async () => {
  axios.post.mockResolvedValue({
    data: {
      business_date: '2026-12-16', plan_token: 'old-preview', can_apply: true, staff: [], assigned_tasks: [],
      uncovered_minutes: 0, items: [{ id: 'clean-1', room_number: '101', minutes: 35, staff_id: 'attendant' }],
    },
  });
  axios.get.mockResolvedValue({
    data: { revision: 0, defaults: { checkout_cleaning: 35 }, room_types: [], available_room_types: ['Standard', 'Suite'] },
  });
  axios.put.mockResolvedValue({
    data: { revision: 1, defaults: { checkout_cleaning: 35 }, room_types: [{ room_type: 'Suite', minutes: { checkout_cleaning: 55 } }] },
  });
  render(<HousekeepingWorkPlan />);
  fireEvent.click(screen.getByRole('button', { name: tr.hkWorkPlan.preview }));
  const apply = await screen.findByRole('button', { name: tr.hkWorkPlan.apply });
  expect(apply).toBeEnabled();

  fireEvent.click(screen.getByRole('button', { name: tr.hkWorkPlan.rules.title }));
  fireEvent.change(await screen.findByLabelText(tr.hkWorkPlan.rules.roomType), { target: { value: 'Suite' } });
  fireEvent.change(screen.getByLabelText('Suite · Çıkış temizliği (dakika)'), { target: { value: '55' } });
  fireEvent.click(screen.getByRole('button', { name: tr.hkWorkPlan.rules.save }));
  await screen.findByText(tr.hkWorkPlan.rules.saved);

  expect(axios.put).toHaveBeenCalledWith('/housekeeping/work-plan/rules', {
    revision: 0, defaults: { checkout_cleaning: 35 },
    room_types: [{ room_type: 'Suite', minutes: { checkout_cleaning: 55 } }],
  });
  expect(apply).toBeDisabled();
});
