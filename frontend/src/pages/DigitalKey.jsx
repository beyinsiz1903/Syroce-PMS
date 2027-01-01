import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import axios from 'axios';
import { toast } from 'sonner';
import { ArrowLeft, Key, RefreshCw } from 'lucide-react';
import QRCode from 'qrcode';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { useGuestText } from '@/utils/guestText';

const DigitalKey = ({ bookingId }) => {
  const g = useGuestText();
  const { i18n } = useTranslation();
  const navigate = useNavigate();
  const [key, setKey] = useState(null);
  const [image, setImage] = useState('');
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    try {
      const { data } = await axios.get(`/guest/digital-key/${bookingId}`);
      const code = { key_id: data.key_id, room_number: data.room_number, guest_id: data.guest_id, expires_at: data.expires_at };
      if (data.token) code.token = data.token;
      setImage(await QRCode.toDataURL(JSON.stringify(code), { width: 300, margin: 2 }));
      setKey(data);
    } catch {
      setKey(null);
    } finally {
      setLoading(false);
    }
  }, [bookingId]);
  useEffect(() => { load(); }, [load]);

  const refresh = async () => {
    setLoading(true);
    try {
      await axios.post(`/guest/digital-key/${bookingId}/refresh`);
    } catch {
      toast.error(g('failed'));
    }
    await load();
  };

  return (
    <main className="mx-auto min-h-screen max-w-md space-y-4 bg-background p-4 text-foreground">
      <Button variant="outline" onClick={() => navigate('/guest-portal')}><ArrowLeft className="mr-2 h-4 w-4" />{g('back')}</Button>
      {loading && <p role="status">{g('wait')}</p>}
      {!loading && !key && <Card><CardContent className="space-y-2 py-10 text-center">
        <Key className="mx-auto h-12 w-12 text-muted-foreground" />
        <p>{g('keyMissing')}</p>
        <p className="text-sm text-muted-foreground">{g('keyMissingHint')}</p>
      </CardContent></Card>}
      {!loading && key && <Card>
        <CardHeader><CardTitle className="text-center">{g('key')}</CardTitle></CardHeader>
        <CardContent className="space-y-4 text-center">
          <p>{g('room')} <strong className="block text-4xl">{key.room_number}</strong></p>
          <img src={image} alt={g('key')} className="mx-auto h-64 w-64 rounded-md" />
          <p>{g('keyUse')}</p>
          <p className="text-sm text-muted-foreground">{g('validUntil')}: {new Date(key.expires_at).toLocaleString(i18n.language)}</p>
          <Button variant="outline" onClick={refresh}><RefreshCw className="mr-2 h-4 w-4" />{g('refresh')}</Button>
          <p className="text-xs text-muted-foreground">{g('keySecret')}</p>
        </CardContent>
      </Card>}
    </main>
  );
};

export default DigitalKey;
