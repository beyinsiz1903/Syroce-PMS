import { renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { sonner } = vi.hoisted(() => ({ sonner: { success: vi.fn(() => 7), error: vi.fn(() => 8), dismiss: vi.fn() } }));
vi.mock('sonner', () => ({ toast: sonner }));

import { toast, useToast } from '@/hooks/use-toast';

describe('useToast', () => {
  beforeEach(() => vi.clearAllMocks());

  it('shows success and error messages in the mounted notification layer', () => {
    toast({ title: 'Mesaj gönderildi', description: 'Alıcı: Resepsiyon' });
    expect(sonner.success).toHaveBeenCalledWith('Mesaj gönderildi', { description: 'Alıcı: Resepsiyon' });
    toast({ title: 'Gönderilemedi', variant: 'destructive' });
    expect(sonner.error).toHaveBeenCalledWith('Gönderilemedi', {});
  });

  it('turns a validation error array into text instead of a raw object', () => {
    toast({ title: 'Hata', description: [{ loc: ['body', 'x'], msg: 'Geçersiz değer' }], variant: 'destructive' });
    expect(typeof sonner.error.mock.calls[0][1].description).toBe('string');
    expect(sonner.error.mock.calls[0][1].description).toContain('Geçersiz değer');
  });

  it('keeps a stable identity and updates the same notification', () => {
    const { result, rerender } = renderHook(() => useToast());
    const first = result.current;
    rerender();
    expect(result.current).toBe(first);
    const handle = first.toast({ title: 'Kaydediliyor' });
    handle.update({ title: 'Kaydedildi' });
    expect(sonner.success).toHaveBeenLastCalledWith('Kaydedildi', { id: 7 });
    handle.dismiss();
    expect(sonner.dismiss).toHaveBeenCalledWith(7);
  });
});
