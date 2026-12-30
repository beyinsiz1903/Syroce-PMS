import { useCallback, useEffect, useState } from 'react';
import axios from 'axios';
import { Link } from 'react-router-dom';
import { CheckCircle, Clock, FileText, RefreshCw, TrendingUp, Users } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { cachedTenantCurrency, formatCurrency } from '@/lib/currency';
import { errorMessage } from '@/utils/errorMessage';

const APPROVAL = {
  draft: { color: 'bg-gray-100 text-gray-700', text: 'Taslak' },
  pending: { color: 'bg-amber-100 text-amber-800', text: 'Onay bekliyor' },
  approved: { color: 'bg-emerald-100 text-emerald-800', text: 'Onaylandı' },
  rejected: { color: 'bg-red-100 text-red-800', text: 'Reddedildi' },
};
const STATUS = { active: 'Yürürlükte', expired: 'Süresi doldu', cancelled: 'İptal', terminated: 'Feshedildi', draft: 'Taslak', 'renewal-due': 'Yenileme zamanı' };

// Takvim günü saat dilimine göre kaymasın diye metinden biçimlenir.
const formatDay = (value) => /^\d{4}-\d{2}-\d{2}/.test(value || '') ? value.slice(0, 10).split('-').reverse().join('.') : '-';
const approvalOf = (value) => APPROVAL[value] || APPROVAL.draft;
const formatTime = (iso) => {
  const date = new Date(iso);
  return !iso || Number.isNaN(date.getTime()) ? '-' : date.toLocaleString('tr-TR');
};

function ApprovalBadge({ value }) {
  const item = approvalOf(value);
  return <Badge className={item.color}>{item.text}</Badge>;
}

function Field({ label, children }) {
  return <div><div className="text-gray-600">{label}</div><div className="font-semibold">{children}</div></div>;
}

// Yalnız otelin kendi kayıtlarını gösterir. Fırsatlar CRM'de, oda blokları
// grup satışları ekranında yönetilir; burada örnek veri bulunmaz.
export default function CorporateSalesPage({ tenant }) {
  const [contracts, setContracts] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [selected, setSelected] = useState(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const { data } = await axios.get('/sales/corporate-contracts');
      setContracts(data?.contracts || []);
    } catch (failure) {
      setError(errorMessage(failure?.response?.data?.detail || 'Kurumsal sözleşmeler alınamadı.'));
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => { load(); }, [load]);

  const money = (amount, contract) => formatCurrency(amount, contract.currency || tenant?.currency || cachedTenantCurrency());

  return (
    <div className="space-y-6" data-testid="corporate-sales-page">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-3xl font-bold">Satış ve kurumsal sözleşmeler</h1>
          <p className="mt-1 text-gray-600">Firma anlaşmaları ve gerçekleşen konaklamalar</p>
        </div>
        <Button variant="outline" onClick={load} disabled={loading}><RefreshCw className="mr-2 h-4 w-4" />Yenile</Button>
      </div>

      <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
        <Button asChild variant="outline" className="h-auto justify-start p-4"><Link to="/crm?tab=sales"><TrendingUp className="mr-2 h-4 w-4" />Satış fırsatları</Link></Button>
        <Button asChild variant="outline" className="h-auto justify-start p-4"><Link to="/group-sales"><Users className="mr-2 h-4 w-4" />Grup satışları ve oda blokları</Link></Button>
        <Button asChild variant="outline" className="h-auto justify-start p-4"><Link to="/reports/corporate-contract-approvals"><CheckCircle className="mr-2 h-4 w-4" />Sözleşme onayları</Link></Button>
      </div>

      {error && <div role="alert" className="rounded-xl border border-red-200 bg-red-50 p-3 text-sm text-red-800">{error}</div>}
      {loading && <p role="status" className="py-10 text-center text-sm text-gray-500">Yükleniyor...</p>}
      {!loading && !error && contracts.length === 0 && <p className="py-10 text-center text-sm text-gray-500">Henüz kurumsal sözleşme bulunmuyor.</p>}

      {!loading && contracts.map((contract) => (
        <Card key={contract.id}>
          <CardContent className="space-y-3 p-6">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="text-lg font-bold">{contract.company_name}</h2>
              <Badge variant="outline">{STATUS[contract.status] || contract.status || '-'}</Badge>
              <ApprovalBadge value={contract.approval_status} />
              <Button size="sm" variant="outline" className="ml-auto" onClick={() => setSelected(contract)}><FileText className="mr-1 h-4 w-4" />Ayrıntı</Button>
            </div>
            <div className="grid grid-cols-2 gap-4 text-sm md:grid-cols-5">
              <Field label="Sözleşme dönemi">{formatDay(contract.start_date)} - {formatDay(contract.end_date)}</Field>
              <Field label="Anlaşmalı gecelik fiyat">{contract.negotiated_rate != null ? money(contract.negotiated_rate, contract) : '-'}</Field>
              <Field label="Kullanım">{contract.total_bookings || 0} rezervasyon, {contract.total_room_nights || 0} gece</Field>
              <Field label="Gelir">{money(contract.total_revenue || 0, contract)}</Field>
              <Field label="İlgili kişi">{contract.contact_person || '-'}</Field>
            </div>
          </CardContent>
        </Card>
      ))}

      <Dialog open={Boolean(selected)} onOpenChange={(open) => { if (!open) setSelected(null); }}>
        <DialogContent className="max-w-lg">
          <DialogHeader>
            <DialogTitle>{selected?.company_name}</DialogTitle>
            <DialogDescription>Sözleşme onay geçmişi</DialogDescription>
          </DialogHeader>
          {(selected?.approval_history || []).length === 0
            ? <p className="text-sm text-gray-500">Bu sözleşme için henüz onay hareketi kaydedilmemiş.</p>
            : <ol className="space-y-3 text-sm">{[...selected.approval_history].reverse().map((step, index) => (
              <li key={`${step.at}-${index}`} className="border-l-2 border-gray-200 pl-3">
                <div className="flex flex-wrap items-center gap-2"><ApprovalBadge value={step.from_status} /><span aria-hidden="true">→</span><ApprovalBadge value={step.to_status} /></div>
                <p className="mt-1 text-xs text-gray-600"><Clock className="mr-1 inline h-3 w-3" />{step.by || 'Bilinmiyor'} · {formatTime(step.at)}</p>
                {step.reason && <p className="text-xs text-gray-500">{step.reason}</p>}
              </li>
            ))}</ol>}
        </DialogContent>
      </Dialog>
    </div>
  );
}
