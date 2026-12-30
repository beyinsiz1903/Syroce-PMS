import { useEffect, useState } from 'react';
import axios from 'axios';
import { useNavigate } from 'react-router-dom';
import { Button } from '@/components/ui/button';
import SetupNotice from '@/components/SetupNotice';

/** WhatsApp ayar kartında "Facebook ile Bağlan" yolunun durumunu söyler. */
export default function WhatsAppFastSetupHint() {
  const navigate = useNavigate();
  const [available, setAvailable] = useState(null);

  useEffect(() => {
    let active = true;
    Promise.resolve(axios.get('/whatsapp/oauth-config'))
      .then((res) => { if (active && typeof res?.data?.available === 'boolean') setAvailable(res.data.available); })
      .catch(() => { /* durum bilinmiyorsa yanlış bilgi yerine hiçbir şey gösterme */ });
    return () => { active = false; };
  }, []);

  if (available === null) return null;

  return (
    <div className="mb-4">
      {available ? (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-200 bg-slate-50 p-3 text-sm text-slate-700">
          <span>Numaranızı Facebook hesabınızla da bağlayabilirsiniz.</span>
          <Button variant="outline" size="sm" onClick={() => navigate('/ai-whatsapp-concierge')}>
            Facebook ile Bağlan ekranını aç
          </Button>
        </div>
      ) : (
        <SetupNotice
          testId="messaging-whatsapp-fast-setup"
          title="“Facebook ile Bağlan” bu sunucuda kapalı"
          missing={['FACEBOOK_APP_ID', 'FACEBOOK_APP_SECRET']}
          where="Syroce sunucusunun ortam ayarları; sunucuyu yöneten kişi ekler."
          now="Numaranızı aşağıdaki alanları doldurarak el ile bağlayabilirsiniz."
        />
      )}
    </div>
  );
}
