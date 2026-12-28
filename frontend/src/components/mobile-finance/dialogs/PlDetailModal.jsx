import React from 'react';
import { BarChart3, FileDown, FileText } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { formatCurrency as formatMoney } from '@/lib/currency';

const LABELS = {
  other: 'Diğer', unallocated: 'Kaleme dağıtılmamış', salaries: 'Personel', utilities: 'Enerji',
  supplies: 'Sarf malzeme', maintenance: 'Bakım-onarım', marketing: 'Pazarlama', food_beverage: 'Yiyecek-içecek',
};

const day = (value) => {
  const [year, month, date] = String(value || '').slice(0, 10).split('-');
  return date ? `${date}.${month}.${year}` : '—';
};

// Amounts of different currencies are listed side by side, never added up.
function Amounts({ totals }) {
  const rows = Object.entries(totals || {});
  if (!rows.length) return <span className="font-bold">—</span>;
  return (
    <span className="text-right font-bold">
      {rows.map(([code, amount]) => <span key={code} className="block">{formatMoney(amount, code)}</span>)}
    </span>
  );
}

function Breakdown({ title, rows, totals, tone, testId }) {
  const entries = Object.entries(rows || {});
  return (
    <Card data-testid={testId}>
      <CardHeader className={`pb-3 ${tone}`}><CardTitle className="text-base">{title}</CardTitle></CardHeader>
      <CardContent className="space-y-2 pt-3">
        {!entries.length && <p className="p-2 text-sm text-gray-500">Bu dönemde kayıt yok</p>}
        {entries.map(([name, amounts]) => (
          <div key={name} className="flex justify-between gap-4 p-2">
            <span className="text-gray-700">{LABELS[name] || name}</span>
            <Amounts totals={amounts} />
          </div>
        ))}
        <div className={`mt-2 flex justify-between gap-4 rounded-lg border p-3 ${tone}`}>
          <span className="font-bold">Toplam</span>
          <Amounts totals={totals} />
        </div>
      </CardContent>
    </Card>
  );
}

export default function PlDetailModal({ plData, plDetailModalOpen, setPlDetailModalOpen }) {
  const { t } = useTranslation();
  const results = Object.entries(plData?.gross_profit_by_currency || {});
  return (
    <Dialog open={plDetailModalOpen} onOpenChange={setPlDetailModalOpen}>
      <DialogContent className="max-w-full w-[95vw] max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="flex items-center space-x-2">
            <BarChart3 className="w-5 h-5 text-green-600" />
            <span>{t('cm.components_mobilefinance_dialogs_PlDetailModal.kar_zarar_detayi_p_l')}</span>
          </DialogTitle>
        </DialogHeader>
        {plData ? (
          <div className="space-y-4">
            <div className="rounded-lg bg-slate-50 p-4 text-center">
              <p className="text-sm text-gray-600">{t('cm.components_mobilefinance_dialogs_PlDetailModal.donem')}</p>
              <p className="text-lg font-bold text-gray-900">{day(plData.period?.start)} – {day(plData.period?.end)}</p>
              <p className="mt-1 text-xs text-gray-500">Ödenmiş satış faturaları ve kayıtlı giderlerden hesaplanır.</p>
            </div>
            <Breakdown title="Gelirler" rows={plData.revenue_breakdown_by_currency} totals={plData.total_revenue_by_currency} tone="bg-green-50" testId="pl-revenue" />
            <Breakdown title="Giderler" rows={plData.expense_breakdown_by_currency} totals={plData.total_expenses_by_currency} tone="bg-amber-50" testId="pl-expenses" />
            {(results.length ? results : [[null, 0]]).map(([code, amount]) => (
              <div key={code || 'none'} data-testid="pl-result" className={`flex items-center justify-between rounded-lg p-5 ${amount >= 0 ? 'bg-green-100 text-green-900' : 'bg-red-100 text-red-900'}`}>
                <div>
                  <p className="text-lg font-bold">{amount >= 0 ? 'KÂR' : 'ZARAR'}</p>
                  {code && plData.profit_margin_by_currency?.[code] != null && <p className="text-sm">Kâr marjı: %{plData.profit_margin_by_currency[code]}</p>}
                </div>
                <p className="text-3xl font-bold">{code ? formatMoney(Math.abs(amount), code) : '—'}</p>
              </div>
            ))}
            <Button variant="outline" className="w-full" onClick={() => window.print()}>
              <FileDown className="w-4 h-4 mr-2" />
              {t('cm.components_mobilefinance_dialogs_PlDetailModal.yazdir')}
            </Button>
          </div>
        ) : (
          <div className="text-center py-8">
            <FileText className="w-12 h-12 mx-auto text-gray-300 mb-2" />
            <p className="text-gray-500">{t('cm.components_mobilefinance_dialogs_PlDetailModal.p_l_raporu_yukleniyor')}</p>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
