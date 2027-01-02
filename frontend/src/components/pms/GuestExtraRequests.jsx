import { useCallback, useEffect, useState } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { formatCurrency } from '@/lib/currency';
import { errorMessage } from '@/utils/errorMessage';

// Extras that guests asked for in the portal. Shows nothing while none wait.
const GuestExtraRequests = ({ onAnswered }) => {
  const [requests, setRequests] = useState([]);
  const [busy, setBusy] = useState(null);

  const load = useCallback(
    () => axios.get('/ai/upsell/guest-requests').then(({ data }) => setRequests(data?.requests || [])).catch(() => {}),
    [],
  );
  useEffect(() => {
    load();
    const timer = setInterval(() => { if (!document.hidden) load(); }, 60000);
    return () => clearInterval(timer);
  }, [load]);

  const answer = async (request, action) => {
    setBusy(request.id);
    try {
      await axios.put(`/ai/upsell/offers/${request.id}?action=${action}`);
      toast.success(action === 'accepted' ? 'İstek onaylandı, ücret folyoya işlendi' : 'İstek reddedildi');
      onAnswered?.();
    } catch (error) {
      toast.error(errorMessage(error.response?.data?.detail) || 'İstek yanıtlanamadı');
    } finally {
      await load();
      setBusy(null);
    }
  };

  if (!requests.length) return null;
  return (
    <Card data-testid="guest-extra-requests">
      <CardHeader className="pb-3">
        <CardTitle className="text-base">Misafir istekleri ({requests.length})</CardTitle>
        <CardDescription>Onayladığınızda ücret misafirin folyosuna işlenir.</CardDescription>
      </CardHeader>
      <CardContent className="space-y-2">
        {requests.map(request => <div key={request.id} className="flex flex-wrap items-center justify-between gap-3 rounded-lg border p-3">
          <div className="min-w-0 text-sm">
            <p className="font-medium">{request.target_item}</p>
            <p className="text-muted-foreground">{request.guest_name || 'Misafir'} · Oda {request.room_number || 'atanmamış'}</p>
          </div>
          <div className="flex items-center gap-2">
            <span className="font-semibold tabular-nums">{formatCurrency(request.price, request.currency, { decimals: 2 })}</span>
            <Button size="sm" variant="outline" disabled={Boolean(busy)} onClick={() => answer(request, 'rejected')}>Reddet</Button>
            <Button size="sm" disabled={Boolean(busy)} onClick={() => answer(request, 'accepted')}>Onayla</Button>
          </div>
        </div>)}
      </CardContent>
    </Card>
  );
};

export default GuestExtraRequests;
