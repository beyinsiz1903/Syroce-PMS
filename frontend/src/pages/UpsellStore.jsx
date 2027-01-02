import { useCallback, useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import axios from 'axios';
import { toast } from 'sonner';
import { ArrowLeft } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { formatCurrency } from '@/lib/currency';
import { errorMessage } from '@/utils/errorMessage';
import { useGuestText } from '@/utils/guestText';

const UpsellStore = () => {
  const g = useGuestText();
  const { i18n } = useTranslation();
  const { bookingId } = useParams();
  const navigate = useNavigate();
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const english = !(i18n.language || 'tr').startsWith('tr');
  const inLanguage = (offer, key) => (english && offer[`${key}_en`]) || offer[key];

  const load = useCallback(async () => {
    setFailed(false);
    try {
      setData((await axios.get(`/guest/upsell-offers/${bookingId}`)).data);
    } catch {
      setFailed(true);
    }
  }, [bookingId]);
  useEffect(() => { load(); }, [load]);

  const ask = async offer => {
    setBusy(true);
    try {
      await axios.post(`/guest/purchase-upsell/${bookingId}`, { offer_id: offer.id });
      toast.success(g('sent'));
      await load();
    } catch (error) {
      toast.error(errorMessage(error.response?.data?.detail) || g('failed'));
    } finally {
      setBusy(false);
    }
  };

  const offers = data?.offers || [];
  const requests = data?.purchased || [];
  const offerOf = request => offers.find(offer => offer.id === request.offer_id);
  return (
    <main className="mx-auto min-h-screen max-w-3xl space-y-6 bg-background p-4 text-foreground">
      <Button variant="ghost" onClick={() => navigate('/guest-portal')}><ArrowLeft className="mr-2 h-4 w-4" />{g('back')}</Button>
      <div>
        <h1 className="text-2xl font-bold">{g('extras')}</h1>
        <p className="text-sm text-muted-foreground">{g('extrasHint')}</p>
      </div>
      {failed && <div role="alert" className="space-y-3"><p>{g('extrasFailed')}</p><Button onClick={load}>{g('retry')}</Button></div>}
      {!failed && !data && <p role="status">{g('wait')}</p>}
      {!failed && data && <>
        {requests.length > 0 && <section className="space-y-2">
          <h2 className="text-lg font-semibold">{g('yourRequests')}</h2>
          <ul className="divide-y divide-border rounded-md border border-border">
            {requests.map(request => <li key={request.id} className="flex items-center justify-between gap-3 p-3 text-sm">
              <span>{inLanguage(offerOf(request) || {}, 'name') || request.offer_name} · {formatCurrency(request.amount, request.currency, { decimals: 2 })}</span>
              <Badge variant={request.status === 'accepted' ? 'default' : 'secondary'}>{g(`extra_${request.status}`)}</Badge>
            </li>)}
          </ul>
        </section>}
        {offers.length === 0 && <p>{g('extrasNone')}</p>}
        <div className="grid gap-4 sm:grid-cols-2">
          {offers.map(offer => {
            const waiting = requests.some(request => request.offer_id === offer.id && request.status === 'requested');
            return <Card key={offer.id} className="flex flex-col">
              <CardHeader className="flex-1">
                <CardTitle className="text-lg">{inLanguage(offer, 'name') || offer.title}</CardTitle>
                <CardDescription>{inLanguage(offer, 'description')}</CardDescription>
              </CardHeader>
              <CardContent className="space-y-3">
                <p className="text-xl font-semibold tabular-nums">{formatCurrency(offer.price, offer.currency, { decimals: 2 })}</p>
                <Button className="w-full" disabled={busy || waiting} onClick={() => ask(offer)}>{g(waiting ? 'extraWaiting' : 'extraAsk')}</Button>
              </CardContent>
            </Card>;
          })}
        </div>
      </>}
    </main>
  );
};

export default UpsellStore;
