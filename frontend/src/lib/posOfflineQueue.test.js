import { beforeEach, describe, expect, it, vi } from 'vitest';
import { checkoutReference, enqueueOrder, forgetCheckout, isUncertainCheckout, readQueue, recoverPendingOrders, rememberCheckout, sendQueuedOrder } from './posOfflineQueue';

const scope = { tenant_id: 'hotel1', actor_id: 'waiter1' };
const body = { items: [{ item_id: 'tea', quantity: 2 }], idempotency_key: 'one' };
const path = '/pos/v2/orders';
beforeEach(() => localStorage.clear());
describe('durable tenant-scoped POS queue', () => {
  it('survives reload and retries an identical payload after response loss', async () => {
    enqueueOrder(scope, path, body);
    const api = { get: vi.fn().mockResolvedValue({ data: scope }), post: vi.fn().mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce({ data: { order_id: 'o1' } }) };
    await expect(sendQueuedOrder(scope, 'one', api)).rejects.toThrow('offline');
    expect(readQueue(scope)[0].state).toBe('pending');
    await sendQueuedOrder({ ...scope }, readQueue(scope)[0].id, api);
    expect(api.post.mock.calls).toEqual([[path, body], [path, body]]);
    expect(readQueue(scope)).toEqual([]);
  });
  it('does not replay another hotel or user queue', async () => {
    enqueueOrder(scope, path, body);
    const api = { get: vi.fn().mockResolvedValue({ data: { ...scope, tenant_id: 'hotel2' } }), post: vi.fn() };
    expect(readQueue({ ...scope, tenant_id: 'hotel2' })).toEqual([]);
    await expect(sendQueuedOrder(scope, 'one', api)).rejects.toThrow('Oturum değişti');
    expect(api.post).not.toHaveBeenCalled();
    expect(readQueue(scope)).toHaveLength(1);
  });
  it('keeps a rejected order for explicit conflict resolution', async () => {
    enqueueOrder(scope, path, body);
    const api = { get: vi.fn().mockResolvedValue({ data: scope }), post: vi.fn().mockRejectedValue({ response: { status: 409, data: { detail: 'Masa dolu' } } }) };
    await expect(sendQueuedOrder(scope, 'one', api)).rejects.toBeDefined();
    expect(readQueue(scope)[0]).toMatchObject({ state: 'conflict', error: 'Masa dolu' });
    expect(() => enqueueOrder(scope, path, { ...body, items: [] })).toThrow('aynı anahtarla');
  });
  it('does not resurrect an acknowledged order after a second tab loses its response', async () => {
    enqueueOrder(scope, path, body);
    let failLate;
    let markStarted;
    const started = new Promise(resolve => { markStarted = resolve; });
    const delayed = new Promise((_, reject) => { failLate = reject; });
    const api = {
      get: vi.fn().mockResolvedValue({ data: scope }),
      post: vi.fn().mockImplementationOnce(() => {
        markStarted();
        return delayed;
      }).mockResolvedValueOnce({ data: { order_id: 'o1' } }),
    };

    const lateAttempt = expect(sendQueuedOrder(scope, 'one', api)).rejects.toThrow('offline');
    await started;
    await sendQueuedOrder(scope, 'one', api);
    failLate(new Error('offline'));
    await lateAttempt;

    expect(api.post.mock.calls).toEqual([[path, body], [path, body]]);
    expect(readQueue(scope)).toEqual([]);
    expect(localStorage.length).toBe(0);
  });
  it('keeps throttled work pending and continues past a confirmed conflict on reconnection', async () => {
    enqueueOrder(scope, path, body);
    enqueueOrder(scope, path, { ...body, idempotency_key: 'two' });
    const api = { get: vi.fn().mockResolvedValue({ data: scope }), post: vi.fn()
      .mockRejectedValueOnce({ response: { status: 429 } })
      .mockRejectedValueOnce({ response: { status: 409 } })
      .mockResolvedValueOnce({ data: { order_id: 'o2' } }) };
    await expect(recoverPendingOrders(scope, api)).rejects.toBeDefined();
    expect(readQueue(scope).map(row => row.state)).toEqual(['pending', 'pending']);
    const recovered = vi.fn();
    expect(await recoverPendingOrders(scope, api, { onRecovered: recovered })).toBe(1);
    expect(readQueue(scope).map(row => row.state)).toEqual(['conflict']);
    expect(recovered).toHaveBeenCalledOnce();
  });

  it('retains the original request when a terminal session expires during a replay', async () => {
    enqueueOrder(scope, path, body, sessionStorage);
    const api = {
      get: vi.fn().mockResolvedValue({ data: scope }),
      post: vi.fn().mockRejectedValueOnce({ response: { status: 401 } })
        .mockResolvedValueOnce({ data: { order_id: 'o1' } }),
    };
    await expect(recoverPendingOrders(scope, api, { storage: sessionStorage })).rejects.toBeDefined();
    expect(readQueue(scope, sessionStorage)[0].state).toBe('pending');
    expect(readQueue(scope)).toEqual([]);
    expect(await recoverPendingOrders(scope, api, { storage: sessionStorage })).toBe(1);
    expect(api.post.mock.calls).toEqual([[path, body], [path, body]]);
    expect(readQueue(scope, sessionStorage)).toEqual([]);
  });

  it('keeps only an uncertain checkout reference scoped to this cashier', () => {
    rememberCheckout(scope, 'check-1');
    expect(checkoutReference(scope)).toBe('check-1');
    expect(checkoutReference({ ...scope, actor_id: 'waiter2' })).toBeNull();
    expect(isUncertainCheckout(new Error('offline'))).toBe(true);
    expect(isUncertainCheckout({ response: { status: 422 } })).toBe(false);
    forgetCheckout(scope, 'check-2');
    expect(checkoutReference(scope)).toBe('check-1');
    rememberCheckout(scope, 'check-2');
    forgetCheckout(scope, 'check-1');
    expect(checkoutReference(scope)).toBe('check-2');
    forgetCheckout(scope, 'check-2');
    expect(checkoutReference(scope)).toBeNull();
  });

  it('fails visibly before sending when persistence is unavailable', () => {
    const storage = { getItem: () => null, setItem: () => { throw new Error('quota'); } };
    expect(() => enqueueOrder(scope, path, body, storage)).toThrow('quota');
  });
  it('stores independent operations under separate atomic keys', async () => {
    enqueueOrder(scope, path, body);
    enqueueOrder(scope, path, { ...body, idempotency_key: 'two' });
    const api = { get: vi.fn().mockResolvedValue({ data: scope }), post: vi.fn().mockResolvedValue({ data: { order_id: 'o1' } }) };
    await sendQueuedOrder(scope, 'one', api);
    expect(readQueue(scope).map(row => row.id)).toEqual(['two']);
  });
});
