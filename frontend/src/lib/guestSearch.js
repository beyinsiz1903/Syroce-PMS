// Shared guest lookup helpers for reservation forms.
const digitsOf = (value) => String(value || '').replace(/\D/g, '');

// Turkish-aware folding: "ŞİRİN Işık" and "sirin isik" must compare equal.
export const foldGuestText = (value) => String(value || '')
  .toLocaleLowerCase('tr-TR')
  .replace(/ı/g, 'i')
  .normalize('NFD')
  .replace(/[\u0300-\u036f]/g, '')
  .replace(/\s+/g, ' ')
  .trim();

export function matchLocalGuests(guests, query, limit = 10) {
  const text = foldGuestText(query);
  if (text.length < 2) return [];
  const words = text.split(' ');
  const digits = digitsOf(query);
  const phoneLike = digits.length >= 4 && !/[a-zçğıöşü@]/i.test(String(query));
  return (Array.isArray(guests) ? guests : []).filter((guest) => {
    if (!guest?.id) return false;
    const name = foldGuestText(guest.name);
    if (name && words.every((word) => name.includes(word))) return true;
    if (foldGuestText(guest.email).includes(text)) return true;
    return phoneLike && digitsOf(guest.phone).includes(digits);
  }).slice(0, limit);
}

// Server rows come first (they are the full directory); already loaded guests
// only fill the gaps, so a failed or late search never hides a known guest.
export function mergeGuestResults(serverRows, localRows, limit = 10) {
  const byId = new Map();
  for (const guest of [...(Array.isArray(serverRows) ? serverRows : []), ...(localRows || [])]) {
    if (guest?.id && !byId.has(guest.id)) byId.set(guest.id, guest);
  }
  return [...byId.values()].slice(0, limit);
}
