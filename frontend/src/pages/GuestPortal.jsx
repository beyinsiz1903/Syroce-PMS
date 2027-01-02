import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import axios from 'axios';
import { toast } from 'sonner';
import { Award, CheckCircle, Hotel, LogOut, MapPin, MessageCircle, Phone, QrCode, Send, Sparkles } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Label } from '@/components/ui/label';
import { Textarea } from '@/components/ui/textarea';
import GuestMessaging from '@/components/GuestMessaging';
import { cachedTenantCurrency, formatCurrency } from '@/lib/currency';
import { errorMessage } from '@/utils/errorMessage';
import { guestDate, useGuestText } from '@/utils/guestText';

const REQUEST_KINDS = ['housekeeping', 'maintenance', 'concierge', 'other'];
const ARRIVING = ['confirmed', 'guaranteed'];

const Fact = ({ label, children }) => (
  <div>
    <dt className="text-xs text-muted-foreground">{label}</dt>
    <dd className="font-medium">{children}</dd>
  </div>
);

const Requests = ({ booking }) => {
  const g = useGuestText();
  const [kind, setKind] = useState('housekeeping');
  const [details, setDetails] = useState('');
  const [sent, setSent] = useState([]);
  const [busy, setBusy] = useState(false);
  const load = useCallback(
    () => axios.get(`/guest/requests/${booking.id}`).then(({ data }) => setSent(data.requests || [])).catch(() => {}),
    [booking.id],
  );
  useEffect(() => { load(); }, [load]);
  const submit = async event => {
    event.preventDefault();
    setBusy(true);
    try {
      await axios.post('/guest/request', null, { params: { booking_id: booking.id, request_type: kind, description: details.trim() } });
      toast.success(g('sent'));
      setDetails('');
      await load();
    } catch (error) {
      toast.error(errorMessage(error.response?.data?.detail) || g('failed'));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="space-y-4">
      <form onSubmit={submit} className="space-y-3">
        <div className="space-y-1.5">
          <Label htmlFor="request-kind">{g('requestKind')}</Label>
          <select id="request-kind" value={kind} onChange={event => setKind(event.target.value)}
            className="w-full rounded-md border border-input bg-background p-2 text-sm">
            {REQUEST_KINDS.map(value => <option key={value} value={value}>{g(value)}</option>)}
          </select>
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="request-details">{g('details')}</Label>
          <Textarea id="request-details" value={details} onChange={event => setDetails(event.target.value)} minLength={2} maxLength={1000} required />
        </div>
        <Button type="submit" className="w-full" disabled={busy}><Send className="mr-2 h-4 w-4" />{g('send')}</Button>
      </form>
      {sent.length > 0 && <div className="space-y-2">
        <h3 className="text-sm font-semibold">{g('yourRequests')}</h3>
        <ul className="max-h-56 space-y-2 overflow-y-auto">
          {sent.map(request => <li key={request.id} className="flex items-start justify-between gap-3 rounded-md border border-border p-2 text-sm">
            <span>{request.description}</span>
            <Badge variant="secondary">{g(`state_${request.status}`)}</Badge>
          </li>)}
        </ul>
      </div>}
    </div>
  );
};

const GuestPortal = ({ user, onLogout }) => {
  const g = useGuestText();
  const { i18n } = useTranslation();
  const navigate = useNavigate();
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState(false);
  const [points, setPoints] = useState(0);
  const [panel, setPanel] = useState(null);
  const day = value => guestDate(value, i18n.language);

  const load = useCallback(async () => {
    setFailed(false);
    try {
      // The first call also settles which hotel the rest of the portal shows.
      const bookings = await axios.get('/guest/bookings');
      setData(bookings.data);
      axios.get('/guest/loyalty').then(response => setPoints(response.data.total_points || 0)).catch(() => {});
    } catch {
      setFailed(true);
    }
  }, []);
  useEffect(() => { load(); }, [load]);

  const act = (booking, next) => async () => {
    try {
      if (booking.tenant_id !== data.hotel_id) {
        await axios.post(`/guest/hotels/${booking.tenant_id}/open`);
        setData(current => ({ ...current, hotel_id: booking.tenant_id }));
      }
      next();
    } catch (error) {
      toast.error(errorMessage(error.response?.data?.detail) || g('failed'));
    }
  };

  const stay = booking => {
    const inHouse = booking.status === 'checked_in';
    const arriving = ARRIVING.includes(booking.status);
    return <Card key={booking.id} data-testid={`guest-stay-${booking.id}`}>
      <CardHeader>
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <CardTitle className="text-lg">{booking.hotel?.property_name}</CardTitle>
            {booking.hotel?.address && <CardDescription className="mt-1 flex items-center gap-1"><MapPin className="h-3.5 w-3.5" />{booking.hotel.address}</CardDescription>}
            {booking.hotel?.phone && <a href={`tel:${booking.hotel.phone}`} className="mt-1 flex items-center gap-1 text-sm underline-offset-4 hover:underline"><Phone className="h-3.5 w-3.5" />{booking.hotel.phone}</a>}
          </div>
          <Badge variant={inHouse ? 'default' : 'secondary'}>{g(`status_${booking.status}`)}</Badge>
        </div>
      </CardHeader>
      <CardContent className="space-y-4">
        <dl className="grid grid-cols-2 gap-3 text-sm sm:grid-cols-3">
          <Fact label={g('arrival')}>{day(booking.check_in)}</Fact>
          <Fact label={g('departure')}>{day(booking.check_out)}</Fact>
          <Fact label={g('room')}>{inHouse && `${booking.room?.room_number} · `}{booking.room?.room_type}</Fact>
          <Fact label={g('guests')}>{booking.guests_count}</Fact>
          <Fact label={g('total')}>{formatCurrency(booking.total_amount, booking.currency || cachedTenantCurrency())}</Fact>
          <Fact label={g('reservationNo')}>{booking.confirmation_number}</Fact>
        </dl>
        <div className="flex flex-wrap gap-2">
          {arriving && !booking.online_checkin_completed && booking.can_checkin &&
            <Button onClick={act(booking, () => navigate(`/guest/checkin/${booking.id}`))}>{g('online')}</Button>}
          {inHouse && <Button onClick={act(booking, () => navigate(`/guest/digital-key/${booking.id}`))}><QrCode className="mr-2 h-4 w-4" />{g('key')}</Button>}
          {inHouse && <Button variant="outline" onClick={act(booking, () => setPanel({ kind: 'ask', booking }))}><Send className="mr-2 h-4 w-4" />{g('ask')}</Button>}
          {(inHouse || arriving) && <Button variant="outline" onClick={act(booking, () => navigate(`/guest/upsell/${booking.id}`))}><Sparkles className="mr-2 h-4 w-4" />{g('extras')}</Button>}
          {booking.can_communicate && <Button variant="outline" onClick={act(booking, () => setPanel({ kind: 'message', booking }))}><MessageCircle className="mr-2 h-4 w-4" />{g('message')}</Button>}
        </div>
        {arriving && booking.online_checkin_completed && <p className="flex items-center gap-2 text-sm text-muted-foreground"><CheckCircle className="h-4 w-4" />{g('onlineDone')}</p>}
        {arriving && !booking.online_checkin_completed && !booking.can_checkin && <p className="text-sm text-muted-foreground">{g('onlineOpens')}</p>}
      </CardContent>
    </Card>;
  };

  return (
    <div className="min-h-screen bg-background text-foreground">
      <header className="border-b border-border">
        <div className="mx-auto flex max-w-3xl items-center justify-between gap-3 p-4">
          <span className="flex items-center gap-2 font-semibold"><Hotel className="h-5 w-5 text-primary" />{g('portalTitle')}</span>
          <Button variant="outline" size="sm" onClick={onLogout} data-testid="guest-logout"><LogOut className="mr-2 h-4 w-4" />{g('signOut')}</Button>
        </div>
      </header>
      <main className="mx-auto max-w-3xl space-y-8 p-4">
        <div>
          <h1 className="text-2xl font-bold">{g('hello')}, {user.name}</h1>
          <p className="text-sm text-muted-foreground">{user.email}</p>
        </div>
        {failed && <div role="alert" className="space-y-3"><p>{g('loadFailed')}</p><Button onClick={load}>{g('retry')}</Button></div>}
        {!failed && !data && <p role="status">{g('wait')}</p>}
        {data && <>
          <section className="space-y-3">
            <h2 className="text-lg font-semibold">{g('current')}</h2>
            {data.active_bookings.map(stay)}
            {data.active_bookings.length === 0 && <Card><CardContent className="space-y-1 pt-6">
              <p>{g('none')}</p><p className="text-sm text-muted-foreground">{g('noneHint')}</p>
            </CardContent></Card>}
          </section>
          {points > 0 && <p className="flex items-center gap-2"><Award className="h-5 w-5 text-primary" />{g('points')}: <strong>{points}</strong></p>}
          {data.past_bookings.length > 0 && <section className="space-y-3">
            <h2 className="text-lg font-semibold">{g('past')}</h2>
            <ul className="divide-y divide-border rounded-md border border-border">
              {data.past_bookings.map(booking => <li key={booking.id} className="flex flex-wrap justify-between gap-2 p-3 text-sm">
                <span><strong>{booking.hotel?.property_name}</strong><br />{day(booking.check_in)} – {day(booking.check_out)}</span>
                <span className="text-muted-foreground">{g(`status_${booking.status}`)}</span>
              </li>)}
            </ul>
          </section>}
        </>}
      </main>
      <Dialog open={Boolean(panel)} onOpenChange={open => !open && setPanel(null)}>
        <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle>{g(panel?.kind === 'message' ? 'message' : 'ask')}</DialogTitle>
            <DialogDescription>{panel?.booking.hotel?.property_name}</DialogDescription>
          </DialogHeader>
          {panel?.kind === 'ask' && <Requests booking={panel.booking} />}
          {panel?.kind === 'message' && <GuestMessaging user={user} bookingId={panel.booking.id} isStaff={false} />}
        </DialogContent>
      </Dialog>
    </div>
  );
};

export default GuestPortal;
