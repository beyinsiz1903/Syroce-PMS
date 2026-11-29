import React, { useState } from 'react';
import { ScrollView, View } from 'react-native';
import { useQuery } from '@tanstack/react-query';
import { getControlCatalogue, getControlReport, type ControlValue } from '../../src/api/reports';
import { Body, Button, Card, H1, H2, Muted, SkeletonCard } from '../../src/components/ui';
import { DatePicker } from '../../src/components/DatePicker';
import { FilterChips } from '../../src/components/FilterChips';
import { StatRow } from '../../src/components/StatRow';
import { useAuthStore } from '../../src/state/authStore';
import { spacing, useTheme } from '../../src/theme';
import { reportAmountLabel } from '../../src/utils/reportPresentation';

const CLOSED = new Set(['closing_ledger', 'subledger_history', 'closing_packet']);
const PAGE_SIZE = 20;

function offset(day: string, amount: number) {
  const value = new Date(`${day}T12:00:00Z`);
  value.setUTCDate(value.getUTCDate() + amount);
  return value.toISOString().slice(0, 10);
}

function format(value: ControlValue | undefined, currency?: string) {
  if (typeof value === 'number' && currency) return reportAmountLabel(value, currency);
  if (typeof value === 'boolean') return value ? 'Evet' : 'Hayır';
  return value == null || value === '' ? '—' : String(value);
}

function ControlReport({ reportKey, businessDay }: { reportKey: string; businessDay: string }) {
  const [start, setStart] = useState<string>();
  const [end, setEnd] = useState<string>();
  const [page, setPage] = useState(0);
  const [details, setDetails] = useState(false);
  const [department, setDepartment] = useState('');
  const first = start || offset(businessDay, CLOSED.has(reportKey) ? -1 : 0);
  const last = end || (reportKey === 'booking_pace' ? offset(businessDay, 29) : first);
  const valid = first <= last && Date.parse(last) - Date.parse(first) <= 365 * 86_400_000;
  const report = useQuery({
    queryKey: ['report-control', reportKey, first, last, department],
    queryFn: () => getControlReport(reportKey, first, last, department || undefined),
    enabled: valid,
  });
  const data = valid && !report.isError ? report.data : undefined;
  const columns = data?.columns.filter(col => details || !col.detail) ?? [];
  const boundedPage = Math.min(page, Math.max(0, Math.ceil((data?.rows.length ?? 0) / PAGE_SIZE) - 1));
  return <>
    <DatePicker placeholder="Başlangıç" value={first} onChange={value => { setPage(0); setStart(value); }} />
    <DatePicker placeholder="Bitiş" value={last} onChange={value => { setPage(0); setEnd(value); }} />
    {!valid && <Muted>Geçerli ve en fazla 366 günlük bir dönem seçin.</Muted>}
    {valid && report.isLoading && <SkeletonCard />}
    {report.isError && <Card><Body>Rapor alınamadı.</Body><Button title="Tekrar dene" onPress={() => void report.refetch()} /></Card>}
    {data && <>
      <Muted>{data.description} · {data.currency}</Muted>
      {data.issues.map(issue => <Muted key={issue}>{issue}</Muted>)}
      {reportKey === 'tax_detail' && data.departments.length > 0 && <FilterChips
        options={[{ value: '', label: 'Tümü' }, ...data.departments.map(value => ({ value, label: value }))]}
        value={department} onChange={value => { setDepartment(value); setPage(0); }} />}
      {data.totals.map((row, index) => <Card key={index}>
        {data.totals_columns.map(column => <StatRow key={column.key} label={column.label}
          value={format(row[column.key], column.money ? data.currency : undefined)} />)}
      </Card>)}
      {data.columns.some(col => col.detail) && <Button variant="secondary"
        title={details ? 'Özgün döviz ayrıntısını gizle' : 'Özgün döviz ve kur ayrıntısını göster'} onPress={() => setDetails(!details)} />}
      {data.rows.length === 0 && <Muted>Bu kapsamda kayıt bulunamadı.</Muted>}
      {data.rows.slice(boundedPage * PAGE_SIZE, (boundedPage + 1) * PAGE_SIZE).map((row, index) => <Card key={`${boundedPage}-${index}`}>
        {columns.filter(column => row[column.key] !== undefined).map(column => <StatRow key={column.key} label={column.label}
          value={format(row[column.key], column.money ? data.currency : undefined)} />)}
      </Card>)}
      {data.rows.length > PAGE_SIZE && <View style={{ flexDirection: 'row', gap: spacing.sm }}>
        <Button title="Önceki" disabled={boundedPage === 0} onPress={() => setPage(boundedPage - 1)} variant="secondary" />
        <Button title="Sonraki" disabled={(boundedPage + 1) * PAGE_SIZE >= data.rows.length}
          onPress={() => setPage(boundedPage + 1)} variant="secondary" />
      </View>}
    </>}
  </>;
}

export default function ControlReportsScreen() {
  const theme = useTheme();
  const allowed = useAuthStore(state => state.financeReports);
  const [selected, setSelected] = useState<string | null>(null);
  const catalogue = useQuery({ queryKey: ['report-control-catalogue'], queryFn: getControlCatalogue, enabled: allowed });
  const entry = catalogue.data?.reports.find(report => report.key === selected);
  return <ScrollView style={{ backgroundColor: theme.bg }}
    contentContainerStyle={{ padding: spacing.lg, paddingBottom: 110, gap: spacing.md }}>
    {!allowed ? <Muted>Raporları görüntüleme yetkiniz yok.</Muted> : <>
      <H1>Rapor Merkezi</H1>
      {catalogue.isLoading && <SkeletonCard />}
      {catalogue.isError && <Card><Body>Rapor listesi alınamadı.</Body>
        <Button title="Tekrar dene" onPress={() => void catalogue.refetch()} /></Card>}
      {catalogue.data && !catalogue.data.business_date && <Muted>Tesisin iş günü bulunamadı.</Muted>}
      {entry && catalogue.data?.business_date ? <>
        <Button title="Rapor listesine dön" variant="secondary" onPress={() => setSelected(null)} />
        <H2>{entry.title}</H2>
        <ControlReport key={entry.key} reportKey={entry.key} businessDay={catalogue.data.business_date} />
      </> : catalogue.data?.reports.map(item => <Button key={item.key} title={item.title} variant="secondary"
        disabled={!catalogue.data?.business_date} onPress={() => setSelected(item.key)} />)}
    </>}
  </ScrollView>;
}
