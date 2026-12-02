import { useState } from 'react';
import axios from 'axios';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';

export default function SupplierInvoiceMatch({ po, suppliers, onMatched }) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const submit = async event => {
    event.preventDefault();
    if (busy) return;
    const fields = new FormData(event.currentTarget);
    const lines = po.lines.map((_, i) => ({
      po_line_idx: i, quantity: fields.get(`quantity-${i}`), unit_cost: fields.get(`cost-${i}`),
    }));
    setBusy(true);
    setMessage('');
    try {
      const { data } = await axios.post('/ap/invoices', {
        po_id: po.id, supplier_id: fields.get('supplier'), invoice_no: fields.get('number'),
        issue_date: fields.get('date'), due_date: fields.get('due'), currency: fields.get('currency').toUpperCase(),
        subtotal: Number(fields.get('net')), tax: Number(fields.get('tax')), lines,
      });
      setMessage(`${data.invoice.invoice_no} eşleşti · ${data.invoice.three_way_match.receipt_ids.length} mal kabulü · ${data.invoice.gl_journal_entry_id ? 'Yevmiye kaydedildi' : 'Muhasebe aktarımı bekliyor'}`);
      onMatched();
    } catch (e) {
      const reason = e.response?.data?.detail;
      setMessage(typeof reason === 'string' ? reason : 'Fatura eşleştirilemedi.');
    } finally { setBusy(false); }
  };
  return <details className="my-4 rounded border p-3">
    <summary className="cursor-pointer font-medium">Tedarikçi faturasıyla üçlü eşleştirme</summary>
    <form className="mt-3 grid gap-3 sm:grid-cols-2" onSubmit={submit}>
      <label>Faturadaki tedarikçi<select className="block w-full rounded border p-2" name="supplier" defaultValue="" required>
        <option value="">Tedarikçi seçin</option>{suppliers.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
      <label>Tedarikçi fatura numarası<Input name="number" required maxLength={80} /></label>
      <label>Fatura tarihi<Input name="date" type="date" required /></label>
      <label>Vade tarihi<Input name="due" type="date" required /></label>
      <label>Fatura para birimi<Input name="currency" placeholder="TRY" pattern="[A-Za-z]{3}" required /></label>
      <label>Fatura matrahı<Input name="net" type="number" step="0.01" min="0" required /></label>
      <label>Fatura KDV toplamı<Input name="tax" type="number" step="0.01" min="0" required /></label>
      {po.lines.map((line, i) => <fieldset key={i} className="grid gap-2 sm:col-span-2 sm:grid-cols-2">
        <legend>{line.item_name} {line.sku}</legend>
        <label>Faturadaki miktar<Input name={`quantity-${i}`} type="number" step="any" min="0.000001" required /></label>
        <label>Faturadaki net birim fiyat<Input name={`cost-${i}`} type="number" step="any" min="0" required /></label>
      </fieldset>)}
      <Button disabled={busy} type="submit">Eşleştir ve faturayı kaydet</Button>
    </form>
    {message && <p role="status">{message}</p>}
  </details>;
}
