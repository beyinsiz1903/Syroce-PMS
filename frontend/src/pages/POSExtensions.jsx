import POSTerminalReconciliation from '@/components/POSTerminalReconciliation';
import { PageHeader } from '@/components/ui/page-header';
import POSOutletOperations from '@/components/POSOutletOperations';
import { toast } from "sonner";
import { t } from "i18next";
import { useState, useEffect, useCallback } from "react";
import { useNavigate } from "react-router-dom";
import { ArrowLeft, RefreshCw, SlidersHorizontal } from "lucide-react";
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Input as FormInput } from '@/components/ui/input';
import { parseMoneyInput } from '@/lib/moneyInput';
import { cachedTenantCurrency, formatCurrency } from '@/lib/currency';
import { formatHotelEventTimestamp, HOTEL_EVENT_TIME_ZONE_LABEL } from '@/lib/hotelEventTime';
const money = (value, currency = cachedTenantCurrency()) => formatCurrency(value, currency, { decimals: 2 });
export function ShiftAuditDetails({ shift }) {
  return <div className="mt-2 space-y-1 text-xs text-gray-500">
    <p>Vardiya no: {shift.id || '—'}</p>
    {shift.business_date ? <p>İş günü: {shift.business_date}</p> : <p>İş günü kaydı yok; açılış tarihinden türetilmez.</p>}
    <p>Açılış: {formatHotelEventTimestamp(shift.opened_at)}</p>
    {shift.status === 'closed' && <p>Kapanış: {formatHotelEventTimestamp(shift.closed_at)}</p>}
    <p>{HOTEL_EVENT_TIME_ZONE_LABEL}</p>
    {Number.isInteger(shift.tx_count) && <p>İşlem sayısı: {shift.tx_count}</p>}
    {typeof shift.cash_sales === 'number' && Number.isFinite(shift.cash_sales) && <p>İade sonrası nakit satış: {money(shift.cash_sales, shift.currency)}</p>}
  </div>;
}
const TABS = [{ id: "stock", label: "Stok kurtarma" }, {
  id: "currency",
  label: "Çoklu Döviz"
}, {
  id: "happyhour",
  label: "Happy Hour"
}, {
  id: "allinclusive",
  label: "Her Şey Dahil"
}, {
  id: "coupons",
  label: "Kuponlar"
}, {
  id: "loyalty",
  label: "Sadakat Puanı"
}, {
  id: "shifts",
  label: "Vardiya"
}, {
  id: "terminals",
  labelKey: "posContinuity.terminalReconciliation"
}, {
  id: "barcode",
  label: "Barkod"
}, {
  id: "print",
  label: "Fiş Yazıcı"
}, {
  id: "fiscal",
  label: "Mali Yazıcı"
}, {
  id: "outletOperations",
  label: null
}];
async function apiFetch(path, opts = {}) {
  const headers = {
    "Content-Type": "application/json",
    ...(opts.headers || {})
  };
  // credentials: 'include' sends the httpOnly cookie automatically.
  let res;
  try { res = await fetch(path, {
    ...opts,
    headers,
    credentials: "include"
  }); } catch { res = { ok: false, status: 0, json: async () => ({ detail: "Sunucuya ulaşılamadı. İşlemin sonucunu kontrol ederek yeniden deneyin." }) }; }
  let body = null;
  try {
    body = await res.json();
  } catch {
    body = null;
  }
  const message = res.ok ? "İşlem tamamlandı" : (typeof body?.detail === "string" ? body.detail : body?.detail?.message || "İşlem tamamlanamadı; yetkinizi ve alanları kontrol edin.");
  if (!res.ok) toast.error(message);
  if (opts.method && opts.method !== "GET" || !res.ok) window.dispatchEvent(new CustomEvent("pos-extension-result", { detail: { time: new Date().toLocaleTimeString("tr-TR"), status: res.ok ? "completed" : "failed", message } }));
  return {
    status: res.status,
    ok: res.ok,
    body: body || {}
  };
}
function Section({
  title,
  children
}) {
  return (
    <Card className="mb-4 shadow-sm">
      <CardHeader className="pb-4"><CardTitle className="text-base">{title}</CardTitle></CardHeader>
      <CardContent>{children}</CardContent>
    </Card>
  );
}
function Input({
  label,
  value,
  onChange,
  type = "text",
  money = false,
  placeholder
}) {
  return <label className="block mb-2">
      <span className="mb-1 block text-sm font-medium">{label}</span>
      <FormInput type={money ? "text" : type} inputMode={money ? "decimal" : undefined} autoComplete={money ? "off" : undefined} value={value ?? ""} onChange={e => onChange(e.target.value)} placeholder={placeholder || (money ? "Örn. 150,74" : undefined)} />
    </label>;
}
function Btn({
  children,
  onClick,
  variant = "primary",
  disabled
}) {
  const [pending, setPending] = useState(false);
  return (
    <Button type="button" variant={variant === "primary" ? "default" : variant} onClick={async () => { setPending(true); try { await onClick(); } catch { toast.error("İşlem tamamlanamadı. Yeniden deneyin."); } finally { setPending(false); } }} disabled={disabled || pending}>
      {pending ? "İşleniyor…" : children}
    </Button>
  );
}
const LABELS = {
  currency_code: 'Para birimi', base_currency: 'Tesis para birimi', rate_to_base: 'Kur', valid_at: 'Geçerlilik',
  code: 'Kod', name: 'Ad', active: 'Etkin', status: 'Durum', balance: 'Puan bakiyesi',
  discount_type: 'İndirim türü', discount_value: 'İndirim', used_count: 'Kullanım', max_uses: 'Kullanım limiti',
  min_amount: 'Asgari tutar', plan_codes: 'Pansiyon kodları', categories: 'Kategoriler', item_ids: 'Ürünler',
  excluded_item_ids: 'Hariç ürünler', outlet_ids: 'Satış noktaları', require_wristband: 'Bileklik zorunlu', start_time: 'Başlangıç', end_time: 'Bitiş', days_of_week: 'Günler',
  guest_id: 'Misafir numarası', points: 'Puan', kind: 'İşlem', created_at: 'Oluşturulma', updated_at: 'Güncellenme',
  earn_points_per_unit: 'Birim tutar başına puan', redeem_value_per_point: 'Puan karşılığı',
  min_redeem_points: 'Asgari kullanım', lifetime_earned: 'Toplam kazanılan', lifetime_redeemed: 'Toplam kullanılan',
  barcode: 'Barkod', menu_item_id: 'Ürün numarası', item_id: 'Ürün numarası', item_name: 'Ürün', quantity: 'Adet',
  order_id: 'Adisyon numarası', order_number: 'Adisyon', station: 'İstasyon', printer_id: 'Yazıcı',
  attempts: 'Deneme', last_error: 'Son hata', error: 'Hata', message: 'Sonuç', valid: 'Geçerli',
  success: 'Başarılı', reason: 'Açıklama', amount: 'Tutar', discount_amount: 'İndirim tutarı',
  final_amount: 'Son tutar', amount_base: 'Tesis para biriminde tutar', amount_foreign: 'Döviz tutarı',
  opening_float: 'Açılış nakdi', closing_cash: 'Kapanış nakdi', expected_cash: 'Beklenen nakit',
  difference: 'Fark', outlet_id: 'Satış noktası', opened_at: 'Açılış', closed_at: 'Kapanış',
  payment_method: 'Ödeme yöntemi', job_type: 'İş türü', type: 'Tür', note: 'Not',
  driver: 'Cihaz sürücüsü', fiscal_no: 'Mali belge numarası', z_no: 'Z numarası',
  opening_cash: 'Açılış nakdi', counted_cash_total: 'Sayılan nakit', expected_cash_total: 'Beklenen nakit',
  cash_sales: 'Nakit hareket toplamı', variance: 'Kasa farkı', tx_count: 'İşlem sayısı',
  stock_consumption_status: 'Stok tüketimi', stock_restore_status: 'İade stoğu',
  stock_consumption_status_error: 'Tüketim hatası', stock_restore_status_error: 'İade hatası',
};
const STATES = { pending: 'Bekliyor', dispatching: 'Baskı sonucu bekleniyor', queued: 'Kuyrukta', completed: 'Tamamlandı', failed: 'Başarısız',
  sent: 'Gönderildi', printed: 'Yazdırıldı', running: 'Çalışıyor', open: 'Açık', closed: 'Kapalı',
  percent: 'Yüzde', amount: 'Tutar', cash: 'Nakit', card: 'Kart', simulated: 'Simülasyon' };
function Cell({ value }) {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'boolean') return <span className="rounded bg-gray-100 px-2">{value ? 'Evet' : 'Hayır'}</span>;
  if (Array.isArray(value)) return value.every(v => typeof v !== 'object') ? value.join(', ') : <ResultTable data={value} />;
  if (typeof value === 'object') return <ResultTable data={value} />;
  return <span className={STATES[value] ? 'rounded bg-gray-100 px-2 py-1' : ''}>{STATES[value] || String(value)}</span>;
}
export function ResultTable({ data }) {
  if (!data || Array.isArray(data) && !data.length) return <p className="text-sm text-gray-500">Kayıt bulunamadı.</p>;
  if (!Array.isArray(data)) {
    if (typeof data !== 'object') return <Cell value={data} />;
    const fields = Object.entries(data).filter(([key]) => LABELS[key]);
    const nested = Object.entries(data).filter(([key, value]) => !LABELS[key] && value && typeof value === 'object');
    return <div><dl className="grid grid-cols-2 gap-2 text-sm">{fields.map(([key, value]) => <div key={key}><dt className="text-gray-500">{LABELS[key]}</dt><dd><Cell value={value} /></dd></div>)}</dl>{nested.map(([key, value]) => <ResultTable key={key} data={value} />)}{!fields.length && !nested.length && <p>İşlem sonucu kaydedildi.</p>}</div>;
  }
  const keys = Object.keys(LABELS).filter(key => data.some(row => row && Object.hasOwn(row, key)));
  return <div className="overflow-x-auto"><table className="w-full text-left text-sm"><thead><tr>{keys.map(key => <th className="p-2 border-b" key={key}>{LABELS[key]}</th>)}</tr></thead><tbody>{data.map((row, index) => <tr key={row.id || index}>{keys.map(key => <td className="p-2 border-b" key={key}><Cell value={row[key]} /></td>)}</tr>)}</tbody></table></div>;
}

function StockTab() {
  const [jobs, setJobs] = useState([]);
  const load = useCallback(async () => {
    const result = await apiFetch('/api/pos/v2/stock/recovery');
    if (result.ok) setJobs(result.body.jobs || []);
  }, []);
  useEffect(() => { load(); }, [load]);
  return <Section title="Stok kurtarma kuyruğu">
    <p className="text-sm mb-3">Tahsilat tekrar yapılmaz. Eksik stok girişini veya bağlantıyı düzelttikten sonra yeniden çalıştırın. İlk 200 bekleyen işlem gösterilir.</p>
    <Btn onClick={load}>Yenile</Btn>
    {!jobs.length && <p>Bekleyen stok işlemi yok.</p>}
    {jobs.map(job => <div key={job.id} className="border rounded p-3 my-2"><ResultTable data={job} />
      <Btn onClick={async () => {
        const result = await apiFetch(`/api/pos/v2/stock/recovery/${encodeURIComponent(job.id)}/retry`, { method: 'POST' });
        if (result.ok) await load();
      }}>Stoğu yeniden işle</Btn></div>)}
  </Section>;
}

// ── Tabs ────────────────────────────────────────────────────────────
function CurrencyTab() {
  const [code, setCode] = useState("USD");
  const [rate, setRate] = useState("32.5");
  const [rates, setRates] = useState([]);
  const [last, setLast] = useState(null);
  const load = useCallback(async () => {
    const r = await apiFetch("/api/pos/ext/currency/rates?limit=20");
    if (r.ok) setRates(r.body.rates || []);
  }, []);
  useEffect(() => {
    load();
  }, [load]);
  return <>
      <Section title={t("cm.pages_POSExtensions.kur_tan\u0131mla")}>
        <Input label={t("cm.pages_POSExtensions.d\xF6viz_kodu")} value={code} onChange={setCode} placeholder={t("cm.pages_POSExtensions.usd_eur_gbp")} />
        <Input label={`1 birim dövizin ${cachedTenantCurrency()} karşılığı`} value={rate} onChange={setRate} money />
        <div className="flex gap-2 mt-2">
          <Btn onClick={async () => {
          const r = await apiFetch("/api/pos/ext/currency/rates", {
            method: "POST",
            body: JSON.stringify({
              currency_code: code,
              base_currency: cachedTenantCurrency(),
              rate_to_base: parseMoneyInput(rate)
            })
          });
          setLast(r);
          await load();
        }}>{t("cm.pages_POSExtensions.kaydet")}</Btn>
          <Btn variant="outline" onClick={load}><RefreshCw className="w-4 h-4 inline" />{t("cm.pages_POSExtensions.yenile")}</Btn>
        </div>
      </Section>
      <Section title={t("cm.pages_POSExtensions.tan\u0131ml\u0131_kurlar")}>
        <ResultTable data={rates} />
      </Section>
      {last && <Section title={t("cm.pages_POSExtensions.son_i\u015Flem_yan\u0131t\u0131")}><ResultTable data={last} /></Section>}
    </>;
}
function HappyHourTab() {
  const [name, setName] = useState("İndirimli Çay Saati");
  const [start, setStart] = useState("14:00");
  const [end, setEnd] = useState("17:00");
  const [pct, setPct] = useState("20");
  const [rules, setRules] = useState([]);
  const load = async () => {
    const r = await apiFetch("/api/pos/ext/happy-hour/rules");
    if (r.ok) setRules(r.body.rules || []);
  };
  useEffect(() => {
    load();
  }, []);
  return <>
      <Section title={t("cm.pages_POSExtensions.kural_olu\u015Ftur")}>
        <Input label={t("cm.pages_POSExtensions.kural_ad\u0131")} value={name} onChange={setName} />
        <Input label={t("cm.pages_POSExtensions.ba\u015Flang\u0131\xE7_hh_mm")} value={start} onChange={setStart} />
        <Input label={t("cm.pages_POSExtensions.biti\u015F_hh_mm")} value={end} onChange={setEnd} />
        <Input label={t("cm.pages_POSExtensions.i_ndirim")} value={pct} onChange={setPct} type="number" />
        <Btn onClick={async () => {
        await apiFetch("/api/pos/ext/happy-hour/rules", {
          method: "POST",
          body: JSON.stringify({
            name,
            start_time: start,
            end_time: end,
            discount_type: "percent",
            discount_value: Number(pct),
            days_of_week: [0, 1, 2, 3, 4, 5, 6]
          })
        });
        await load();
      }}>{t("cm.pages_POSExtensions.kaydet")}</Btn>
      </Section>
      <Section title={t("cm.pages_POSExtensions.tan\u0131ml\u0131_kurallar")}><ResultTable data={rules} /></Section>
    </>;
}
const splitList = value => String(value || "").split(",").map(item => item.trim()).filter(Boolean);
export function AllInclusiveTab() {
  const [name, setName] = useState("Her şey dahil bar");
  const [plans, setPlans] = useState("AI, UAI");
  const [categories, setCategories] = useState([]);
  const [menuCategories, setMenuCategories] = useState([]);
  const [items, setItems] = useState("");
  const [excluded, setExcluded] = useState("");
  const [outlets, setOutlets] = useState("");
  const [start, setStart] = useState("10:00");
  const [end, setEnd] = useState("23:00");
  const [wristband, setWristband] = useState(false);
  const [rules, setRules] = useState([]);
  const [bookingId, setBookingId] = useState("");
  const [code, setCode] = useState("");
  const load = async () => {
    const r = await apiFetch("/api/pos/ext/all-inclusive/rules");
    if (r.ok) setRules(r.body.rules || []);
    const c = await apiFetch("/api/pos/ext/all-inclusive/categories");
    if (c.ok) setMenuCategories(c.body.categories || []);
  };
  const toggleCategory = name => setCategories(current => current.includes(name) ? current.filter(item => item !== name) : [...current, name]);
  useEffect(() => {
    load();
  }, []);
  return <>
      <Section title="Pansiyona göre ücretsiz ürünler">
        <p className="mb-3 text-sm text-gray-600">Oda hesabına aktarılan adisyonda, misafirin pansiyon kodu bu kurala uyuyorsa seçilen ürünler folyoya 0 TL yazılır; diğer ürünler normal fiyatla aktarılır.</p>
        <Input label="Kural adı" value={name} onChange={setName} />
        <Input label="Pansiyon kodları (virgülle)" value={plans} onChange={setPlans} placeholder="AI, UAI" />
        <fieldset className="mb-3" data-testid="all-inclusive-categories">
          <legend className="mb-1 text-sm font-medium">Dahil kategoriler</legend>
          {menuCategories.length === 0
            ? <p className="text-sm text-gray-500" data-testid="all-inclusive-categories-empty">Menüde henüz kategori yok. Önce menü ürünlerine kategori verin ya da aşağıya ürün numarası yazın.</p>
            : <div className="flex flex-wrap gap-3">
                {menuCategories.map(name => <label key={name} className="flex items-center gap-2 text-sm">
                    <input type="checkbox" checked={categories.includes(name)} onChange={() => toggleCategory(name)} data-testid={`all-inclusive-category-${name}`} />
                    {name}
                  </label>)}
              </div>}
        </fieldset>
        <Input label="Dahil ürün numaraları (virgülle)" value={items} onChange={setItems} />
        <Input label="Hariç ürün numaraları (virgülle)" value={excluded} onChange={setExcluded} />
        <Input label="Satış noktaları (boş: hepsi)" value={outlets} onChange={setOutlets} />
        <Input label="Başlangıç (SS:DD)" value={start} onChange={setStart} />
        <Input label="Bitiş (SS:DD)" value={end} onChange={setEnd} />
        <label className="mb-3 flex items-center gap-2 text-sm">
          <input type="checkbox" checked={wristband} onChange={e => setWristband(e.target.checked)} data-testid="all-inclusive-wristband-required" />
          Bileklik kodu zorunlu
        </label>
        <Btn onClick={async () => {
        await apiFetch("/api/pos/ext/all-inclusive/rules", {
          method: "POST",
          body: JSON.stringify({
            name,
            plan_codes: splitList(plans),
            categories,
            item_ids: splitList(items),
            excluded_item_ids: splitList(excluded),
            outlet_ids: splitList(outlets),
            start_time: start,
            end_time: end,
            require_wristband: wristband
          })
        });
        await load();
      }}>Kaydet</Btn>
      </Section>
      <Section title="Tanımlı her şey dahil kuralları">
        <ResultTable data={rules} />
        {rules.map(rule => <div key={rule.id} className="mt-2"><Btn variant="outline" onClick={async () => { await apiFetch(`/api/pos/ext/all-inclusive/rules/${rule.id}`, { method: "DELETE" }); await load(); }}>{rule.name} kuralını sil</Btn></div>)}
      </Section>
      <Section title="Bileklik ver">
        <Input label="Rezervasyon numarası" value={bookingId} onChange={setBookingId} />
        <Input label="Bileklik kodu (boş: kaldır)" value={code} onChange={setCode} />
        <Btn onClick={async () => {
        await apiFetch("/api/pos/ext/all-inclusive/wristbands", {
          method: "POST",
          body: JSON.stringify({ booking_id: bookingId, code: code || null })
        });
      }}>Kaydet</Btn>
      </Section>
    </>;
}
function CouponsTab() {
  const [code, setCode] = useState("WELCOME10");
  const [pct, setPct] = useState("10");
  const [coupons, setCoupons] = useState([]);
  const [validateAmount, setValidateAmount] = useState("100");
  const [last, setLast] = useState(null);
  const load = async () => {
    const r = await apiFetch("/api/pos/ext/coupons");
    if (r.ok) setCoupons(r.body.coupons || []);
  };
  useEffect(() => {
    load();
  }, []);
  return <>
      <Section title={t("cm.pages_POSExtensions.kupon_olu\u015Ftur")}>
        <Input label={t("cm.pages_POSExtensions.kod")} value={code} onChange={setCode} />
        <Input label={t("cm.pages_POSExtensions.i_ndirim")} value={pct} onChange={setPct} type="number" />
        <Btn onClick={async () => {
        await apiFetch("/api/pos/ext/coupons", {
          method: "POST",
          body: JSON.stringify({
            code,
            discount_type: "percent",
            discount_value: Number(pct),
            max_uses: 100
          })
        });
        await load();
      }}>{t("cm.pages_POSExtensions.kaydet")}</Btn>
      </Section>
      <Section title={t("cm.pages_POSExtensions.do\u011Frula")}>
        <Input label={`Tutar (${cachedTenantCurrency()})`} value={validateAmount} onChange={setValidateAmount} money />
        <Btn variant="outline" onClick={async () => {
        const r = await apiFetch("/api/pos/ext/coupons/validate", {
          method: "POST",
          body: JSON.stringify({
            code,
            amount: parseMoneyInput(validateAmount)
          })
        });
        setLast(r.body);
      }}>{t("cm.pages_POSExtensions.kontrol_et")}</Btn>
        {last && <ResultTable data={last} />}
      </Section>
      <Section title={t("cm.pages_POSExtensions.tan\u0131ml\u0131_kuponlar")}><ResultTable data={coupons} /></Section>
    </>;
}
function LoyaltyTab() {
  const [guestId, setGuestId] = useState("");
  const [balance, setBalance] = useState(null);
  const [settings, setSettings] = useState(null);
  const load = async () => {
    const s = await apiFetch("/api/pos/ext/loyalty/settings");
    if (s.ok) setSettings(s.body);
  };
  useEffect(() => {
    load();
  }, []);
  return <>
      <Section title={t("cm.pages_POSExtensions.program_ayarlar\u0131")}><ResultTable data={settings} /></Section>
      <Section title={t("cm.pages_POSExtensions.misafir_bakiyesi")}>
        <Input label={t("cm.pages_POSExtensions.misafir_id")} value={guestId} onChange={setGuestId} />
        <Btn variant="outline" disabled={!guestId.trim()} onClick={async () => {
        const r = await apiFetch(`/api/pos/ext/loyalty/balance?guest_id=${encodeURIComponent(guestId.trim())}`);
        setBalance(r.body);
      }}>{t("cm.pages_POSExtensions.bakiye_sorgula")}</Btn>
        {balance && <ResultTable data={balance} />}
      </Section>
    </>;
}
function ShiftsTab() {
  const currency = cachedTenantCurrency();
  const [outlet, setOutlet] = useState("");
  const [opening, setOpening] = useState("500");
  const [counted, setCounted] = useState({});
  const [shifts, setShifts] = useState([]);
  const [outlets, setOutlets] = useState([]);
  const [message, setMessage] = useState("");
  const load = async () => {
    const [shiftResponse, outletResponse] = await Promise.all([
      apiFetch("/api/pos/ext/shifts?limit=20"), apiFetch("/api/pos/outlets"),
    ]);
    if (shiftResponse.ok) setShifts(shiftResponse.body.shifts || []);
    if (outletResponse.ok) {
      const rows = Array.isArray(outletResponse.body) ? outletResponse.body : outletResponse.body?.outlets || [];
      setOutlets(rows);
      setOutlet(current => current || rows[0]?.id || "");
    }
  };
  useEffect(() => {
    load();
  }, []);
  return <>
      <Section title={t("cm.pages_POSExtensions.vardiya_a\xE7")}>
        <label className="block mb-2"><span className="block text-xs font-medium text-gray-700 mb-1">Satış noktası</span>
          <select className="w-full border border-gray-300 rounded px-3 py-2 text-sm" value={outlet} onChange={event => setOutlet(event.target.value)}>
            <option value="">Satış noktası seçin</option>{outlets.map(row => <option key={row.id} value={row.id}>{row.outlet_name || row.name}</option>)}
          </select>
        </label>
        <Input label={t("cm.pages_POSExtensions.a\xE7\u0131l\u0131\u015F_nakit")} value={opening} onChange={setOpening} money />
        <Btn disabled={!outlet} onClick={async () => {
        const response = await apiFetch("/api/pos/ext/shifts/open", {
          method: "POST",
          body: JSON.stringify({
            outlet_id: outlet,
            opening_cash: parseMoneyInput(opening)
          })
        });
        setMessage(response.ok ? "Vardiya açıldı." : response.body?.detail || "Vardiya açılamadı.");
        await load();
      }}>{t("cm.pages_POSExtensions.a\xE7")}</Btn>
        {message && <p className="mt-2 text-sm text-gray-700" role="status">{message}</p>}
      </Section>
      <Section title={t("cm.pages_POSExtensions.vardiyalar")}>
        {shifts.length === 0 ? <p className="text-sm text-gray-500">Henüz vardiya kaydı yok.</p> : <div className="space-y-3">
          {shifts.map(shift => <div key={shift.id} className="rounded-lg border p-3">
            <div className="flex items-start justify-between gap-3"><div><strong>{outlets.find(row => row.id === shift.outlet_id)?.outlet_name || outlets.find(row => row.id === shift.outlet_id)?.name || 'Satış noktası'}</strong><p className="text-xs text-gray-500">{shift.status === 'open' ? 'Açık vardiya' : 'Kapanmış vardiya'} · Açılış nakdi {money(shift.opening_cash || 0, shift.currency || currency)}</p></div><span className={`rounded-full px-2 py-1 text-xs font-semibold ${shift.status === 'open' ? 'bg-emerald-100 text-emerald-700' : 'bg-gray-100 text-gray-700'}`}>{shift.status === 'open' ? 'Açık' : 'Kapalı'}</span></div>
            <ShiftAuditDetails shift={shift} />
            {shift.status === 'open' ? <div className="mt-3 flex items-end gap-2"><div className="flex-1"><Input label={`Sayılan kasa toplamı (${shift.currency || currency})`} value={counted[shift.id] || ''} onChange={value => setCounted(previous => ({ ...previous, [shift.id]: value }))} money /></div><Btn disabled={!Number.isFinite(parseMoneyInput(counted[shift.id] || ''))} onClick={async () => { const response = await apiFetch(`/api/pos/ext/shifts/${shift.id}/close`, { method: 'POST', body: JSON.stringify({ counted_cash_total: parseMoneyInput(counted[shift.id]) }) }); setMessage(response.ok ? `Vardiya kapandı. Kasa farkı: ${money(response.body?.shift?.variance || 0, response.body?.shift?.currency || shift.currency || currency)}` : response.body?.detail || 'Vardiya kapatılamadı.'); if (response.ok) setCounted(previous => ({ ...previous, [shift.id]: '' })); await load(); }}>Sayımı Onayla ve Kapat</Btn></div> : <div className="mt-2 grid grid-cols-3 gap-2 text-sm"><div><span className="text-gray-500">Beklenen</span><strong className="block">{money(shift.expected_cash_total || 0, shift.currency || currency)}</strong></div><div><span className="text-gray-500">Sayılan</span><strong className="block">{money(shift.counted_cash_total || 0, shift.currency || currency)}</strong></div><div><span className="text-gray-500">Fark</span><strong className={`block ${Number(shift.variance || 0) === 0 ? 'text-emerald-700' : 'text-red-700'}`}>{money(shift.variance || 0, shift.currency || currency)}</strong></div></div>}
          </div>)}
        </div>}
      </Section>
    </>;
}
function BarcodeTab() {
  const [barcode, setBarcode] = useState("");
  const [menuItems, setMenuItems] = useState([]);
  const [menuItemId, setMenuItemId] = useState('');
  const [lookupResult, setLookupResult] = useState(null);
  const [maps, setMaps] = useState([]);
  const load = async () => {
    const r = await apiFetch("/api/pos/ext/barcode/map?limit=50");
    if (r.ok) setMaps(r.body.mappings || []);
    const items = await apiFetch('/api/pos/menu-items');
    if (items.ok) setMenuItems(Array.isArray(items.body) ? items.body : items.body.menu_items || []);
  };
  useEffect(() => {
    load();
  }, []);
  return <>
      <Section title={t("cm.pages_POSExtensions.barkod_e\u015Fle")}>
        <Input label={t("cm.pages_POSExtensions.barkod")} value={barcode} onChange={setBarcode} placeholder="8690000000000" />
        <label className="block text-sm">Menü ürünü<select className="my-2 block w-full rounded border p-2" value={menuItemId} onChange={event => setMenuItemId(event.target.value)}><option value="">Ürün seçin</option>{menuItems.map(item => <option key={item.id} value={item.id}>{item.item_name || item.name} · {item.outlet_id}</option>)}</select></label>
        <p className="mb-2 text-xs text-gray-500">Fiyat ve KDV menüden alınır. Barkod için ayrı satış fiyatı tanımlanmaz.</p>
        <div className="flex gap-2 mt-2">
          <Btn disabled={!barcode || !menuItemId} onClick={async () => {
          await apiFetch("/api/pos/ext/barcode/map", {
            method: "POST",
            body: JSON.stringify({
              barcode,
              menu_item_id: menuItemId
            })
          });
          await load();
        }}>{t("cm.pages_POSExtensions.kaydet")}</Btn>
          <Btn variant="outline" disabled={!barcode.trim()} onClick={async () => {
          const r = await apiFetch(`/api/pos/ext/barcode/lookup/${encodeURIComponent(barcode.trim())}`);
          setLookupResult(r.body);
        }}>{t("cm.pages_POSExtensions.sorgula")}</Btn>
        </div>
        {lookupResult && <ResultTable data={lookupResult} />}
      </Section>
      <Section title={t("cm.pages_POSExtensions.e\u015Flemeler")}><ResultTable data={maps} /></Section>
    </>;
}
function PrintTab() {
  const [jobs, setJobs] = useState([]);
  const [last, setLast] = useState(null);
  const load = async () => {
    const r = await apiFetch("/api/pos/ext/print/jobs?limit=20");
    if (r.ok) setJobs(r.body.jobs || []);
  };
  useEffect(() => {
    load();
  }, []);
  return <>
      <Section title={t("cm.pages_POSExtensions.test_fi\u015Fi_bas")}>
        <Btn onClick={async () => {
        const r = await apiFetch("/api/pos/ext/print/jobs", {
          method: "POST",
          body: JSON.stringify({
            kind: "test",
            printer_id: "default",
            copies: 1,
            payload: {
              note: "manual test"
            }
          })
        });
        setLast(r.body);
        if (r.body?.job?.id) {
          await apiFetch(`/api/pos/ext/print/jobs/${r.body.job.id}/dispatch`, {
            method: "POST"
          });
        }
        await load();
      }}>{t("cm.pages_POSExtensions.test_bas")}</Btn>
        {last && <ResultTable data={last} />}
      </Section>
      <Section title={t("cm.pages_POSExtensions.kuyruk")}><ResultTable data={jobs} /></Section>
    </>;
}
function FiscalTab() {
  const [jobs, setJobs] = useState([]);
  const [readiness, setReadiness] = useState(null);
  const [lastResult, setLastResult] = useState(null);
  const load = async () => {
    const r = await apiFetch("/api/pos/ext/fiscal/jobs?limit=20");
    if (r.ok) setJobs(r.body.jobs || []);
    const status = await apiFetch('/api/pos/ext/fiscal/readiness');
    setReadiness(status.ok ? status.body : null);
  };
  useEffect(() => {
    load();
  }, []);
  return <>
      <Section title={t("cm.pages_POSExtensions.mali_yaz\u0131c\u0131_\xF6kc_durumu")}>
        <p className="text-sm text-gray-700">Mali cihaz işlemleri onaylı cihaz entegrasyonu gerektirir. Simülasyon çıktısı mali belge değildir. Üretimde uygun sürücü yoksa işlem engellenir; hata aşağıdaki işlem geçmişinde gösterilir.</p>
        <p role="status" className="mt-2 text-sm text-amber-800">{readiness?.reason || 'Mali cihaz hazırlığı doğrulanamadı; gerçek Z raporu oluşturulamaz.'}</p>
        <div className="mt-2">
          <Btn variant="outline" disabled={!readiness?.can_simulate} onClick={async () => {
          const result = await apiFetch("/api/pos/ext/fiscal/eod", {
            method: "POST"
          });
          setLastResult(result.body);
          await load();
        }}>Z raporu simülasyonu (mali belge değildir)</Btn>
        </div>
        {lastResult && <ResultTable data={lastResult} />}
      </Section>
      <Section title={t("cm.pages_POSExtensions.bekleyen_fiscal_i_\u015F_kuyru\u011Fu")}><ResultTable data={jobs} /></Section>
    </>;
}
const TAB_COMPONENTS = {
  stock: StockTab,
  currency: CurrencyTab,
  happyhour: HappyHourTab,
  allinclusive: AllInclusiveTab,
  coupons: CouponsTab,
  loyalty: LoyaltyTab,
  shifts: ShiftsTab,
  terminals: POSTerminalReconciliation,
  barcode: BarcodeTab,
  print: PrintTab,
  fiscal: FiscalTab,
  outletOperations: POSOutletOperations
};
export default function POSExtensions() {
  const navigate = useNavigate();
  const [tab, setTab] = useState("currency");
  const [history, setHistory] = useState([]);
  useEffect(() => {
    const receive = event => setHistory(rows => [event.detail, ...rows].slice(0, 30));
    window.addEventListener("pos-extension-result", receive);
    return () => window.removeEventListener("pos-extension-result", receive);
  }, []);
  const Comp = TAB_COMPONENTS[tab];
  const tabs = TABS.map(item => item.id === "outletOperations" ? { ...item, label: t("posOutlets.title") } : item);
  return <div className="mx-auto max-w-6xl p-4 sm:p-6">
      <PageHeader
        icon={SlidersHorizontal}
        title={t("cm.pages_POSExtensions.pos_eklentileri")}
        subtitle={t("cm.pages_POSExtensions.\xE7oklu_d\xF6viz_happy_hour_kupon_s")}
        actions={
          <Button type="button" variant="outline" onClick={() => navigate("/pos")}>
            <ArrowLeft aria-hidden="true" />{t("cm.pages_POSExtensions.pos_dashboard")}
          </Button>
        }
      />
      <div className="mb-4 flex flex-wrap gap-1.5 rounded-xl border bg-card p-2">
        {tabs.map(item => (
          <Button
            key={item.id}
            type="button"
            size="sm"
            variant={tab === item.id ? 'default' : 'ghost'}
            aria-pressed={tab === item.id}
            onClick={() => setTab(item.id)}
          >
            {item.labelKey ? t(item.labelKey) : item.label}
          </Button>
        ))}
      </div>
      <Comp />
      {history.length > 0 && <Section title="Bu oturumdaki işlem geçmişi"><ol aria-live="polite">{history.map((row, index) => <li key={index} className={row.status === "failed" ? "text-red-700" : "text-green-700"}>{row.time} · {row.message}</li>)}</ol></Section>}
    </div>;
}
