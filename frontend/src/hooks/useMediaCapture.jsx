import { useState, useCallback } from 'react';
import axios from 'axios';
import { enqueueMediaUpload } from '@/utils/offlineQueueDB';

const MEDIA_SYNC_TAG = 'sync-media-uploads';
export const ROOM_PHOTO_UPLOAD_PATH = '/housekeeping/upload-photo';

// Without background sync a queued photo would never leave the device, so the
// caller must be told that the upload failed instead.
const registerBackgroundSync = async () => {
  if (typeof window === 'undefined' || !('serviceWorker' in navigator) || !('SyncManager' in window)) return false;
  try {
    const registration = await navigator.serviceWorker.ready;
    await registration.sync.register(MEDIA_SYNC_TAG);
    return true;
  } catch (error) {
    console.warn('[MediaCapture] Sync registration failed', error);
    return false;
  }
};

const buildFileName = (file) => file?.name || `capture-${Date.now()}.${file?.type?.split('/')[1] || 'jpg'}`;

export default function useMediaCapture() {
  const [uploading, setUploading] = useState(false);

  const uploadRoomPhoto = useCallback(async ({ file, roomId, photoType = 'inspection', qualityScore, notes }) => {
    if (!file || !roomId) throw new Error('file and roomId are required');
    const fields = { room_id: roomId, photo_type: photoType };
    if (qualityScore) fields.quality_score = String(qualityScore);
    if (notes) fields.notes = notes;
    const fileName = buildFileName(file);

    setUploading(true);
    try {
      const form = new FormData();
      Object.entries(fields).forEach(([key, value]) => form.append(key, value));
      form.append('photo', file, fileName);
      const { data } = await axios.post(ROOM_PHOTO_UPLOAD_PATH, form);
      return { success: true, offlineQueued: false, photoId: data.photo_id };
    } catch (error) {
      // The server answered (wrong file, no permission): retrying cannot help.
      if (error?.response || !(await registerBackgroundSync())) throw error;
      const id = crypto.randomUUID();
      // The ServiceWorker has no access to localStorage, so it needs the token.
      const authToken = localStorage.getItem('token')?.replace('Bearer ', '') || null;
      await enqueueMediaUpload({ id, kind: 'room_photo', file, fileName, fields, authToken });
      await registerBackgroundSync();
      return { success: true, offlineQueued: true, photoId: id };
    } finally {
      setUploading(false);
    }
  }, []);

  return { uploadRoomPhoto, uploading };
}
