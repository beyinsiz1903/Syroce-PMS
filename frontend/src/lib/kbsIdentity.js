import { toast } from 'sonner';

export const emptyKbsIdentity = () => ({ nationality: 'TR', id_type: 'tc_kimlik', id_number: '', passport_number: '', birth_date: '', gender: '' });
export const kbsFieldLabels = { id_number: 'Kimlik numarası', id_number_invalid: '11 haneli kimlik numarası', passport_number: 'Pasaport numarası', nationality: 'Uyruk', guest_name: 'Ad ve soyad', birth_date: 'Doğum tarihi', birth_date_invalid: 'Geçerli doğum tarihi', gender: 'Cinsiyet' };
export function kbsIdentityMissing(value, name) {
  const missing = [];
  const domestic = ['TR', 'TC', 'TUR', 'TURKIYE'].includes(String(value.nationality || '').trim().toUpperCase());
  if (!value.nationality?.trim()) missing.push('nationality');
  if (domestic || value.id_type === 'foreign_identity_card') {
    if (!/^\d{11}$/.test(value.id_number?.trim() || '')) missing.push('id_number_invalid');
  } else {
    if (!value.passport_number?.trim()) missing.push('passport_number');
    if (String(name || '').trim().split(/\s+/).length < 2) missing.push('guest_name');
    const date = new Date(value.birth_date);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(value.birth_date || '') || !Number.isFinite(date.getTime()) || date.toISOString().slice(0, 10) !== value.birth_date || date > new Date()) missing.push('birth_date_invalid');
    if (!['M', 'F'].includes(value.gender)) missing.push('gender');
  }
  return missing;
}

// A reservation can be taken without an ID; the ID is completed at check-in.
// Only values the operator actually typed are validated here.
export function kbsIdentityInvalid(value) {
  const invalid = [];
  const domestic = ['TR', 'TC', 'TUR', 'TURKIYE'].includes(String(value.nationality || '').trim().toUpperCase());
  const idNumber = value.id_number?.trim() || '';
  if (idNumber && (domestic || value.id_type === 'foreign_identity_card') && !/^\d{11}$/.test(idNumber)) invalid.push('id_number_invalid');
  if (value.birth_date) {
    const date = new Date(value.birth_date);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(value.birth_date) || !Number.isFinite(date.getTime())
      || date.toISOString().slice(0, 10) !== value.birth_date || date > new Date()) invalid.push('birth_date_invalid');
  }
  return invalid;
}

// Untouched form defaults (nationality TR, T.C. card) are not guest facts:
// nothing is written until the operator enters something.
export function kbsIdentityPayload(value) {
  const defaults = emptyKbsIdentity();
  const touched = Object.keys(defaults).some((key) => String(value?.[key] ?? '').trim() !== defaults[key]);
  if (!touched) return {};
  return Object.fromEntries(Object.entries(value)
    .map(([key, entry]) => [key, String(entry ?? '').trim()])
    .filter(([, entry]) => entry));
}

// Check-in succeeds even when the KBS notification could not be prepared.
// Say so at once: otherwise the missing identity is noticed too late.
export function kbsCheckinWarning(response) {
  const data = response?.data ?? response ?? {};
  const missing = Array.isArray(data.kbs_missing_fields) ? data.kbs_missing_fields : [];
  const unregistered = Number(data.kbs_unregistered_occupants) || 0;
  if (!missing.length && !unregistered) return null;
  const parts = [];
  if (missing.length) parts.push(`Eksik: ${[...new Set(missing.map((field) => kbsFieldLabels[field] || 'Misafir bilgisi'))].join(', ')}`);
  if (unregistered) parts.push(`${unregistered} konaklayanın kaydı yok`);
  return `KBS bildirimi eksik kaldı. ${parts.join('. ')}.`;
}

// The same gaps, asked before the check-in is confirmed.
export function kbsReadinessNotice(readiness) {
  if (!readiness || readiness.ready || !Array.isArray(readiness.guests)) return null;
  const warning = kbsCheckinWarning({
    kbs_missing_fields: readiness.guests.flatMap((guest) => guest.missing_fields || []),
    kbs_unregistered_occupants: readiness.unregistered_occupants,
  });
  return warning && `KBS bilgileri tamam değil. ${warning.replace('KBS bildirimi eksik kaldı. ', '')} Vazgeçip önce tamamlayabilir ya da girişi yapıp bildirimi sonra tamamlayabilirsiniz.`;
}

export function warnKbsAfterCheckin(response) {
  const message = kbsCheckinWarning(response);
  if (message) toast.warning(message, { duration: 12000 });
  return message;
}
