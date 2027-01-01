import { useState } from 'react';
import { Link } from 'react-router-dom';
import axios from 'axios';
import { toast } from 'sonner';
import { Hotel } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { errorMessage } from '@/utils/errorMessage';
import { useGuestText } from '@/utils/guestText';

const Field = ({ id, label, ...props }) => (
  <div className="space-y-1.5">
    <Label htmlFor={id}>{label}</Label>
    <Input id={id} {...props} />
  </div>
);

// Guests prove their e-mail address: that address is what ties them to a stay.
const GuestAccess = ({ onLogin }) => {
  const g = useGuestText();
  const [mode, setMode] = useState('login');
  const [form, setForm] = useState({ name: '', email: '', phone: '', password: '', code: '' });
  const [busy, setBusy] = useState(false);
  const set = key => event => setForm(current => ({ ...current, [key]: event.target.value }));
  const email = form.email.trim().toLowerCase();

  const finish = ({ data }) => onLogin(data.access_token, data.user, data.tenant, data.refresh_token);
  const steps = {
    login: async () => {
      const response = await axios.post('/auth/login', { email, password: form.password });
      if (response.data?.user?.role !== 'guest') {
        toast.error(g('staffAccount'));
        await axios.post('/auth/logout').catch(() => {});
        return;
      }
      await finish(response);
    },
    signup: async () => {
      await axios.post('/auth/request-verification', {
        email, name: form.name.trim(), password: form.password, phone: form.phone.trim() || null, user_type: 'guest',
      });
      setMode('code');
    },
    code: async () => finish(await axios.post('/auth/verify-email', { email, code: form.code.trim() })),
  };
  const submit = async event => {
    event.preventDefault();
    setBusy(true);
    try {
      await steps[mode]();
    } catch (error) {
      toast.error(errorMessage(error.response?.data?.detail) || g('failed'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex min-h-screen items-center justify-center bg-background p-4 text-foreground">
      <Card className="w-full max-w-md">
        <CardHeader className="text-center">
          <Hotel className="mx-auto h-9 w-9 text-primary" aria-hidden="true" />
          <CardTitle>{g('portalTitle')}</CardTitle>
          <CardDescription>{g(mode === 'code' ? 'codeHint' : mode === 'signup' ? 'signupHint' : 'loginHint')}</CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={submit} className="space-y-4">
            {mode === 'signup' && <Field id="guest-name" label={g('name')} value={form.name} onChange={set('name')} autoComplete="name" required />}
            {mode !== 'code' && <Field id="guest-email" label={g('email')} type="email" value={form.email} onChange={set('email')} autoComplete="email" required />}
            {mode === 'signup' && <Field id="guest-phone" label={g('phoneOptional')} type="tel" value={form.phone} onChange={set('phone')} autoComplete="tel" />}
            {mode !== 'code' && <Field id="guest-password" label={g('password')} type="password" value={form.password} onChange={set('password')}
              minLength={mode === 'signup' ? 8 : undefined} autoComplete={mode === 'signup' ? 'new-password' : 'current-password'} required />}
            {mode === 'code' && <Field id="guest-code" label={g('code')} value={form.code} onChange={set('code')} inputMode="numeric" autoComplete="one-time-code" maxLength={6} required />}
            <Button type="submit" className="w-full" disabled={busy} data-testid={`guest-${mode}-submit`}>
              {g(busy ? 'wait' : mode === 'login' ? 'signIn' : mode === 'signup' ? 'sendCode' : 'confirmCode')}
            </Button>
          </form>
          <div className="mt-4 flex flex-col items-center gap-2 text-sm">
            <button type="button" className="text-primary underline-offset-4 hover:underline" onClick={() => setMode(mode === 'login' ? 'signup' : 'login')}>
              {g(mode === 'login' ? 'noAccount' : 'haveAccount')}
            </button>
            <Link to="/auth" className="text-muted-foreground underline-offset-4 hover:underline">{g('staffLogin')}</Link>
          </div>
        </CardContent>
      </Card>
    </div>
  );
};

export default GuestAccess;
