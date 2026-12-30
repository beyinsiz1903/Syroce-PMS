// Real Syroce screens captured from invented demo hotels. No guest, booking or price belongs to a real property.
// Each entry holds the file, its size, and the title and alt text per language.
// `english` replaces the file where the screen itself is available in English.
const shot = (file, height) => ({ src: `/landing/ekran-${file}.webp`, width: 1600, height });

export const pmsScreens = {
  resortCalendar: {
    ...shot('takvim-resort', 831),
    tr: ['Rezervasyon takvimi', 'Syroce rezervasyon takviminde aile odaları ile deniz manzaralı odaların iki haftalık örnek konaklamaları, satış kanalları ve giriş durumları'],
    en: ['Reservation calendar', 'Syroce reservation calendar with two weeks of sample stays, booking channels and arrival status for family and sea view rooms'],
  },
  boutiqueCalendar: {
    ...shot('takvim-butik', 891),
    tr: ['Butik otel takvimi', 'Syroce takviminde avlu ve cumbalı odaların örnek konaklamaları, gecelik fiyatları ve satış kanalları'],
    en: ['Boutique hotel calendar', 'Syroce calendar with sample stays, nightly rates and booking channels for a small boutique hotel'],
  },
  bungalowCalendar: {
    ...shot('takvim-bungalov', 891),
    tr: ['Bungalov takvimi', 'Syroce takviminde aile ve göl bungalovlarının tek tek ev bazında örnek konaklamaları ve satış kanalları'],
    en: ['Bungalow calendar', 'Syroce calendar with sample stays and booking channels for each family and lake bungalow'],
  },
  golf: {
    ...shot('golf', 1065),
    tr: ['Golf başlangıç saatleri', 'Syroce golf ekranında iki sahanın başlangıç saatleri, oyuncu sayıları ve giriş durumları'],
    en: ['Golf tee times', 'Syroce golf screen with tee times, player numbers and check-in status for two courses'],
  },
  spa: {
    ...shot('spa', 916),
    tr: ['Spa randevuları', 'Syroce spa ekranında günün randevuları, terapistleri, odaları ve oda hesabına yazılan tutarları'],
    en: ['Spa appointments', 'Syroce spa screen with the day’s appointments, therapists, rooms and amounts charged to the guest room'],
  },
  kitchen: {
    ...shot('mutfak', 1008),
    tr: ['Mutfak ekranı', 'Syroce mutfak ekranında masalara göre siparişler, bekleme süreleri ve hazırlık durumları'],
    en: ['Kitchen display', 'Syroce kitchen display with orders by table, waiting times and preparation status'],
  },
  order: {
    ...shot('adisyon', 995),
    tr: ['Garson terminali ve adisyon', 'Syroce garson terminalinde menü, masanın adisyonu, ödeme seçenekleri ve odaya yazma alanı'],
    en: ['Waiter terminal and bill', 'Syroce waiter terminal with the menu, the table’s bill, payment options and the charge to room field'],
  },
  tables: {
    ...shot('masalar', 687),
    tr: ['Restoran masaları', 'Syroce masa planında boş, dolu ve rezerve masalar ile açık adisyon tutarları'],
    en: ['Restaurant tables', 'Syroce table plan with free, occupied and reserved tables and open bill totals'],
  },
  housekeeping: {
    ...shot('kat-hizmetleri', 999),
    english: shot('kat-hizmetleri-en', 839),
    tr: ['Kat hizmetleri panosu', 'Syroce kat hizmetlerinde çıkış yapacak, konaklayan ve giriş yapacak odalar ile renkli oda durum panosu'],
    en: ['Housekeeping board', 'Syroce housekeeping view with due out, stayover and arrival rooms above a color-coded room status board'],
  },
  roomStatus: {
    ...shot('oda-durumlari', 1017),
    tr: ['Oda durumları', 'Syroce oda durumları ekranında bir butik otelin temiz, kirli ve kontrol edilmiş odaları'],
    en: ['Room status', 'Syroce room status screen with clean, dirty and inspected rooms at a boutique hotel'],
  },
  frontDesk: {
    ...shot('on-buro', 1035),
    english: shot('on-buro-en', 1035),
    tr: ['Ön büro özeti', 'Syroce ön büroda günün girişleri, çıkışları, beklenen tahsilatı, doluluğu ve VIP misafirleri'],
    en: ['Front desk summary', 'Syroce front desk with the day’s arrivals, departures, expected collections, occupancy and VIP guests'],
  },
  roomPlan: {
    ...shot('oda-plani', 1163),
    tr: ['Oda planı', 'Syroce oda planında katlara göre odalar, konaklayan misafirler ve çıkış tarihleri'],
    en: ['Room plan', 'Syroce room plan with rooms by floor, staying guests and departure dates'],
  },
};
