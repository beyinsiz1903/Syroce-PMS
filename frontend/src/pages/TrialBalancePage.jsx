import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useEffect, useState, useCallback, useRef } from "react";
import api from "@/api/axios";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";
import {
  ClipboardCheck, RefreshCw, TrendingUp, Users, Wallet,
  CheckCircle2, AlertCircle, Building, ArrowDownToLine, ArrowUpFromLine,
} from "lucide-react";
import { useTranslation } from 'react-i18next';
import { cachedTenantCurrency } from '@/lib/currency';
import { formatCurrencyBreakdown } from '@/lib/reportCurrency';
import { useBusinessDate } from '@/hooks/useBusinessDate';
import { validateReportDate } from '@/utils/reportExports';

/**
 * Opera #8 — Trial Balance / Daily Operations Resume.
 * Gece auditi sonrası tek özet rapor: gelir, ödeme, doluluk, AR, depozito,
 * açık folio, balans kontrolü.
 *
 * Backend: GET /api/trial-balance?date=YYYY-MM-DD
 */

const PAYMENT_LABELS = {
  cash: "Nakit",
  card: "Kart",
  credit_card: "Kredi Kartı",
  bank_transfer: "Havale/EFT",
  ar: "Cari Hesap",
  deposit: "Depozit Düşümü",
  voucher: "Voucher",
  other: "Diğer",
};

const CATEGORY_LABELS = {
  rooms: "Oda",
  room: "Oda",
  fnb: "Yiyecek-İçecek",
  food: "Yiyecek",
  beverage: "İçecek",
  spa: "Spa",
  laundry: "Çamaşır",
  minibar: "Minibar",
  phone: "Telefon",
  parking: "Otopark",
  other: "Diğer",
};

const money = (n, currency, breakdown) => n == null && !Object.keys(breakdown || {}).length
  ? '—' : formatCurrencyBreakdown(breakdown, n, currency || cachedTenantCurrency());

function dailyDisplay(raw) {
  const view = raw.property_reporting;
  if (!view) return raw;
  return {
    ...raw, currency: view.currency, missingRates: view.missing_rate_count,
    revenue: {
      ...view.revenue, currency: view.currency, posting_pending: raw.revenue.posting_pending,
      room_revenue_source: raw.revenue.room_revenue_source,
    },
    payments: { ...view.payments, currency: view.currency },
    ledger: { ...view.ledger, currency: view.currency, security_fund_balance_by_currency: {} },
    balance_check: view.balance_check,
    originalRevenue: raw.revenue.total_by_currency,
  };
}

function MetricCard({ icon: Icon, label, value, sub, color = "text-foreground" }) {
  const { t } = useTranslation();
  return (
    <Card>
      <CardContent className="pt-6">
        <div className="flex items-start justify-between">
          <div className="min-w-0 flex-1">
            <div className="text-xs text-muted-foreground">{label}</div>
            <div className={`text-xl sm:text-2xl font-semibold mt-1 [overflow-wrap:anywhere] ${color}`}>{value}</div>
            {sub && <div className="text-xs text-muted-foreground mt-1 [overflow-wrap:anywhere]">{sub}</div>}
          </div>
          <Icon className="h-5 w-5 shrink-0 text-muted-foreground" />
        </div>
      </CardContent>
    </Card>
  );
}

export default function TrialBalancePage({ reportDate, onReportDateChange }) {
  const { t } = useTranslation();
  const businessDate = useBusinessDate();
  const [date, setDate] = useState(() => reportDate ?? businessDate);
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const requestId = useRef(0);

  useEffect(() => {
    setDate(reportDate ?? businessDate);
  }, [reportDate, businessDate]);

  const load = useCallback(async () => {
    const request = ++requestId.current;
    setData(null);
    setError('');
    try { validateReportDate(date); } catch (dateError) {
      setError(dateError.message);
      setLoading(false);
      return;
    }
    setLoading(true);
    try {
      const r = await api.get("/trial-balance", { params: { date } });
      if (request === requestId.current) setData(dailyDisplay(r.data));
    } catch (e) {
      if (request === requestId.current) setError(displayErrorMessage(e?.response?.data?.detail || e.message || 'Mutabakat yüklenemedi'));
    } finally { if (request === requestId.current) setLoading(false); }
  }, [date]);

  useEffect(() => { load(); return () => { requestId.current += 1; }; }, [load]);

  return (
    <div className="space-y-4" data-testid="operational-reconciliation-report">
      <div className="flex items-center justify-between flex-wrap gap-2">
        <div>
          <h2 className="text-2xl font-semibold flex items-center gap-2">
            <ClipboardCheck className="h-6 w-6" /> Günlük Mutabakat
          </h2>
          <p className="text-sm text-muted-foreground">
            Gün sonu öncesi gelir, tahsilat, doluluk, cari hesap, depozito ve açık folyo kontrolü
          </p>
        </div>
        <div className="flex items-end gap-2">
          <div>
            <Label>{t('cm.pages_TrialBalancePage.tarih')}</Label>
            <Input
              type="date"
              value={date}
              onChange={(e) => { setDate(e.target.value); onReportDateChange?.(e.target.value); }}
              className="w-[160px]"
              data-testid="input-tb-date"
            />
          </div>
          <Button variant="outline" onClick={load} disabled={loading} data-testid="button-tb-refresh">
            <RefreshCw className={`h-4 w-4 mr-1 ${loading ? "animate-spin" : ""}`} /> {t('cm.pages_TrialBalancePage.yenile')}
          </Button>
        </div>
      </div>

      {!data && loading && (
        <div className="text-center py-12 text-muted-foreground">{t('cm.pages_TrialBalancePage.yukleniyor')}</div>
      )}
      {error && <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800">
        <p className="font-semibold">Mutabakat raporu alınamadı</p><p>{String(error)}</p>
        <p>Bu durum sıfır bakiye veya dengeli sonuç anlamına gelmez.</p>
      </div>}

      {data && (
        <>
          {data.revenue.posting_pending && (
            <div className="rounded-lg border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-900" data-testid="room-revenue-source-notice">
              Oda geliri henüz folyoya işlenmediği için dolu odaların tahakkuk eden konaklama tutarı kullanılıyor. Gün sonu tamamlandığında rapor otomatik olarak folyo kayıtlarını esas alır.
            </div>
          )}

          {data.missingRates > 0 && <p className="text-sm text-amber-800">{data.missingRates} hareketin kayıtlı işlem kuru doğrulanamadı. Etkilenen tutarlar boş gösterilir.</p>}
          {/* Günlük gelir / tahsilat karşılaştırması */}
          <Card className={data.balance_check.in_balance ? "border-emerald-500" : "border-amber-500"}>
            <CardContent className="pt-6 flex flex-col items-start gap-3 sm:flex-row sm:items-center">
              {data.balance_check.in_balance ? (
                <CheckCircle2 className="h-6 w-6 shrink-0 text-emerald-600" />
              ) : (
                <AlertCircle className="h-6 w-6 shrink-0 text-amber-600" />
              )}
              <div className="min-w-0 flex-1 [overflow-wrap:anywhere]">
                <div className="font-medium">
                  {data.balance_check.in_balance === null ? "Gelir ve tahsilat farkı doğrulanamadı" : data.balance_check.in_balance
                    ? "Günlük gelir ve tahsilat eşit"
                    : "Günlük gelir ve tahsilat farklı"}
                </div>
                <div className="text-xs text-muted-foreground">
                  Fark: {money(data.balance_check.revenue_minus_payments, data.currency, data.balance_check.by_currency)}
                  {data.balance_check.basis === 'net_operating_revenue_minus_collections' && ' · Net gelir − geçerli tahsilat; para birimleri ayrı karşılaştırılır'}
                  {" · "}Bu bir muhasebe dengesizliği değildir; ön ödeme, açık folyo ve farklı gün tahsilatları nedeniyle oluşabilir
                </div>
              </div>
              {data.last_night_audit && (
                <Badge variant="outline" className="max-w-full whitespace-normal">
                  Son gün sonu: {data.last_night_audit.status || "—"}
                  {data.last_night_audit.audit_date ? ` · ${data.last_night_audit.audit_date.slice(0, 10)}` : ""}
                </Badge>
              )}
            </CardContent>
          </Card>

          {/* KPI grid */}
          <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-3">
            <MetricCard
              icon={Building}
              label="Doluluk"
              value={`%${data.occupancy.occupancy_pct}`}
              sub={`${data.occupancy.occupied}/${data.occupancy.total_rooms} oda · ${data.occupancy.out_of_order} satışa kapalı${data.occupancy.basis === "booking_span" ? " · tarih bazlı" : ""}`}
            />
            <MetricCard
              icon={TrendingUp}
              label="ADR"
              value={money(data.revenue.adr, data.revenue.currency || data.currency, data.revenue.adr_by_currency)}
              sub={`Ücretli satılan oda başına · RevPAR ${money(data.revenue.revpar, data.revenue.currency || data.currency, data.revenue.revpar_by_currency)} · ${data.revenue.room_revenue_source === 'mixed' ? 'Para birimine göre karma kaynak' : data.revenue.room_revenue_source === 'accrued' ? 'Tahakkuk eden' : 'Folyoya işlenen'}`}
            />
            <MetricCard
              icon={Wallet}
              label="Net günlük gelir"
              value={money(data.revenue.net_total === undefined ? data.revenue.total : data.revenue.net_total, data.revenue.currency || data.currency, data.revenue.net_total_by_currency || data.revenue.total_by_currency)}
              sub={`Brüt ${money(data.revenue.total, data.revenue.currency || data.currency, data.revenue.total_by_currency)} · Fiyat düzeltmesi ${money(data.revenue.adjustments === undefined ? 0 : data.revenue.adjustments, data.currency, data.revenue.adjustments_by_currency)}`}
              color="text-emerald-600"
            />
            <MetricCard
              icon={ArrowDownToLine}
              label={t('cm.pages_TrialBalancePage.toplam_tahsilat')}
              value={money(data.payments.total, data.payments.currency || data.currency, data.payments.total_by_currency)}
              sub={`${Object.keys(data.payments.by_method).length} ödeme yöntemi`}
              color="text-blue-600"
            />
          </div>

          {/* Hareket grid */}
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
            <MetricCard
              icon={ArrowDownToLine}
              label="Giriş"
              value={data.movements.arrivals}
              sub="Seçili gün giriş"
            />
            <MetricCard
              icon={ArrowUpFromLine}
              label="Çıkış"
              value={data.movements.departures}
              sub="Seçili gün çıkış"
            />
            <MetricCard
              icon={Users}
              label="Otelde"
              value={data.movements.in_house}
              sub="Konaklayan rezervasyon"
            />
            <MetricCard
              icon={AlertCircle}
              label="Gelmeyen"
              value={data.movements.no_shows}
              sub="Gelmeyen rezervasyon"
              color={data.movements.no_shows > 0 ? "text-amber-600" : ""}
            />
          </div>

          <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
            {/* Gelir kategori */}
            <Card>
              <CardHeader>
                <CardTitle>{t('cm.pages_TrialBalancePage.gelir_kategori_bazli')}</CardTitle>
                <CardDescription>Oda geliri gün sonu öncesinde tahakkuktan, diğer gelirler folyo hareketlerinden alınır.</CardDescription>
              </CardHeader>
              <CardContent>
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>Kategori</TableHead>
                      <TableHead className="text-right">{t('cm.pages_TrialBalancePage.tutar')}</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    <TableRow>
                      <TableCell className="font-medium">{t('cm.pages_TrialBalancePage.oda_geliri')}</TableCell>
                      <TableCell className="text-right font-medium">{money(data.revenue.rooms, data.revenue.currency || data.currency, data.revenue.rooms_by_currency)}</TableCell>
                    </TableRow>
                    {Object.keys(data.revenue.by_category).length === 0 ? (
                      <TableRow>
                        <TableCell colSpan={2} className="text-center text-muted-foreground py-4">
                          {t('cm.pages_TrialBalancePage.bu_gune_ait_folio_charge_yok')}
                        </TableCell>
                      </TableRow>
                    ) : (
                      Object.entries(data.revenue.by_category).map(([k, v]) => (
                        <TableRow key={k}>
                          <TableCell>{CATEGORY_LABELS[k] || k}</TableCell>
                          <TableCell className="text-right">{money(v, data.revenue.currency || data.currency, data.revenue.by_category_currency?.[k])}</TableCell>
                        </TableRow>
                      ))
                    )}
                    <TableRow className="border-t-2">
                      <TableCell className="font-semibold">Brüt gelir</TableCell>
                      <TableCell className="text-right font-semibold text-emerald-700">
                        {money(data.revenue.total, data.revenue.currency || data.currency, data.revenue.total_by_currency)}
                      </TableCell>
                    </TableRow>
                    <TableRow><TableCell>Fiyat düzeltmesi (tahsilat değildir)</TableCell><TableCell className="text-right">{money(data.revenue.adjustments === undefined ? 0 : data.revenue.adjustments, data.currency, data.revenue.adjustments_by_currency)}</TableCell></TableRow>
                    <TableRow><TableCell className="font-semibold">Net günlük gelir</TableCell><TableCell className="text-right font-semibold">{money(data.revenue.net_total === undefined ? data.revenue.total : data.revenue.net_total, data.currency, data.revenue.net_total_by_currency || data.revenue.total_by_currency)}</TableCell></TableRow>
                  </TableBody>
                </Table>
              </CardContent>
            </Card>

            {/* Ödeme yöntemi */}
            <Card>
              <CardHeader>
                <CardTitle>{t('cm.pages_TrialBalancePage.tahsilat_odeme_yontemi')}</CardTitle>
                <CardDescription>Seçili gündeki geçerli tahsilatların ödeme yöntemine göre dağılımı.</CardDescription>
              </CardHeader>
              <CardContent>
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead>{t('cm.pages_TrialBalancePage.yontem')}</TableHead>
                      <TableHead className="text-right">Adet</TableHead>
                      <TableHead className="text-right">{t('cm.pages_TrialBalancePage.tutar_5c5cd')}</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {Object.keys(data.payments.by_method).length === 0 ? (
                      <TableRow>
                        <TableCell colSpan={3} className="text-center text-muted-foreground py-4">
                          {t('cm.pages_TrialBalancePage.bu_gune_ait_tahsilat_yok')}
                        </TableCell>
                      </TableRow>
                    ) : (
                      Object.entries(data.payments.by_method).map(([k, v]) => (
                        <TableRow key={k}>
                          <TableCell>{PAYMENT_LABELS[k] || k}</TableCell>
                          <TableCell className="text-right">{v.count}</TableCell>
                          <TableCell className="text-right">{money(v.total, v.currency || data.payments.currency || data.currency, v.by_currency)}</TableCell>
                        </TableRow>
                      ))
                    )}
                    <TableRow className="border-t-2">
                      <TableCell className="font-semibold">{t('cm.pages_TrialBalancePage.toplam_29757')}</TableCell>
                      <TableCell />
                      <TableCell className="text-right font-semibold text-blue-700">
                        {money(data.payments.total, data.payments.currency || data.currency, data.payments.total_by_currency)}
                      </TableCell>
                    </TableRow>
                  </TableBody>
                </Table>
              </CardContent>
            </Card>
          </div>

          {/* Ledger durumu */}
          <Card>
            <CardHeader>
              <CardTitle>Defter Durumu</CardTitle>
              <CardDescription>Açık folyo alacakları ve kullanılmamış depozito bakiyeleri.</CardDescription>
            </CardHeader>
            <CardContent>
              {data.ledger.snapshot_scope === 'current' && <p className="mb-3 text-xs text-muted-foreground" data-testid="current-ledger-scope">{data.originalRevenue ? 'Defter bakiyeleri açık iş gününün güncel durumunu gösterir.' :
                'Defter bakiyeleri güncel durumu gösterir. Seçili rapor gününün tarihsel kapanış bakiyesi değildir.'}</p>}
              {data.ledger.snapshot_scope === 'closed' && <p className="mb-3 text-xs text-muted-foreground">Seçili iş gününün kapanış arşivi.</p>}
              {data.ledger.snapshot_scope === 'unavailable' && <p className="mb-3 text-sm text-amber-800">Seçili iş gününe ait kapanış bakiyesi arşivde yok.</p>}
              {data.ledger.unverified_balances?.length > 0 && <p className="mb-3 text-sm text-amber-800">
                Kaynağı veya kuru doğrulanamayan bakiyeler boş gösterilir ({data.ledger.unverified_balances.join(', ')}).
              </p>}
              <div className="grid grid-cols-1 md:grid-cols-4 gap-3">
                <MetricCard
                  icon={Wallet}
                  label="Açık Folyo Alacağı"
                  value={money(data.ledger.ar_balance, data.ledger.currency || data.currency, data.ledger.ar_balance_by_currency)}
                  sub="Açık folyoların pozitif defter bakiyeleri"
                  color={data.ledger.ar_balance > 0 ? "text-amber-600" : ""}
                />
                <MetricCard
                  icon={ArrowDownToLine}
                  label="Depozito Bakiyesi"
                  value={money(data.ledger.deposit_balance, data.ledger.currency || data.currency, data.ledger.deposit_balance_by_currency)}
                  sub="Henüz kullanılmamış depozito"
                />
                <MetricCard
                  icon={ArrowDownToLine}
                  label="İade Edilebilir Depozito"
                  value={data.ledger.security_fund_balance_by_currency === undefined ? 'Raporlanmadı' : money(data.ledger.security_fund_balance, data.ledger.currency || data.currency, data.ledger.security_fund_balance_by_currency)}
                  sub="Henüz iade edilmemiş veya misafir hesabına kullanılmamış tutar. Gelir ve yeni tahsilat değildir."
                />
                <MetricCard
                  icon={ClipboardCheck}
                  label={t('cm.pages_TrialBalancePage.acik_folio')}
                  value={data.ledger.open_folios}
                  sub="Kapanmamış folio sayısı"
                  color={data.ledger.open_folios > 0 ? "text-amber-600" : ""}
                />
              </div>
            </CardContent>
          </Card>

          {data.originalRevenue && Object.keys(data.originalRevenue).some(code => code !== data.currency) &&
            <details className="rounded border p-3 text-sm">
              <summary>Gelirin özgün para birimi dökümü</summary>
              <p>{formatCurrencyBreakdown(data.originalRevenue, null, data.currency)}</p>
            </details>}

          <div className="text-xs text-muted-foreground text-right">
            {t('cm.pages_TrialBalancePage.uretildi')} {data.generated_at?.slice(0, 19).replace("T", " ")}
          </div>
        </>
      )}
    </div>
  );
}
