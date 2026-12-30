import { useState } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Textarea } from '@/components/ui/textarea';
import { errorMessage } from '@/utils/errorMessage';

const ISSUE_TYPES = { plumbing: 'Su tesisatı', electrical: 'Elektrik', hvac: 'Klima / ısıtma', furniture: 'Mobilya', housekeeping_damage: 'Oda hasarı', other: 'Diğer' };

// Kat görevlisinin bildirdiği arıza teknik servisin iş emri listesine düşer.
export default function RoomIssueDialog({ open, onOpenChange, room }) {
  const [type, setType] = useState('other');
  const [description, setDescription] = useState('');
  const [photo, setPhoto] = useState(null);
  const [saving, setSaving] = useState(false);

  const submit = async (event) => {
    event.preventDefault();
    if (!description.trim() || saving) return;
    setSaving(true);
    try {
      const { data } = await axios.post('/maintenance/work-orders', {
        room_id: room.id, room_number: String(room.room_number), issue_type: type,
        description: description.trim(), source: 'housekeeping',
      });
      let photoFailed = false;
      if (photo) {
        const form = new FormData();
        form.append('file', photo);
        // İş emri kaydedildi; fotoğraf yüklenemezse arıza ikinci kez açılmasın.
        try { await axios.post(`/maintenance/work-orders/${data.id}/media`, form); } catch { photoFailed = true; }
      }
      if (photoFailed) toast.warning('Arıza bildirildi ancak fotoğraf yüklenemedi.');
      else toast.success('Arıza teknik servise bildirildi.');
      setDescription('');
      setPhoto(null);
      setType('other');
      onOpenChange(false);
    } catch (error) {
      toast.error(errorMessage(error?.response?.data?.detail || 'Arıza bildirilemedi. Yeniden deneyin.'));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Oda {room?.room_number} arıza bildirimi</DialogTitle>
          <DialogDescription>Bildirim teknik servisin iş emri listesine eklenir.</DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="space-y-3">
          <label className="block text-sm">Arıza türü
            <select className="mt-1 h-9 w-full rounded-md border bg-background px-3" value={type} onChange={(event) => setType(event.target.value)}>
              {Object.entries(ISSUE_TYPES).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
            </select>
          </label>
          <label className="block text-sm">Açıklama
            <Textarea required rows={3} value={description} onChange={(event) => setDescription(event.target.value)} />
          </label>
          <label className="block text-sm">Fotoğraf (isteğe bağlı)
            <input className="mt-1 block w-full text-sm" type="file" accept="image/*" capture="environment" onChange={(event) => setPhoto(event.target.files?.[0] || null)} />
          </label>
          <Button type="submit" className="w-full" disabled={saving || !description.trim()}>{saving ? 'Gönderiliyor...' : 'Teknik servise gönder'}</Button>
        </form>
      </DialogContent>
    </Dialog>
  );
}
