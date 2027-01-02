import i18n from 'i18next';

const reasons = new Map(Object.entries({
  'Failed to assign task': 'Görev atanamadı.',
  'Error loading registration card': 'Konaklama belgesi yüklenemedi.',
  'Please enter review text': 'Değerlendirme metnini girin.',
  'Failed to import reservation': 'Rezervasyon içe aktarılamadı.',
  'Failed to load credential vault status': 'Erişim bilgilerinin durumu alınamadı.',
  'Failed to save credentials': 'Erişim bilgileri kaydedilemedi.',
  'Failed to update rollout config': 'Dağıtım ayarları güncellenemedi.',
  'Failed to load finance sync history': 'Mali kayıtların eşitleme geçmişi yüklenemedi.',
  'Failed to load ARI drift states': 'Fiyat, müsaitlik ve envanter tutarsızlıkları yüklenemedi.',
  'Failed to load ARI outbound logs': 'Fiyat, müsaitlik ve envanter gönderim kayıtları yüklenemedi.',
  'Invalid JSON config': 'Yapılandırmanın JSON biçimi geçersiz.',
  'Field required': 'Bu alan zorunludur.',
  'Not authenticated': 'Devam etmek için oturum açın.',
  'Unauthorized': 'Devam etmek için oturum açın.',
  'Forbidden': 'Bu işlem için yetkiniz yok.',
  'Permission denied': 'Bu işlem için yetkiniz yok.',
  'Not Found': 'Kayıt bulunamadı.',
  'Internal Server Error': 'Sunucu işlemi tamamlayamadı. Lütfen yeniden deneyin.',
  'Network Error': 'Sunucuya ulaşılamadı. Bağlantınızı kontrol edin.',
  'Failed to fetch': 'Sunucuya ulaşılamadı. Bağlantınızı kontrol edin.',
  'Booking not found': 'Rezervasyon bulunamadı.',
  'Reservation not found': 'Rezervasyon bulunamadı.',
  'Guest not found': 'Misafir bulunamadı.',
  'Room not found': 'Oda bulunamadı.',
  'User not found': 'Kullanıcı bulunamadı.',
  'Task not found': 'Görev bulunamadı.',
  'Folio not found': 'Folyo bulunamadı.',
  'Room is not ready for check-in': 'Oda henüz misafir girişi için hazır değil.',
  'Invalid credentials': 'Giriş bilgileri hatalı.',
  'Too Many Requests': 'Çok fazla istek gönderildi. Lütfen kısa süre sonra yeniden deneyin.',
  'Input should be a valid integer': 'Bir tam sayı girin.',
  'Input should be a valid number': 'Geçerli bir sayı girin.',
  'Input should be a valid string': 'Bir metin girin.',
  'customer_tax_number must be 10 digits (VKN) or 11 digits (TCKN)': 'Vergi numarası 10, T.C. kimlik numarası 11 haneli olmalıdır.',
  'A connector for this provider already exists on this property': 'Bu kanal için tesiste zaten bir bağlantı var.',
  'Invalid credit limit or payment terms': 'Kredi limiti ve vade sayı olmalıdır.',
  'Account name and company name are required': 'Hesap adı ve şirket adı zorunludur.',
  'Input should be a valid boolean': 'Evet veya hayır seçin.',
}));

const fieldNames = {
  name: 'Ad', email: 'E-posta', phone: 'Telefon', date: 'Tarih', amount: 'Tutar',
  room_id: 'Oda', guest_id: 'Misafir', booking_id: 'Rezervasyon', currency: 'Para birimi',
};

function translateReason(raw) {
  // Validation reasons arrive with a technical prefix.
  const message = raw.replace(/^Value error, /, '');
  const known = reasons.get(message.trim());
  if (known) return known;
  const http = message.match(/^Request failed with status code (\d{3})$/);
  if (http) {
    const statusMessages = {
      401: 'Devam etmek için oturum açın.', 403: 'Bu işlem için yetkiniz yok.',
      404: 'Kayıt bulunamadı.', 409: 'İşlem mevcut kayıtla çakışıyor.',
      422: 'Girilen bilgileri kontrol edin.', 429: 'Çok fazla istek gönderildi. Lütfen kısa süre sonra yeniden deneyin.',
    };
    return statusMessages[http[1]] || `İstek tamamlanamadı (HTTP ${http[1]}).`;
  }
  if (/^Insufficient permissions for operation: /.test(message) || message === 'PAGE_ACCESS_DENIED') return 'Bu işlem için yetkiniz yok.';
  const limit = message.match(/^Input should be (greater than or equal to|less than or equal to) (-?\d+(?:\.\d+)?)$/);
  if (limit) return `Değer en ${limit[1].startsWith('greater') ? 'az' : 'fazla'} ${limit[2]} olmalıdır.`;
  const checkout = message.match(/^Cannot check out before scheduled check-out date: business_date=([\d-]+), check_out=([\d-]+)$/);
  if (checkout) return `Planlanan çıkış tarihinden önce çıkış yapılamıyor. İş günü: ${checkout[1]}. Planlanan çıkış: ${checkout[2]}.`;
  return message;
}

// Format only display values. Callers can still branch on the original API error.
export function errorMessage(value, language = i18n.language) {
  const turkish = /^tr(?:-|$)/i.test(language || '');
  if (Array.isArray(value)) return value.map(item => errorMessage(item, language)).filter(item => typeof item === 'string').join(' · ');
  if (value && typeof value === 'object' && !value.$$typeof) {
    const reason = [value.msg, value.message, value.error].find(item => typeof item === 'string');
    if (reason) {
      const field = Array.isArray(value.loc) && fieldNames[value.loc.at(-1)];
      return (turkish && typeof field === 'string' ? field + ': ' : '') + errorMessage(reason, language);
    }
    if (typeof value.code === 'string') {
      return turkish ? `İşlem tamamlanamadı (${value.code}).` : `Operation failed (${value.code}).`;
    }
    return undefined;
  }
  if (typeof value !== 'string' || !turkish) return value;
  const prefix = value.match(/^(İşlem Hatası: |Hata: |Error: )(.+)$/s);
  if (prefix) return 'İşlem tamamlanamadı. ' + translateReason(prefix[2]);
  return translateReason(value);
}
