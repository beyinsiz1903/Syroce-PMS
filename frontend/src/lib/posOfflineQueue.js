// Only order lines are queued. No guest data, tokens, signatures or payments.
export const queueKey = scope => `pos-orders-v1:${encodeURIComponent(scope.tenant_id)}:${encodeURIComponent(scope.actor_id)}`;
const rowKey = (scope, id) => `${queueKey(scope)}:${id}`;
const retryableCodes = new Set([408, 425, 429]);
const retryableOrderCodes = new Set([401, ...retryableCodes]);
const resultKey = (scope, id) => `pos-order-result:${rowKey(scope, id)}`;

export function readQueue(scope, storage = localStorage) {
  const prefix = queueKey(scope) + ':';
  const rows = [];
  for (let i = 0; i < storage.length; i++) {
    const key = storage.key(i);
    if (!key?.startsWith(prefix)) continue;
    const row = JSON.parse(storage.getItem(key));
    if (!row?.id || !row.body || !/^\/pos\/v2\/orders(?:\/[^/]+\/items)?$/.test(row.path)) {
      throw new Error('Sipariş kuyruğu okunamadı. Cihaz verilerini silmeden destek alın.');
    }
    const result = JSON.parse(storage.getItem(resultKey(scope, row.id)) ?? 'null');
    rows.push(result ? { ...row, state: result.state, error: result.error } : row);
  }
  return rows.sort((a, b) => a.created_at.localeCompare(b.created_at));
}
function saveRow(scope, row, storage) {
  // One atomic storage key per operation: different tabs cannot overwrite
  // each other's queues with a stale read/modify/write of a shared array.
  storage.setItem(rowKey(scope, row.id), JSON.stringify(row));
}
export function removeQueuedOrder(scope, id, storage = localStorage) {
  storage.removeItem(rowKey(scope, id));
  storage.removeItem(resultKey(scope, id));
}
export function enqueueOrder(scope, path, body, storage = localStorage) {
  const rows = readQueue(scope, storage);
  const prior = rows.find(row => row.id === body.idempotency_key);
  if (prior) {
    if (prior.path !== path || JSON.stringify(prior.body) !== JSON.stringify(body)) {
      throw new Error('Önce bekleyen siparişi çözümleyin; aynı anahtarla değişik sipariş gönderilemez.');
    }
    return prior;
  }
  if (rows.length >= 100) throw new Error('Kuyruk dolu. Önce bekleyen siparişleri gönderin.');
  const row = { id: body.idempotency_key, path, body, state: 'pending', created_at: new Date().toISOString() };
  saveRow(scope, row, storage);
  return row;
}
export async function sendQueuedOrder(scope, id, api, storage = localStorage) {
  // Verify the active server identity before EVERY replay, including after login changes.
  const identity = (await api.get('/pos/v2/session')).data;
  if (queueKey(identity) !== queueKey(scope)) throw new Error('Oturum değişti. Bu kuyruk başka kullanıcıya ait.');
  const row = readQueue(scope, storage).find(item => item.id === id);
  if (!row) return null;
  try {
    const response = await api.post(row.path, row.body);
    removeQueuedOrder(scope, id, storage);
    return response;
  } catch (error) {
    const status = error?.response?.status;
    const detail = error?.response?.data?.detail;
    // A slower failed request must never recreate an order already acknowledged
    // in another tab. Store the outcome separately from the durable order.
    const outcomeKey = resultKey(scope, id);
    storage.setItem(outcomeKey, JSON.stringify({
      state: status >= 400 && status < 500 && !retryableOrderCodes.has(status) ? 'conflict' : 'pending',
      error: typeof detail === 'string' ? detail : detail?.message || 'Sunucu onayı alınamadı. Aynı sipariş güvenli biçimde tekrar gönderilecek.',
    }));
    if (storage.getItem(rowKey(scope, id)) === null) storage.removeItem(outcomeKey);
    throw error;
  }
}


export async function recoverPendingOrders(scope, api, { onRecovered, storage = localStorage } = {}) {
  let recovered = 0;
  for (const row of readQueue(scope, storage)) {
    if (row.state === 'conflict') continue;
    try {
      const confirmed = await sendQueuedOrder(scope, row.id, api, storage);
      if (confirmed) {
        recovered += 1;
        onRecovered?.(row, confirmed);
      }
    } catch (error) {
      if (readQueue(scope, storage).find(item => item.id === row.id)?.state !== 'conflict') throw error;
    }
  }
  return recovered;
}

const checkoutPrefix = scope => `pos-checkout-check:${queueKey(scope)}:`;

export function checkoutReference(scope, storage = localStorage) {
  const prefix = checkoutPrefix(scope);
  for (let i = 0; i < storage.length; i++) {
    const key = storage.key(i);
    if (key?.startsWith(prefix)) return storage.getItem(key);
  }
  return null;
}

export function rememberCheckout(scope, orderId, storage = localStorage) {
  storage.setItem(checkoutPrefix(scope) + orderId, orderId);
}

export function forgetCheckout(scope, orderId, storage = localStorage) {
  storage.removeItem(checkoutPrefix(scope) + orderId);
}

export function isUncertainCheckout(error) {
  const status = error?.response?.status;
  return !status || status >= 500 || retryableCodes.has(status);
}
