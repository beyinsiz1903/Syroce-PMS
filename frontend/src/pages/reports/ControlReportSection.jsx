import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useEffect, useState } from 'react';
import axios from '@/api/axios';
import { Button } from '@/components/ui/button';
import { reportDownloadError, saveReportFile } from '@/utils/reportExports';

const ORIGINAL_AMOUNTS = new Set(['original_amount', 'original_fee', 'original_platform_fee', 'original_cost']);
const CLOSED_REPORTS = new Set(['subledger_history', 'closing_ledger', 'closing_packet']);

function offsetDate(value, offset) {
  if (!value) return '';
  const day = new Date(`${value}T12:00:00Z`);
  if (Number.isNaN(day.getTime())) return value;
  day.setUTCDate(day.getUTCDate() + offset);
  return day.toISOString().slice(0, 10);
}

function display(value, { key, money }, currency) {
  if (value == null || value === '') return '—';
  if (typeof value === 'boolean') return value ? 'Evet' : 'Hayır';
  if (typeof value === 'number' && (money || ORIGINAL_AMOUNTS.has(key))) {
    return new Intl.NumberFormat('tr-TR', {
      ...(ORIGINAL_AMOUNTS.has(key) ? {} : { style: 'currency', currency }),
      minimumFractionDigits: 2, maximumFractionDigits: 2,
    }).format(value);
  }
  return String(value);
}

function ReportTable({ rows, columns, currency }) {
  if (!rows.length) return <p className="p-3 text-sm text-muted-foreground">Bu kapsamda kayıt bulunamadı.</p>;
  return <div className="overflow-x-auto rounded-md border">
    <table className="w-full text-sm">
      <thead className="bg-muted/50">
        <tr>{columns.map(col => <th scope="col" key={col.key} className="whitespace-nowrap px-3 py-2 text-left">{col.label}</th>)}</tr>
      </thead>
      <tbody>{rows.map((row, index) => <tr key={index} className="border-t">
        {columns.map(col => <td key={col.key} className="min-w-24 break-words px-3 py-2 tabular-nums">{display(row[col.key], col, currency)}</td>)}
      </tr>)}</tbody>
    </table>
  </div>;
}

export default function ControlReportSection({ reportKey, businessDate, initialStart, initialEnd, workspace }) {
  const [range, setRange] = useState(() => ({
    start: /^\d{4}-\d{2}-\d{2}$/.test(initialStart || '') ? initialStart : '',
    end: /^\d{4}-\d{2}-\d{2}$/.test(initialEnd || '') ? initialEnd : '',
  }));
  const [run, setRun] = useState(0);
  const [department, setDepartment] = useState('');
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const [downloadError, setDownloadError] = useState(null);
  const [downloading, setDownloading] = useState(false);
  const [page, setPage] = useState(0);
  const [showDetails, setShowDetails] = useState(false);
  const defaultStart = offsetDate(businessDate, reportKey === 'booking_pace' ? 0 : CLOSED_REPORTS.has(reportKey) ? -1 : 0);
  const start = range.start || defaultStart;
  const end = range.end || (reportKey === 'booking_pace' ? offsetDate(businessDate, 29) : defaultStart);
  const valid = !!start && !!end && start <= end;
  const requestKey = [reportKey, start, end, department, workspace, run].join(':');
  const data = result?.requestKey === requestKey ? result.data : null;
  const endpoint = `/reports/control/${reportKey}`;

  useEffect(() => {
    if (!valid) return;
    const controller = new AbortController();
    axios.get(endpoint, { params: { start, end, department: department || undefined, workspace: workspace || undefined }, signal: controller.signal })
      .then(({ data }) => {
        if (controller.signal.aborted) return;
        if (data?.key !== reportKey || data.start !== start || data.end !== end ||
            (data.department || '') !== department || !/^[a-f0-9]{64}$/.test(data.snapshot || '') ||
            !['rows', 'totals', 'columns', 'totals_columns', 'issues', 'departments'].every(key => Array.isArray(data[key]))) {
          setError({ requestKey, message: 'Rapor yanıtı seçilen rapor, tarih veya departmanla eşleşmiyor.' });
          return;
        }
        setResult({ requestKey, data });
      })
      .catch(error => {
        if (controller.signal.aborted) return;
        const message = displayErrorMessage(error.response?.data?.detail);
        setError({ requestKey, message: message || 'Rapor yüklenemedi. Bağlantınızı kontrol edip yeniden deneyin.' });
      });
    return () => controller.abort();
  }, [endpoint, reportKey, start, end, department, workspace, valid, requestKey]);

  const download = async output => {
    setDownloadError(null);
    setDownloading(true);
    try {
      const response = await axios.get(endpoint, {
        params: { start, end, department: department || undefined, workspace: workspace || undefined, output, snapshot: data.snapshot }, responseType: 'blob',
      });
      saveReportFile(response.data, `${reportKey}-${start}-${end}.${output}`);
    } catch (error) {
      setDownloadError(await reportDownloadError(error));
    } finally {
      setDownloading(false);
    }
  };
  const update = (key, value) => {
    setPage(0);
    setRange(previous => ({ ...previous, [key]: value }));
  };
  const pageSize = 50;
  const columns = data?.columns.filter(column => showDetails || !column.detail) ?? [];

  return <section className="space-y-4" aria-label={data?.title || 'Kontrol raporu'}>
    <div className="flex flex-wrap items-end gap-3 print:hidden">
      <label className="text-sm">Başlangıç<input type="date" value={start || ''} onChange={event => update('start', event.target.value)} className="mt-1 block rounded border bg-background p-2" /></label>
      <label className="text-sm">Bitiş<input type="date" value={end || ''} onChange={event => update('end', event.target.value)} className="mt-1 block rounded border bg-background p-2" /></label>
      {reportKey === 'tax_detail' && <label className="text-sm">Departman
        <select value={department} onChange={event => { setPage(0); setDepartment(event.target.value); }} className="mt-1 block rounded border bg-background p-2">
          <option value="">Tümü</option>
          {(result?.data.departments ?? []).map(key => <option key={key} value={key}>{key}</option>)}
        </select>
      </label>}
      <Button variant="outline" disabled={!valid} onClick={() => { setPage(0); setRun(value => value + 1); }}>Yenile</Button>
      <Button variant="outline" disabled={!data || downloading} onClick={() => download('xlsx')}>Excel indir</Button>
      <Button variant="outline" disabled={!data || downloading} onClick={() => download('pdf')}>PDF indir</Button>
    </div>
    {downloadError && <p role="alert" className="text-sm text-red-700">{downloadError}</p>}
    {!valid && <p role="status">Geçerli bir tarih aralığı seçin.</p>}
    {valid && error?.requestKey === requestKey && <p role="alert">{typeof error.message === 'string' ? error.message : 'Rapor yüklenemedi.'}</p>}
    {valid && !data && error?.requestKey !== requestKey && <p role="status">Rapor yükleniyor…</p>}
    {data && <>
      <p className="text-sm text-muted-foreground">{data.description} · {data.currency}</p>
      {data.issues.length > 0 && <ul className="rounded border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">{data.issues.map(issue => <li key={issue}>{issue}</li>)}</ul>}
      {data.totals.length > 0 && <ReportTable rows={data.totals} columns={data.totals_columns} currency={data.currency} />}
      {data.columns.some(column => column.detail) && <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={showDetails} onChange={event => setShowDetails(event.target.checked)} /> Özgün para birimi ve işlem kuru
      </label>}
      <ReportTable rows={data.rows.slice(page * pageSize, (page + 1) * pageSize)} columns={columns} currency={data.currency} />
      {data.rows.length > pageSize && <div className="flex items-center gap-2 print:hidden">
        <Button size="sm" variant="outline" disabled={page === 0} onClick={() => setPage(value => value - 1)}>Önceki</Button>
        <span className="text-sm">{page + 1} / {Math.ceil(data.rows.length / pageSize)}</span>
        <Button size="sm" variant="outline" disabled={(page + 1) * pageSize >= data.rows.length} onClick={() => setPage(value => value + 1)}>Sonraki</Button>
      </div>}
    </>}
  </section>;
}
