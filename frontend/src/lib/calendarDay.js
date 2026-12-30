// Takvim günleri (YYYY-MM-DD) an değil gündür: saat dilimi çevrilmeden ve
// tarayıcının dilinden bağımsız olarak gün.ay.yıl biçiminde gösterilir.
const DAY = /^(\d{4})-(\d{2})-(\d{2})/;

export function formatCalendarDay(value) {
  const match = DAY.exec(String(value || ''));
  return match ? `${match[3]}.${match[2]}.${match[1]}` : '—';
}
