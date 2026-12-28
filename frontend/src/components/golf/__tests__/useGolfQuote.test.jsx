import { renderHook, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import axios from 'axios';
import useGolfQuote from '../useGolfQuote';

vi.mock('axios', () => ({ default: { get: vi.fn() } }));

it('uses the server price so a weekend or hour rule matches the booking check', async () => {
  axios.get.mockResolvedValue({ data: { price: 260, currency: 'TRY', price_rule: { id: 'r1', name: 'Hafta sonu sabah' } } });
  const { result } = renderHook(() => useGolfQuote({
    courseId: 'c', teeTime: '2026-12-05T05:00:00.000Z', partySize: 2, cartCount: 1, playerIds: ['p1', 'p2'], fallback: 230,
  }));
  expect(result.current.price).toBe(230);
  await waitFor(() => expect(result.current.price).toBe(260));
  expect(result.current.rule.name).toBe('Hafta sonu sabah');
  const url = axios.get.mock.calls[0][0];
  expect(url).toContain('/golf/price-quote?');
  expect(url).toContain('player_ids=p1');
  expect(url).toContain('player_ids=p2');
  expect(url).toContain('cart_count=1');
});

it('keeps the screen total when the server price cannot be read', async () => {
  axios.get.mockRejectedValue(new Error('offline'));
  const { result } = renderHook(() => useGolfQuote({ courseId: 'c', teeTime: '2026-12-05T05:00:00.000Z', partySize: 1, cartCount: 0, playerIds: [], fallback: 100 }));
  await waitFor(() => expect(axios.get).toHaveBeenCalled());
  expect(result.current.price).toBe(100);
  expect(result.current.fromServer).toBe(false);
});
