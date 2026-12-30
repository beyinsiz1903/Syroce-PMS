// Prefill a reservation line from the room's own nightly price.
// An amount the operator typed, picked from a plan or accepted as a revenue
// quote is marked 'manual' and is never overwritten. A nightly rate the operator
// entered is marked 'nightly': the rate stays, the total follows the dates.
export const isManualPrice = (line) => line?.price_source === 'manual'
  || (!['room', 'nightly'].includes(line?.price_source) && (Number(line?.total_amount) > 0 || Number(line?.base_rate) > 0));

const toMoney = (value) => Math.round(value * 100) / 100;

// With per-person pricing only the nightly base is ours: the occupancy rule owns
// the total, so rewriting it here would make the two fight on every render.
export function applyRoomPrice(line, { room, nights, currency, tenantCurrency, perPerson = false }) {
  if (isManualPrice(line)) return line;
  if (line?.price_source === 'nightly') {
    const total = toMoney((Number(line.base_rate) || 0) * Math.max(0, nights || 0));
    return perPerson || line.total_amount === total ? line : { ...line, total_amount: total };
  }
  const nightly = Number(room?.base_price);
  const sameCurrency = !currency || !tenantCurrency
    || String(currency).toUpperCase() === String(room?.currency || tenantCurrency).toUpperCase();
  if (!room || !(nights > 0) || !(nightly > 0) || !sameCurrency) {
    // A price that came from another room, date range or currency must not linger.
    return line?.price_source === 'room'
      ? { ...line, base_rate: 0, total_amount: 0, price_source: null }
      : line;
  }
  const total = perPerson ? line.total_amount : toMoney(nightly * nights);
  if (line.price_source === 'room' && line.base_rate === nightly && line.total_amount === total) return line;
  return { ...line, base_rate: nightly, total_amount: total, price_source: 'room' };
}

export function roomPriceTotal(room, nights) {
  const nightly = Number(room?.base_price);
  return nightly > 0 && nights > 0 ? toMoney(nightly * nights) : null;
}
