import { useState } from 'react';
import axios from 'axios';
import { Button } from '@/components/ui/button';
import { formatCurrency } from '@/lib/currency';

export default function GroupInvoicePanel({ blockId }) {
  const [account, setAccount] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const folio = account?.folio;

  async function preview() {
    setBusy(true);
    setError('');
    try {
      const { data } = await axios.get(`/groups/master-folio/${blockId}`);
      setAccount(data);
    } catch (e) {
      setAccount(null);
      setError(e.response?.data?.detail || 'Grup ana folyosu yüklenemedi');
    } finally { setBusy(false); }
  }

  async function issue() {
    setBusy(true);
    setError('');
    try {
      const { data } = await axios.post('/accounting/invoices/from-folio', {
        folio_id: folio.id, invoice_currency: folio.currency, include_efatura: false,
        expected_total: folio.total_charges, expected_customer: account.organization,
        expected_charge_ids: account.charges.map(row => row.id),
      });
      setAccount({ ...account, folio: { ...folio, invoice_id: data.invoice.id, invoice_number: data.invoice.invoice_number } });
    } catch (e) {
      setError(e.response?.data?.detail || 'Grup faturası oluşturulamadı');
      setAccount(null);
    } finally { setBusy(false); }
  }

  return <section className="space-y-2 rounded-md border p-3">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h4 className="font-semibold">Grup faturası</h4>
      <Button variant="outline" disabled={busy} onClick={preview}>Grup ana folyosunu göster</Button>
    </div>
    {error && <p role="alert">{error}</p>}
    {account && !folio && <p>{account.message}</p>}
    {folio && <>
      <p>{account.organization || 'Fatura alıcısı eksik'} · {account.block_name}</p>
      <ul>{account.charges.map((row, index) => <li key={row.id || index}>{row.description} · {formatCurrency(row.total ?? row.amount, folio.currency)}</li>)}</ul>
      <p>Fatura toplamı {formatCurrency(folio.total_charges, folio.currency)} · Kalan bakiye {formatCurrency(folio.balance, folio.currency)}</p>
      {folio.invoice_id
        ? <p>Fatura numarası <strong>{folio.invoice_number}</strong></p>
        : <Button disabled={busy || !account.organization || !account.charges.length} onClick={issue}>Grup için iç fatura oluştur</Button>}
    </>}
  </section>;
}
