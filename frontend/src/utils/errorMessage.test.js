import { describe, expect, it } from 'vitest';
import { errorMessage } from './errorMessage';

describe('displayed API errors', () => {
  it('names invalid fields while preserving the structured API response', () => {
    const detail = [{ loc: ['body', 'name'], msg: 'Field required' }];
    expect(errorMessage(detail, 'tr-TR')).toBe('Ad: Bu alan zorunludur.');
    expect(detail[0].msg).toBe('Field required');
    expect(errorMessage(detail, 'en')).toBe('Field required');
  });

  it('drops the technical prefix of validation reasons', () => {
    expect(errorMessage('Value error, Kaynak/hedef veya tarih aralığı geçersiz', 'tr')).toBe('Kaynak/hedef veya tarih aralığı geçersiz');
    expect(errorMessage([{ loc: ['body'], msg: 'Value error, customer_tax_number must be 10 digits (VKN) or 11 digits (TCKN)' }], 'tr'))
      .toBe('Vergi numarası 10, T.C. kimlik numarası 11 haneli olmalıdır.');
  });

  it('translates display prefixes, constraints and HTTP errors', () => {
    expect(errorMessage('İşlem Hatası: Room not found', 'tr')).toBe('İşlem tamamlanamadı. Oda bulunamadı.');
    expect(errorMessage('Input should be greater than or equal to 15', 'tr')).toContain('en az 15');
    expect(errorMessage('Request failed with status code 422', 'tr')).toBe('Girilen bilgileri kontrol edin.');
  });

  it('keeps unknown server details and original English messages', () => {
    expect(errorMessage('Özel açıklama 123', 'tr')).toBe('Özel açıklama 123');
    expect(errorMessage('Room not found', 'en')).toBe('Room not found');
  });
});
