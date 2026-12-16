import { useCallback, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Landmark, RefreshCw } from 'lucide-react';
import axios from 'axios';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { PageHeader } from '@/components/ui/page-header';
import { formatCurrency } from '@/lib/currency';
import apiErrorText from '@/utils/apiErrorText';
import { hasEffectivePermission } from '@/utils/moduleAccess';

const money = row => formatCurrency(row.amount, row.currency);
const cents = row => Math.round(Number(row?.amount) * 100);
const template = 'data:text/csv;charset=utf-8,%EF%BB%BFreferans%3Btarih%3Btutar%3Bpara_birimi%3Baciklama%0A';

function StatementImport({ onImported }) {
  const { t } = useTranslation();
  const [accounts, setAccounts] = useState(null);
  const [accountId, setAccountId] = useState('');
  const [file, setFile] = useState(null);
  const [preview, setPreview] = useState(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(null);

  useEffect(() => {
    const request = new AbortController();
    axios.get('/banking/statement-accounts', { signal: request.signal }).then(({ data }) => {
      setAccounts(data);
      if (data.length === 1 && data[0].currency) setAccountId(data[0].id);
    }).catch(error => {
      if (request.signal.aborted) return;
      setMessage({ error: true, text: apiErrorText(error, t('bankStatement.accountsError')) });
      setAccounts([]);
    });
    return () => request.abort();
  }, [t]);

  function resetPreview() {
    setPreview(null);
    setMessage(null);
  }

  async function submit(event, importing = false) {
    event.preventDefault();
    if (!accountId || !file || busy) return;
    const form = new FormData();
    form.append('account_id', accountId);
    form.append('file', file);
    if (importing) form.append('preview_token', preview.preview_token);
    setBusy(true);
    setMessage(null);
    try {
      const { data } = await axios.post(importing ? '/banking/statements/import' : '/banking/statements/preview', form);
      if (importing) {
        setPreview(null);
        setMessage({ text: t('bankStatement.imported', { added: data.imported_count, duplicate: data.duplicate_count }) });
        onImported();
      } else {
        setPreview(data);
      }
    } catch (error) {
      setPreview(null);
      setMessage({ error: true, text: apiErrorText(error, t('bankStatement.importError')) });
    } finally {
      setBusy(false);
    }
  }

  return <Card>
    <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2 space-y-0">
      <CardTitle className="text-lg">{t('bankStatement.importTitle')}</CardTitle>
      <Button variant="outline" size="sm" asChild>
        <a href={template} download="banka-ekstresi.csv">{t('bankStatement.downloadTemplate')}</a>
      </Button>
    </CardHeader>
    <CardContent className="space-y-3">
      <p className="text-sm text-muted-foreground">{t('bankStatement.instructions')}</p>
      {accounts && !accounts.length && <p className="text-sm">{t('bankStatement.noAccounts')}</p>}
      {message && <p role={message.error ? 'alert' : 'status'} className={message.error ? 'text-sm text-destructive' : 'text-sm'}>{message.text}</p>}
      <form className="grid items-end gap-3 sm:grid-cols-[1fr_1fr_auto]" onSubmit={submit}>
        <label className="min-w-0 space-y-1 text-sm">
          {t('bankStatement.account')}
          <select className="block h-10 w-full rounded-md border bg-background px-2 text-sm"
            value={accountId} disabled={busy || !accounts?.length} onChange={event => { setAccountId(event.target.value); resetPreview(); }}>
            <option value="">{t('bankStatement.chooseAccount')}</option>
            {accounts?.map(account => <option key={account.id} value={account.id} disabled={!account.currency}>
              {[account.name, account.account_masked, account.currency].filter(Boolean).join(' · ')}
            </option>)}
          </select>
        </label>
        <label className="min-w-0 space-y-1 text-sm">
          {t('bankStatement.file')}
          <Input type="file" accept=".csv,text/csv" disabled={busy || !accountId}
            onChange={event => { setFile(event.target.files?.[0] || null); resetPreview(); }} />
        </label>
        <Button type="submit" variant="outline" disabled={busy || !accountId || !file}>{t('bankStatement.preview')}</Button>
      </form>
      {preview && <div className="space-y-3 rounded-md border p-3">
        <div className="flex flex-wrap gap-x-6 gap-y-1 text-sm" role="status">
          <span>{t('bankStatement.previewCount', { added: preview.new_count, duplicate: preview.duplicate_count })}</span>
          <span>{t('bankStatement.credit', { amount: formatCurrency(preview.credit_minor / 100, preview.currency) })}</span>
          <span>{t('bankStatement.debit', { amount: formatCurrency(preview.debit_minor / 100, preview.currency) })}</span>
        </div>
        {preview.rows.length > 0 && <ul className="max-h-48 divide-y overflow-y-auto text-sm">
          {preview.rows.map(row => <li key={row.id} className="flex flex-wrap justify-between gap-2 py-1.5">
            <span className="break-all">{row.date} · {row.reference} {row.description && `· ${row.description}`}</span>
            <span>{money(row)}</span>
          </li>)}
        </ul>}
        {preview.new_count > preview.rows.length && <p className="text-xs text-muted-foreground">{t('bankStatement.previewLimit', { count: preview.rows.length })}</p>}
        <Button disabled={busy || !preview.new_count} onClick={event => submit(event, true)}>{t('bankStatement.import')}</Button>
      </div>}
    </CardContent>
  </Card>;
}

export default function BankReconciliationModule({ user }) {
  const { t } = useTranslation();
  const tr = (key, options) => t(`bankStatement.${key}`, options);
  const canWrite = hasEffectivePermission(user, 'post_payment');
  const [transactions, setTransactions] = useState(null);
  const [invoices, setInvoices] = useState(null);
  const [loading, setLoading] = useState(true);
  const [selectedTxnId, setSelectedTxnId] = useState('');
  const [selectedInvoiceIds, setSelectedInvoiceIds] = useState([]);
  const [confirmDialog, setConfirmDialog] = useState(false);
  const [reconciling, setReconciling] = useState(false);
  const [alert, setAlert] = useState(null);

  const selectedTxn = transactions?.find(row => row.id === selectedTxnId);
  const selectedInvoices = selectedInvoiceIds.map(id => invoices?.find(invoice => invoice.id === id)).filter(Boolean);
  const distributing = selectedInvoices.length > 1;
  let unapplied = selectedTxn ? cents(selectedTxn) : 0;
  const allocationRows = selectedInvoices.map(invoice => {
    const amount = Math.min(unapplied, cents(invoice));
    unapplied -= amount;
    return { invoice, amount };
  });
  const mismatch = selectedTxn && selectedInvoices.some(invoice => invoice.currency !== selectedTxn.currency);
  const foreign = selectedTxn && !mismatch && selectedTxn.currency !== 'TRY';
  const blocked = mismatch || foreign || unapplied > 0 || allocationRows.some(row => row.amount <= 0);

  function selectInvoice(id) {
    setSelectedInvoiceIds(ids => ids.includes(id) ? ids.filter(selected => selected !== id) : [...ids, id]);
  }

  const fetchData = useCallback(async () => {
    setLoading(true);
    try {
      const [bank, open] = await Promise.all([axios.get('/banking/transactions'), axios.get('/banking/open-invoices')]);
      setTransactions(bank.data);
      setInvoices(open.data);
    } catch (error) {
      setAlert({ error: true, text: apiErrorText(error, t('bankStatement.loadError')) });
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => { fetchData(); }, [fetchData]);

  async function reconcile() {
    if (!selectedTxn || !selectedInvoices.length || blocked || reconciling || !canWrite) return;
    setReconciling(true);
    setAlert(null);
    try {
      if (distributing) {
        await axios.post('/banking/reconcile-distribution', {
          transaction_id: selectedTxn.id,
          allocations: allocationRows.map(({ invoice, amount }) => ({
            invoice_id: invoice.id, amount_minor: amount, expected_outstanding_minor: cents(invoice),
          })),
        });
      } else {
        const [invoice] = selectedInvoices;
        await axios.post('/banking/reconcile', {
          transaction_id: selectedTxn.id, invoice_id: invoice.id, expected_outstanding_minor: cents(invoice),
        });
      }
      setAlert({ text: distributing ? tr('matchedDistribution', { count: selectedInvoices.length })
        : tr('matched', { number: selectedInvoices[0].number }) });
      setSelectedTxnId('');
      setSelectedInvoiceIds([]);
      setConfirmDialog(false);
      await fetchData();
    } catch (error) {
      setAlert({ error: true, text: apiErrorText(error, tr('matchError')) });
      setConfirmDialog(false);
      await fetchData();
    } finally {
      setReconciling(false);
    }
  }

  return <main className="mx-auto max-w-7xl space-y-4 p-4 sm:p-6">
    <PageHeader icon={Landmark} title={tr('title')} actions={
      <Button variant="outline" disabled={loading || reconciling} onClick={fetchData}>
        <RefreshCw aria-hidden="true" className="mr-2 size-4" />{tr('refresh')}
      </Button>
    } />
    {canWrite && <StatementImport onImported={fetchData} />}
    {alert && <p role={alert.error ? 'alert' : 'status'} className={alert.error ? 'text-sm text-destructive' : 'text-sm'}>{alert.text}</p>}
    {loading && <p role="status" className="text-sm text-muted-foreground">{tr('loading')}</p>}
    {transactions && invoices && <div className="grid gap-4 lg:grid-cols-2">
      <Card><CardHeader><CardTitle className="text-lg">{tr('transactions')}</CardTitle></CardHeader>
        <CardContent className="space-y-2">
          {!transactions.length && <p className="text-sm">{tr('noTransactions')}</p>}
          <ul className="max-h-[34rem] divide-y overflow-auto">
            {transactions.map(row => <li key={row.id}>
              <button type="button" aria-pressed={selectedTxnId === row.id}
                disabled={!canWrite || loading || row.status !== 'unmatched' || cents(row) <= 0}
                onClick={() => { setSelectedTxnId(row.id); setSelectedInvoiceIds([]); }}
                className="flex w-full flex-wrap justify-between gap-2 rounded-md p-3 text-left text-sm hover:bg-accent aria-pressed:bg-accent disabled:cursor-default">
                <span className="min-w-0 break-words"><strong>{row.sender_name || row.reference || row.date}</strong>
                  <span className="block text-muted-foreground">{[row.date, row.description, row.sender_account_masked].filter(Boolean).join(' · ')}</span>
                </span>
                <span className="text-right"><strong>{money(row)}</strong><span className="block text-xs">
                  {row.status === 'matched' ? tr('matchedStatus', {
                    number: row.allocations?.length ? row.allocations.map(item => item.invoice_number).join(', ') : row.matched_with,
                  }) : cents(row) < 0 ? tr('debitStatus') : tr('unmatched')}
                </span></span>
              </button>
            </li>)}
          </ul>
        </CardContent></Card>
      <Card><CardHeader><CardTitle className="text-lg">{tr('invoices')}</CardTitle></CardHeader>
        <CardContent className="space-y-2">
          {!invoices.length && <p className="text-sm">{tr('noInvoices')}</p>}
          {canWrite && selectedTxn && <p className="text-sm text-muted-foreground">{tr('distributionHint')}</p>}
          <ul className="max-h-[34rem] divide-y overflow-auto">
            {invoices.filter(row => cents(row) > 0).map(row => <li key={row.id}>
              <button type="button" aria-pressed={selectedInvoiceIds.includes(row.id)}
                disabled={!canWrite || !selectedTxn || loading || (selectedInvoiceIds.length >= 25 && !selectedInvoiceIds.includes(row.id))}
                onClick={() => selectInvoice(row.id)}
                className="flex w-full flex-wrap justify-between gap-2 rounded-md p-3 text-left text-sm hover:bg-accent aria-pressed:bg-accent disabled:cursor-default">
                <span><strong>{row.client_name}</strong><span className="block text-muted-foreground">{row.number}</span></span>
                <strong>{money(row)}</strong>
              </button>
            </li>)}
          </ul>
        </CardContent></Card>
    </div>}
    {canWrite && <Button disabled={loading || !selectedTxn || !selectedInvoices.length || reconciling}
      onClick={() => setConfirmDialog(true)}>{tr('reviewMatch')}</Button>}
    <Dialog open={confirmDialog} onOpenChange={open => { if (!reconciling) setConfirmDialog(open); }}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{tr('reviewMatch')}</DialogTitle>
          <DialogDescription>{tr(distributing ? 'distributionHint' : 'matchDescription')}</DialogDescription>
        </DialogHeader>
        {selectedTxn && selectedInvoices.length > 0 && <dl className="grid max-h-64 grid-cols-2 gap-2 overflow-y-auto text-sm">
          <dt>{tr('receiptAmount')}</dt><dd>{money(selectedTxn)}</dd>
          {allocationRows.map(({ invoice, amount }) => <div key={invoice.id} className="contents">
            <dt>{tr('outstanding')} · {invoice.number}</dt><dd>{money(invoice)}</dd>
            {!blocked && distributing && <><dt>{tr('appliedAmount')}</dt><dd>{formatCurrency(amount / 100, invoice.currency)}</dd></>}
            {!blocked && <><dt>{tr('remaining')}</dt><dd>{formatCurrency((cents(invoice) - amount) / 100, invoice.currency)}</dd></>}
          </div>)}
        </dl>}
        {blocked && <p role="alert" className="text-sm text-destructive">{tr(mismatch ? 'currencyMismatch' : foreign
          ? 'rateNeeded' : unapplied > 0 ? 'overpayment' : 'unusedInvoice')}</p>}
        <DialogFooter>
          <Button variant="outline" disabled={reconciling} onClick={() => setConfirmDialog(false)}>{tr('cancel')}</Button>
          <Button disabled={blocked || reconciling} onClick={reconcile}>{tr('confirm')}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  </main>;
}
