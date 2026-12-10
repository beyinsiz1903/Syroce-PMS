const reservationStatuses = {
  confirmed: 'Onaylandı',
  checked_in: 'Giriş Yapıldı',
  completed: 'Tamamlandı',
  cancelled: 'İptal Edildi',
  no_show: 'Gelmedi',
};

export function golfStatusLabel(status) {
  return reservationStatuses[status] || 'Durum bilinmiyor';
}

export function golfDateLabel(day) {
  if (!day) return '—';
  const date = new Date(day);
  return Number.isFinite(date.getTime())
    ? date.toLocaleDateString('tr-TR', { dateStyle: 'medium', timeZone: 'UTC' })
    : '—';
}
