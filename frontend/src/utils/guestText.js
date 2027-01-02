import { useCallback } from 'react';
import { useTranslation } from 'react-i18next';

// Everything a hotel guest reads in the portal: [Turkish, English].
const TEXT = {
  portalTitle: ['Misafir portalı', 'Guest portal'],
  loginHint: ['Rezervasyonlarınızı görmek için giriş yapın.', 'Sign in to see your bookings.'],
  signupHint: ['Rezervasyonunuzda kullandığınız e-posta adresiyle kaydolun.', 'Sign up with the e-mail address on your booking.'],
  codeHint: ['E-posta adresinize gönderdiğimiz 6 haneli kodu yazın. Kod 15 dakika geçerlidir. Gelmediyse gereksiz (spam) klasörüne de bakın.', 'Enter the 6-digit code we e-mailed you. It is valid for 15 minutes. If it has not arrived, check your spam folder.'],
  name: ['Ad soyad', 'Full name'],
  email: ['E-posta', 'E-mail'],
  phoneOptional: ['Telefon (isteğe bağlı)', 'Phone (optional)'],
  password: ['Şifre', 'Password'],
  code: ['Doğrulama kodu', 'Verification code'],
  signIn: ['Giriş yap', 'Sign in'],
  sendCode: ['Doğrulama kodu gönder', 'Send verification code'],
  confirmCode: ['Doğrula ve giriş yap', 'Verify and sign in'],
  wait: ['Lütfen bekleyin…', 'Please wait…'],
  noAccount: ['Hesabınız yok mu? Kaydolun', 'No account? Sign up'],
  haveAccount: ['Zaten hesabınız var mı? Giriş yapın', 'Already have an account? Sign in'],
  staffLogin: ['Otel personeli girişi ve şifre yenileme', 'Hotel staff sign-in and password reset'],
  staffAccount: ['Bu hesap otel personeline ait. Lütfen personel girişini kullanın.', 'This is a hotel staff account. Please use the staff sign-in.'],
  failed: ['İşlem tamamlanamadı. Lütfen tekrar deneyin.', 'Something went wrong. Please try again.'],
  signOut: ['Çıkış', 'Sign out'],
  hello: ['Merhaba', 'Hello'],
  current: ['Güncel konaklamalarınız', 'Your current stays'],
  past: ['Geçmiş konaklamalar', 'Past stays'],
  none: ['Bu e-posta adresiyle güncel bir rezervasyon bulunamadı.', 'No current booking was found for this e-mail address.'],
  noneHint: ['Rezervasyonu başka bir adresle yaptıysanız otelden e-posta adresinizi güncellemesini isteyin.', 'If you booked with another address, ask the hotel to update your e-mail address.'],
  loadFailed: ['Rezervasyonlarınız yüklenemedi.', 'Your bookings could not be loaded.'],
  retry: ['Yeniden dene', 'Try again'],
  reservationNo: ['Rezervasyon no', 'Booking no'],
  arrival: ['Giriş', 'Check-in'],
  departure: ['Çıkış', 'Check-out'],
  guests: ['Kişi', 'Guests'],
  room: ['Oda', 'Room'],
  total: ['Toplam', 'Total'],
  online: ['Online check-in yap', 'Online check-in'],
  onlineDone: ['Online check-in tamamlandı', 'Online check-in completed'],
  onlineOpens: ['Online check-in, giriş günü saat 06:00’da açılır.', 'Online check-in opens at 06:00 on your arrival day.'],
  key: ['Dijital anahtar', 'Digital key'],
  ask: ['Talep gönder', 'Send a request'],
  message: ['Otele mesaj yaz', 'Message the hotel'],
  close: ['Kapat', 'Close'],
  requestKind: ['Ne istiyorsunuz?', 'What do you need?'],
  housekeeping: ['Kat hizmeti (temizlik, havlu)', 'Housekeeping (cleaning, towels)'],
  maintenance: ['Odada arıza', 'Something is broken'],
  concierge: ['Concierge (transfer, rezervasyon)', 'Concierge (transfer, bookings)'],
  other: ['Diğer', 'Other'],
  details: ['Açıklama', 'Details'],
  send: ['Gönder', 'Send'],
  sent: ['Talebiniz otele iletildi.', 'Your request was sent to the hotel.'],
  yourRequests: ['Talepleriniz', 'Your requests'],
  points: ['Sadakat puanınız', 'Your loyalty points'],
  back: ['Portala dön', 'Back to portal'],
  checkinIntro: ['Bilgilerinizi şimdi gönderin, resepsiyonda beklemeyin. Anahtarınızı kimliğinizi göstererek alırsınız.', 'Send your details now and skip the queue. Show your ID at reception to get your key.'],
  arrivalTime: ['Tahmini varış saati', 'Estimated arrival time'],
  mobile: ['Cep telefonu', 'Mobile phone'],
  nationality: ['Uyruk', 'Nationality'],
  special: ['Özel istekler', 'Special requests'],
  signature: ['İmza yerine ad soyadınız', 'Your full name as signature'],
  consent: ['Bilgilerimin doğru olduğunu onaylıyor ve konaklama kaydım için otele iletilmesini kabul ediyorum.', 'I confirm my details are correct and agree to send them to the hotel for my registration.'],
  submitCheckin: ['Online check-in’i tamamla', 'Complete online check-in'],
  checkinDone: ['Bilgileriniz otele ulaştı. Girişinizi resepsiyon tamamlayacak; lütfen kimliğinizi yanınızda bulundurun.', 'The hotel has your details. Reception will complete your check-in; please have your ID with you.'],
  keyMissing: ['Dijital anahtar henüz hazır değil', 'Digital key is not ready yet'],
  keyMissingHint: ['Resepsiyon girişinizi yapınca burada görünür.', 'It appears here once reception has checked you in.'],
  keyUse: ['Bu kodu oda kapısındaki okuyucuya gösterin.', 'Show this code to the reader on your room door.'],
  keySecret: ['Anahtar size özeldir ve çıkışınızda geçersiz olur. Başkasıyla paylaşmayın.', 'This key is yours alone and stops working at check-out. Do not share it.'],
  validUntil: ['Geçerlilik', 'Valid until'],
  refresh: ['Yenile', 'Refresh'],
  status_confirmed: ['Onaylı', 'Confirmed'],
  status_guaranteed: ['Garantili', 'Guaranteed'],
  status_pending: ['Onay bekliyor', 'Pending'],
  status_checked_in: ['Oteldesiniz', 'In house'],
  status_checked_out: ['Tamamlandı', 'Completed'],
  status_cancelled: ['İptal edildi', 'Cancelled'],
  status_no_show: ['Gelinmedi', 'No-show'],
  state_pending: ['Bekliyor', 'Waiting'],
  state_in_progress: ['İlgileniliyor', 'In progress'],
  state_completed: ['Tamamlandı', 'Done'],
  state_cancelled: ['İptal edildi', 'Cancelled'],
  extras: ['Ek hizmetler', 'Extras'],
  extrasHint: ['İstediğiniz hizmeti seçin. Otel onayladığında ücreti oda hesabınıza eklenir.', 'Choose what you would like. The price is added to your room bill once the hotel confirms.'],
  extrasNone: ['Şu anda sunulan ek hizmet yok.', 'No extras are available right now.'],
  extrasFailed: ['Ek hizmetler yüklenemedi.', 'Extras could not be loaded.'],
  extraAsk: ['Otelden iste', 'Request from the hotel'],
  extraWaiting: ['Otelin yanıtı bekleniyor', 'Waiting for the hotel'],
  extra_requested: ['Yanıt bekleniyor', 'Waiting'],
  extra_accepted: ['Onaylandı', 'Confirmed'],
  extra_rejected: ['Karşılanamadı', 'Not available'],
};

export const guestText = (key, language = 'tr') => {
  const pair = TEXT[key];
  return pair ? pair[language.startsWith('tr') ? 0 : 1] : key;
};

export const useGuestText = () => {
  const { i18n } = useTranslation();
  const language = i18n.language || 'tr';
  return useCallback(key => guestText(key, language), [language]);
};

export const guestDate = (value, language = 'tr') => {
  const [year, month, day] = String(value || '').slice(0, 10).split('-').map(Number);
  return day ? new Date(year, month - 1, day).toLocaleDateString(language, { day: 'numeric', month: 'long', year: 'numeric' }) : '-';
};
