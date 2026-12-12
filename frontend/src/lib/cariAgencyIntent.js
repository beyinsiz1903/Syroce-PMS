// Keep uncertain receivable operations stable across retry and reload.
export function submitCariAgencyIntent(tenantId, sourceId, payload, send) {
  return submitCariIntent('agency', tenantId, sourceId, payload, send);
}

export function submitCariReconciliationIntent(tenantId, accountId, payload, send) {
  return submitCariIntent('reconciliation', tenantId, accountId, payload, send);
}

async function submitCariIntent(operation, tenantId, accountId, payload, send) {
  if (!tenantId || !accountId) throw new Error('İşlem için tesis ve cari hesap doğrulanamadı.');
  const key = `pms:cari-${operation}-intent:v1:${tenantId}:${accountId}`;
  const fingerprint = JSON.stringify(payload);
  let intent;
  try {
    intent = JSON.parse(sessionStorage.getItem(key) || 'null');
    if (intent && intent.fingerprint !== fingerprint) {
      throw new Error('Önceki cari işlemin sonucu belirsiz. Önce aynı bilgilerle tekrar deneyin ve hesapları yenileyin.');
    }
    if (!intent) {
      intent = { fingerprint, body: { ...payload, request_id: crypto.randomUUID() } };
      sessionStorage.setItem(key, JSON.stringify(intent));
    }
  } catch (error) {
    throw new Error(error.message || 'İşlem anahtarı saklanamadığı için işlem gönderilemedi.');
  }
  let result;
  try {
    result = await send(intent.body);
  } catch (error) {
    if ([400, 401, 403, 404, 422].includes(error.response?.status)) sessionStorage.removeItem(key);
    throw error;
  }
  try { sessionStorage.removeItem(key); } catch { /* retain UUID for safe replay */ }
  return result;
}
