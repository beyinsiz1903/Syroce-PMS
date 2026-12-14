import { useState } from 'react';
import axios from 'axios';
import { useTranslation } from 'react-i18next';

import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { formatCurrency } from '@/lib/currency';
import apiErrorText from '@/utils/apiErrorText';

export default function ChainReservationForm({ property, stay, onClose, onSavingChange }) {
  const { t } = useTranslation();
  const label = (key, opts) => t(`chainRoomAvailability.${key}`, opts);
  const [fields, setFields] = useState({
    guest_email: '', room_type: property.room_types[0], adults: String(Math.min(50, Number(stay.guests))), children: '0',
  });
  const [pending, setPending] = useState('');
  const [error, setError] = useState('');
  const [proposal, setProposal] = useState(null);
  const [result, setResult] = useState(null);
  const [uncertain, setUncertain] = useState(false);

  async function requestQuote(event) {
    event.preventDefault();
    if (pending || uncertain) return;
    setPending('quote');
    setError('');
    setProposal(null);
    const details = {
      property_id: property.property_id, check_in: stay.check_in, check_out: stay.check_out,
      ...fields, adults: Number(fields.adults), children: Number(fields.children),
    };
    try {
      const { data } = await axios.post('/platform/multi-property/reservation-quote', details);
      setProposal({ data, details, requestId: globalThis.crypto.randomUUID() });
    } catch (exception) {
      setError(apiErrorText(exception, label('quoteError')));
    } finally {
      setPending('');
    }
  }

  async function create() {
    if (!proposal || pending || result) return;
    setPending('create');
    onSavingChange?.(true);
    setError('');
    const { data, details, requestId } = proposal;
    try {
      const response = await axios.post('/platform/multi-property/reservations', {
        ...details, room_id: data.room_id, guest_id: data.guest_id, quote_hash: data.quote_hash,
        total_amount: data.total_amount, currency: data.currency,
      }, { headers: { 'Idempotency-Key': requestId } });
      setUncertain(false);
      setResult(response.data);
    } catch (exception) {
      if (!exception.response || exception.response.status >= 500) {
        setUncertain(true);
        setError(label('retrySame'));
      } else {
        setError(apiErrorText(exception, label('createError')));
      }
    } finally {
      setPending('');
      onSavingChange?.(false);
    }
  }

  function update(event) {
    setFields({ ...fields, [event.target.name]: event.target.value });
    setProposal(null);
    setError('');
  }

  return (
    <section className="space-y-3 rounded-md border p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold">{property.property_name} · {label('reserve')}</h3>
        <Button variant="outline" disabled={Boolean(pending)} onClick={onClose}>{label('close')}</Button>
      </div>
      {result ? <p role="status" className="text-sm">{label('created', { booking: result.booking_id })}</p> : (
        <>
          <form className="grid gap-2 sm:grid-cols-2" onSubmit={requestQuote}>
            <label className="space-y-1 text-sm">
              <span>{label('guestEmail')}</span>
              <Input autoComplete="off" type="email" name="guest_email" value={fields.guest_email} onChange={update} required disabled={Boolean(pending) || uncertain} />
            </label>
            <label className="space-y-1 text-sm">
              <span>{label('roomType')}</span>
              <select className="block h-10 w-full rounded-md border bg-background px-2" name="room_type" value={fields.room_type}
                onChange={update} disabled={Boolean(pending) || uncertain}>
                {property.room_types.map(type => <option key={type}>{type}</option>)}
              </select>
            </label>
            {['adults', 'children'].map(name => (
              <label key={name} className="space-y-1 text-sm">
                <span>{label(name)}</span>
                <Input type="number" name={name} value={fields[name]} min={name === 'adults' ? 1 : 0} max={50}
                  onChange={update} required disabled={Boolean(pending) || uncertain} />
              </label>
            ))}
            <Button type="submit" variant="outline" className="justify-self-start" disabled={Boolean(pending) || uncertain}>
              {label(pending === 'quote' ? 'loading' : 'quote')}
            </Button>
          </form>
          {proposal && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-md bg-muted p-3 text-sm">
              <p>{label('quoteTotal', {
                room: proposal.data.room_number || fields.room_type, price: formatCurrency(proposal.data.total_amount, proposal.data.currency),
              })}</p>
              <Button disabled={Boolean(pending)} onClick={create}>
                {label(pending === 'create' ? 'saving' : uncertain ? 'retry' : 'confirmReservation')}
              </Button>
            </div>
          )}
          {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        </>
      )}
    </section>
  );
}
