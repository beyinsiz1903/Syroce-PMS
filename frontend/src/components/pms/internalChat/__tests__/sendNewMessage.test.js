import { beforeEach, describe, expect, it, vi } from 'vitest';

const { post } = vi.hoisted(() => ({ post: vi.fn() }));
vi.mock('axios', () => ({ default: { post } }));
vi.mock('@/lib/dialogs', () => ({ confirmDialog: vi.fn() }));

import { sendNewMessage } from '../messageActions';

const args = (over = {}) => ({
  messageText: ' Merhaba ', priority: 'normal', recipientType: 'department', toDepartment: 'housekeeping',
  toUserId: '', recipientLabel: 'Kat Hizmetleri', setPriority: vi.fn(), setSending: vi.fn(), resetForm: vi.fn(),
  closeCompose: vi.fn(), loadInbox: vi.fn(), toast: vi.fn(), ...over,
});

describe('sendNewMessage', () => {
  // Süslü ayraç şart: vitest, beforeEach'in döndürdüğü fonksiyonu temizlik adımı sanıp çağırır.
  beforeEach(() => { post.mockReset(); });

  it('confirms with the readable recipient and closes the dialog', async () => {
    post.mockResolvedValue({ data: { delivered_to: 'department:housekeeping' } });
    const a = args();
    await sendNewMessage(a);
    expect(post).toHaveBeenCalledWith('/messaging/internal/send', null, {
      params: { message: 'Merhaba', priority: 'normal', to_department: 'housekeeping' },
    });
    expect(a.toast).toHaveBeenCalledWith({ title: 'Mesaj gönderildi', description: 'Alıcı: Kat Hizmetleri' });
    expect(a.closeCompose).toHaveBeenCalledTimes(1);
  });

  it('keeps the dialog and the text when sending fails', async () => {
    post.mockRejectedValue({ response: { status: 500, data: { detail: 'Sunucu hatası' } } });
    const a = args();
    await sendNewMessage(a);
    expect(a.closeCompose).not.toHaveBeenCalled();
    expect(a.resetForm).not.toHaveBeenCalled();
    expect(a.toast).toHaveBeenCalledWith(expect.objectContaining({ variant: 'destructive', description: 'Sunucu hatası' }));
  });
});
