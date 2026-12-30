// Stored codes stay as they are; the API matches therapists and rooms on them.
export const SPA_CATEGORIES = {
  massage: 'Masaj', facial: 'Yüz bakımı', body: 'Vücut bakımı', hydro: 'Su terapisi', nail: 'Tırnak bakımı', hair: 'Saç bakımı',
};
export const SPA_ROOM_TYPES = {
  standard: 'Standart', couples: 'Çift odası', wet_room: 'Islak oda', hammam: 'Hamam', sauna: 'Sauna',
};

export const spaCategoryLabel = code => SPA_CATEGORIES[code] || code || '—';
export const spaRoomTypeLabel = code => SPA_ROOM_TYPES[code] || code || '—';
