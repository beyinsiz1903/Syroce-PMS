import { expect, it } from 'vitest';
import { kbsReadinessNotice } from '../kbsIdentity';

it('names what is missing before check-in and stays silent when nothing is', () => {
  expect(kbsReadinessNotice({ ready: true, guests: [], unregistered_occupants: 0 })).toBeNull();
  expect(kbsReadinessNotice(undefined)).toBeNull();
  const notice = kbsReadinessNotice({ ready: false, unregistered_occupants: 1,
    guests: [{ missing_fields: ['id_number'] }, { missing_fields: ['id_number', 'nationality'] }] });
  expect(notice).toContain('KBS bilgileri tamam değil. Eksik: Kimlik numarası, Uyruk. 1 konaklayanın kaydı yok.');
  expect(notice).not.toContain('eksik kaldı');
});
