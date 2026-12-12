import { useEffect, useState } from 'react';
import axios from 'axios';
import { Button } from '@/components/ui/button';
import { formatCurrency } from '@/lib/currency';
import apiErrorText from '@/utils/apiErrorText';

export default function GroupInvoicePanel({ blockId, canIssue = false }) {
  const [account, setAccount] = useState(null);
  const [busy, setBusy] = useState(true);
  const [refresh, setRefresh] = useState(0);
  const [error, setError] = useState('');
  const folio = account?.folio;

  useEffect(() => {
    let current = true;
    setBusy(true);
    setAccount(null);
    setError('');
    axios.get(`/groups/master-folio/${blockId}`)
      .then(({ data }) => { if (current) setAccount(data); })
      .catch(e => { if (current) setError(apiErrorText(e, 'Grup ana folyosu yüklenemedi')); })
      .finally(() => { if (current) setBusy(false); });
    return () => { current = false; };
  }, [blockId, refresh]);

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
      setError(apiErrorText(e, 'Grup faturası oluşturulamadı'));
      setAccount(null);
    } finally { setBusy(false); }
  }

  return <section className="space-y-2 rounded-md border p-3">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h4 className="font-semibold">Grup ana folyosu</h4>
      <Button variant="outline" disabled={busy} onClick={() => setRefresh(n => n + 1)}>Folyoyu yenile</Button>
    </div>
    {busy && !account && <p role="status">Grup ana folyosu yükleniyor…</p>}
    {error && <p role="alert">{error}</p>}
    {account && !folio && <p>{account.message}</p>}
    {folio && <>
      <p>{account.organization || 'Fatura alıcısı eksik'} · {account.block_name}</p>
      <ul>{account.charges.map((row, index) => <li key={row.id || index}>
        {row.description}{row.mice_document_number ? ` · BEO v${row.mice_document_number}` : ''} · {formatCurrency(row.total ?? row.amount, folio.currency)}
      </li>)}</ul>
      <p>Fatura toplamı {formatCurrency(folio.total_charges, folio.currency)} · Kalan bakiye {formatCurrency(folio.balance, folio.currency)}</p>
      {folio.invoice_id
        ? <p>Fatura numarası <strong>{folio.invoice_number}</strong></p>
        : canIssue && <Button disabled={busy || !account.organization || !account.charges.length} onClick={issue}>Grup için iç fatura oluştur</Button>}
    </>}
  </section>;
}
