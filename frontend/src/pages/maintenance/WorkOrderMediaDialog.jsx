import { useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { Camera, Video } from 'lucide-react';
import { toast } from 'sonner';

import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';

export default function WorkOrderMediaDialog({ order, onClose, t, formatDate }) {
  const endpoint = `/maintenance/work-orders/${order.id}/media`;
  const input = useRef(null);
  const [items, setItems] = useState(null);
  const [error, setError] = useState(false);
  const [mediaType, setMediaType] = useState('photo');
  const [labelMedia, setLabelMedia] = useState(true);
  const [uploading, setUploading] = useState(false);
  const [selected, setSelected] = useState(null);
  const [previewUrl, setPreviewUrl] = useState(null);
  const [previewError, setPreviewError] = useState(false);

  useEffect(() => {
    const request = new AbortController();
    axios.get(endpoint, { signal: request.signal }).then(({ data }) => {
      if (!request.signal.aborted) setItems((current) => current ?? data.items);
    }).catch(() => {
      if (!request.signal.aborted) setError(true);
    });
    return () => request.abort();
  }, [endpoint]);

  useEffect(() => {
    if (!selected || selected.storage_url) return;
    const request = new AbortController();
    let url;
    axios.get(`${endpoint}/${selected.id}`, { responseType: 'blob', signal: request.signal }).then(({ data }) => {
      if (!request.signal.aborted) {
        url = URL.createObjectURL(data);
        setPreviewUrl(url);
      }
    }).catch(() => {
      if (!request.signal.aborted) setPreviewError(true);
    });
    return () => {
      request.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [selected, endpoint]);

  const upload = async (event) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file || uploading) return;
    if (file.size > 8 * 1024 * 1024) {
      toast.error(t('media_too_large'));
      return;
    }
    setUploading(true);
    const form = new FormData();
    form.append('file', file);
    form.append('media_type', mediaType);
    form.append('photo_type', labelMedia ? (order.status === 'completed' ? 'after' : 'before') : 'general');
    try {
      const { data } = await axios.post(endpoint, form);
      setItems((current) => [data, ...(current || [])]);
      toast.success(t('media_saved'));
    } catch (error) {
      const status = error.response?.status;
      toast.error(t(status === 413 ? 'media_too_large' : status === 403 ? 'upload_denied' : status === 400 || status === 415 ? 'invalid_media' : 'upload_error'));
    } finally {
      setUploading(false);
    }
  };

  const selectMedia = (item) => {
    if (item === selected) return;
    setPreviewError(false);
    setPreviewUrl(null);
    setSelected(item);
  };

  const legacyUrl = selected?.storage_url;
  const displayUrl = typeof legacyUrl === 'string' && /^(https?:\/\/|\/(?!\/))/i.test(legacyUrl) ? legacyUrl : previewUrl;
  const Icon = mediaType === 'video' ? Video : Camera;
  return (
    <Dialog open onOpenChange={(open) => { if (!open && !uploading) onClose(); }}>
      <DialogContent className="max-h-[90dvh] w-[95vw] max-w-2xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{t('media')}</DialogTitle>
          <DialogDescription>
            {t(`issue.${order.issue_type}`, { defaultValue: t('issue.other') })}
            {' · '}
            {order.room_number ? t('room', { number: order.room_number }) : t('unassigned_room')}
          </DialogDescription>
        </DialogHeader>

        <div className="flex flex-wrap items-center gap-3 rounded-md border p-3">
          <Select value={mediaType} onValueChange={setMediaType} disabled={uploading}>
            <SelectTrigger aria-label={t('media_type')} className="w-32"><SelectValue /></SelectTrigger>
            <SelectContent>
              <SelectItem value="photo">{t('photo')}</SelectItem>
              <SelectItem value="video">{t('video')}</SelectItem>
            </SelectContent>
          </Select>
          <input ref={input} type="file" accept={mediaType === 'photo' ? 'image/jpeg,image/png,image/webp,image/gif' : 'video/mp4'}
            className="hidden" onChange={upload} data-testid="work-order-media-input" />
          <Button onClick={() => input.current?.click()} disabled={uploading || items === null}>
            <Icon aria-hidden="true" />{t(uploading ? 'uploading' : mediaType === 'photo' ? 'add_photo' : 'add_video')}
          </Button>
          <div className="flex items-center gap-2">
            <Checkbox id="work-order-media-label" checked={labelMedia} onCheckedChange={(checked) => setLabelMedia(checked === true)} />
            <Label htmlFor="work-order-media-label">{t('label_before_after')}</Label>
          </div>
          <p className="basis-full text-xs text-muted-foreground">{t('file_formats')}</p>
        </div>

        {error && <p role="alert" className="text-sm text-destructive">{t('media_load_error')}</p>}
        {!error && items === null && <p role="status" className="text-sm text-muted-foreground">{t('media_loading')}</p>}
        {items?.length === 0 && <p className="text-sm text-muted-foreground">{t('no_media')}</p>}
        {!!items?.length && (
          <ul className="divide-y rounded-md border">
            {items.map((item) => (
              <li key={item.id} className="flex flex-wrap items-center justify-between gap-2 p-3">
                <div className="space-y-1">
                  <div className="text-sm font-medium">
                    {t(item.media_type === 'video' ? 'video' : 'photo')}
                    {' · '}{t(`media_label.${item.metadata?.photo_type || 'general'}`, { defaultValue: t('media_label.general') })}
                  </div>
                  <div className="text-xs text-muted-foreground">{formatDate(item.created_at)}</div>
                </div>
                <Button variant="outline" size="sm" onClick={() => selectMedia(item)}>{t('view_media')}</Button>
              </li>
            ))}
          </ul>
        )}

        {previewError && <p role="alert" className="text-sm text-destructive">{t('preview_error')}</p>}
        {selected && !displayUrl && !previewError && (
          <p role="status" className="text-sm text-muted-foreground">{t(legacyUrl ? 'preview_error' : 'media_loading')}</p>
        )}
        {displayUrl && (
          selected.media_type === 'video'
            ? <video className="max-h-72 w-full rounded bg-muted" src={displayUrl} controls onError={() => setPreviewError(true)} />
            : <img className="max-h-72 w-full rounded bg-muted object-contain" src={displayUrl}
                alt={t('photo')} onError={() => setPreviewError(true)} />
        )}
      </DialogContent>
    </Dialog>
  );
}
