import { useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import axios from 'axios';
import { toast } from 'sonner';
import { ArrowLeft, CheckCircle } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Textarea } from '@/components/ui/textarea';
import { errorMessage } from '@/utils/errorMessage';
import { guestDate, useGuestText } from '@/utils/guestText';

const FIELDS = [
  ['estimated_arrival_time', 'arrivalTime', 'time'],
  ['mobile_number', 'mobile', 'tel'],
  ['nationality', 'nationality', 'text'],
];

// Pre-registration only. The guest is checked in by reception, who sees the ID.
const GuestCheckin = () => {
  const { bookingId } = useParams();
  const navigate = useNavigate();
  const g = useGuestText();
  const { i18n } = useTranslation();
  const [booking, setBooking] = useState(null);
  const [problem, setProblem] = useState('');
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);
  const [form, setForm] = useState({ estimated_arrival_time: '', mobile_number: '', nationality: '', special_requests: '', signature_text: '', signature_consent: false });
  const set = (key, value) => setForm(current => ({ ...current, [key]: value }));

  useEffect(() => {
    let live = true;
    Promise.all([axios.get(`/guest/bookings/${bookingId}`), axios.get(`/checkin/online/${bookingId}`)])
      .then(([stay, status]) => {
        if (!live) return;
        setBooking(stay.data);
        setDone(Boolean(status.data.completed));
        setForm(current => ({ ...current, mobile_number: stay.data.guest?.phone || '' }));
      })
      .catch(error => live && setProblem(errorMessage(error.response?.data?.detail) || g('loadFailed')));
    return () => { live = false; };
  }, [bookingId, g]);

  const submit = async event => {
    event.preventDefault();
    setBusy(true);
    try {
      const filled = Object.fromEntries(Object.entries(form).filter(([, value]) => value !== ''));
      await axios.post('/checkin/online', { booking_id: bookingId, ...filled });
      setDone(true);
    } catch (error) {
      toast.error(errorMessage(error.response?.data?.detail) || g('failed'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <main className="mx-auto min-h-screen max-w-xl space-y-4 bg-background p-4 text-foreground">
      <Button variant="outline" onClick={() => navigate('/guest-portal')}><ArrowLeft className="mr-2 h-4 w-4" />{g('back')}</Button>
      {problem && <p role="alert">{problem}</p>}
      {!problem && !booking && <p role="status">{g('wait')}</p>}
      {booking && <Card>
        <CardHeader>
          <CardTitle>{g(done ? 'onlineDone' : 'online')}</CardTitle>
          <CardDescription>{booking.hotel?.property_name} · {guestDate(booking.check_in, i18n.language)} – {guestDate(booking.check_out, i18n.language)}</CardDescription>
        </CardHeader>
        <CardContent>
          {done ? <p className="flex gap-2" data-testid="guest-checkin-done"><CheckCircle className="h-5 w-5 shrink-0 text-primary" />{g('checkinDone')}</p>
            : <form onSubmit={submit} className="space-y-4">
              <p className="text-sm text-muted-foreground">{g('checkinIntro')}</p>
              {FIELDS.map(([key, label, type]) => <div key={key} className="space-y-1.5">
                <Label htmlFor={key}>{g(label)}</Label>
                <Input id={key} type={type} value={form[key]} onChange={event => set(key, event.target.value)} required={key === 'mobile_number'} />
              </div>)}
              <div className="space-y-1.5">
                <Label htmlFor="special_requests">{g('special')}</Label>
                <Textarea id="special_requests" value={form.special_requests} onChange={event => set('special_requests', event.target.value)} maxLength={1000} />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="signature_text">{g('signature')}</Label>
                <Input id="signature_text" value={form.signature_text} onChange={event => set('signature_text', event.target.value)} required />
              </div>
              <label className="flex items-start gap-2 text-sm">
                <input type="checkbox" className="mt-1" checked={form.signature_consent} onChange={event => set('signature_consent', event.target.checked)} required />
                <span>{g('consent')}</span>
              </label>
              <Button type="submit" className="w-full" disabled={busy}>{g(busy ? 'wait' : 'submitCheckin')}</Button>
            </form>}
        </CardContent>
      </Card>}
    </main>
  );
};

export default GuestCheckin;
