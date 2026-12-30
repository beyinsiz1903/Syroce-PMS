import { formatHotelEventDay } from '@/lib/displayDate';
import { useState, useEffect, useCallback, useRef } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { useTranslation } from 'react-i18next';
import { useNavigate, useSearchParams } from 'react-router-dom';

import { useCurrency } from '@/context/CurrencyContext';
import { formatCurrency } from '@/lib/currency';
import { canAccessPath } from '@/utils/moduleAccess';
import {
  expenseCategoryLabel,
  invoiceTypeLabel,
  inventoryCategoryLabel,
  inventoryUnitLabel,
  paymentMethodLabel,
} from '@/lib/accountingLabels';
import { ExpenseDialog, SupplierDialog, BankAccountDialog, InventoryDialog } from '@/components/invoice/AccountingDialogs';
import { Dialog, DialogContent, DialogTrigger } from '@/components/ui/dialog';
import InvoiceTemplate from '@/components/invoice/InvoiceTemplate';
import InvoiceFormDialog from '@/components/invoice/InvoiceFormDialog';
import NilveraResendDialog from '@/components/invoice/NilveraResendDialog';
import IncomingInvoicesTab from '@/components/invoice/IncomingInvoicesTab';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import {
  FileText, Plus, Building2, Info,
  Wallet, Package, AlertCircle, Receipt, BarChart3, Inbox,
} from 'lucide-react';

const InvoiceModule = ({ user, tenant, onLogout }) => {
  const { t, i18n } = useTranslation();
  const { code: tenantCurrency } = useCurrency();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const requestedTab = searchParams.get('tab');
  const [activeSection, setActiveSection] = useState(
    ['invoices', 'incoming', 'expenses', 'suppliers', 'banks', 'inventory', 'reports'].includes(requestedTab)
      ? requestedTab
      : 'invoices',
  );
  const [fatal, setFatal] = useState(null);
  const [invoices, setInvoices] = useState([]);
  const [expenses, setExpenses] = useState([]);
  const [suppliers, setSuppliers] = useState([]);
  const [bankAccounts, setBankAccounts] = useState([]);
  const [inventory, setInventory] = useState([]);
  const [cashFlow, setCashFlow] = useState(null);
  const [dashboard, setDashboard] = useState(null);
  const [reports, setReports] = useState({ profitLoss: null, vat: null, balanceSheet: null });
  const [reportsLoading, setReportsLoading] = useState(false);
  const [reportsError, setReportsError] = useState('');
  const reportsRequestId = useRef(0);
  const [loading, setLoading] = useState(true);
  const [openDialog, setOpenDialog] = useState(null);
  const [viewingInvoice, setViewingInvoice] = useState(null);
  const [printDialogOpen, setPrintDialogOpen] = useState(false);
  const [nilveraDispatches, setNilveraDispatches] = useState({});
  const [resendInvoice, setResendInvoice] = useState(null);

  const loadedRef = useRef({ expenses: false, suppliers: false, banks: false, inventory: false });
  const inFlightRef = useRef({});

  // The dispatch result arrives in the background, after the invoice list is cached.
  const loadNilveraDispatches = useCallback(async () => {
    try {
      const r = await axios.get('/accounting/nilvera-dispatches');
      setNilveraDispatches(r.data?.dispatches || {});
    } catch { /* non-fatal: the list still shows the queued state */ }
  }, []);

  const loadInitial = useCallback(async () => {
    try {
      const [invoicesRes, dashRes] = await Promise.all([
        axios.get('/accounting/invoices'),
        axios.get('/accounting/dashboard', { params: { nocache: true } }),
      ]);
      setInvoices(invoicesRes.data || []);
      setDashboard(dashRes.data || null);
      void loadNilveraDispatches();
    } catch (error) {
      console.error('InvoiceModule loadInitial error:', error);
      setFatal(error?.message || 'Failed to load accounting data');
      toast.error(t('common.loadFailed') || 'Veri yüklenemedi');
    } finally {
      setLoading(false);
    }
  }, [t, loadNilveraDispatches]);

  const refreshDashboard = useCallback(async () => {
    try {
      const r = await axios.get('/accounting/dashboard', { params: { nocache: true } });
      setDashboard(r.data || null);
    } catch { /* non-fatal */ }
  }, []);

  const fetchOnce = useCallback(async (key, url, apply) => {
    if (loadedRef.current[key]) return;
    if (inFlightRef.current[key]) return inFlightRef.current[key];
    const p = (async () => {
      try {
        const r = await axios.get(url);
        apply(r);
        loadedRef.current[key] = true;
      } catch {
        toast.error(t('common.loadFailed') || 'Yüklenemedi');
      } finally {
        delete inFlightRef.current[key];
      }
    })();
    inFlightRef.current[key] = p;
    return p;
  }, [t]);

  const refetch = useCallback(async (key, url, apply) => {
    if (inFlightRef.current[key]) return inFlightRef.current[key];
    const p = (async () => {
      try {
        const r = await axios.get(url);
        apply(r);
        loadedRef.current[key] = true;
      } catch {
        toast.error(t('common.loadFailed') || 'Yüklenemedi');
      } finally {
        delete inFlightRef.current[key];
      }
    })();
    inFlightRef.current[key] = p;
    return p;
  }, [t]);

  const loadExpenses = useCallback((force = false) => {
    const apply = (r) => setExpenses(r.data || []);
    return force
      ? refetch('expenses', '/accounting/expenses', apply)
      : fetchOnce('expenses', '/accounting/expenses', apply);
  }, [fetchOnce, refetch]);

  const loadSuppliers = useCallback((force = false) => {
    const apply = (r) => setSuppliers(r.data || []);
    return force
      ? refetch('suppliers', '/accounting/suppliers', apply)
      : fetchOnce('suppliers', '/accounting/suppliers', apply);
  }, [fetchOnce, refetch]);

  const loadBanks = useCallback((force = false) => {
    const apply = (r) => setBankAccounts(r.data || []);
    return force
      ? refetch('banks', '/accounting/bank-accounts', apply)
      : fetchOnce('banks', '/accounting/bank-accounts', apply);
  }, [fetchOnce, refetch]);

  const loadInventory = useCallback((force = false) => {
    const apply = (r) => setInventory(r.data?.items || []);
    return force
      ? refetch('inventory', '/accounting/inventory', apply)
      : fetchOnce('inventory', '/accounting/inventory', apply);
  }, [fetchOnce, refetch]);

  useEffect(() => {
    let mounted = true;
    (async () => {
      await loadInitial();
      if (!mounted) return;
    })();
    return () => { mounted = false; };
  }, [loadInitial]);

  useEffect(() => {
    if (searchParams.get('action') === 'new') setOpenDialog('invoice');
  }, [searchParams]);

  const handleSectionChange = (value) => {
    setActiveSection(value);
    const next = new URLSearchParams(searchParams);
    next.set('tab', value);
    next.delete('action');
    setSearchParams(next, { replace: true });
  };

  const closeInvoiceDialog = async (created = false) => {
    setOpenDialog(null);
    const next = new URLSearchParams(searchParams);
    next.delete('action');
    next.set('tab', 'invoices');
    setSearchParams(next, { replace: true });
    setActiveSection('invoices');
    if (created) await loadInitial();
  };

  const loadCashFlow = useCallback(async () => {
    try {
      const response = await axios.get('/accounting/cash-flow');
      setCashFlow(response.data);
    } catch (error) {
      toast.error(t('common.loadFailed') || 'Yüklenemedi');
    }
  }, [t]);

  const loadReports = useCallback(async () => {
    if (!dashboard?.business_date) return;
    const id = ++reportsRequestId.current;
    setReportsLoading(true);
    setReportsError('');
    setReports({ profitLoss: null, vat: null, balanceSheet: null });
    try {
      // ISO business-day strings avoid local-midnight -> previous UTC day drift.
      const monthEnd = dashboard.business_date.slice(0, 10);
      const monthStart = `${monthEnd.slice(0, 7)}-01`;
      const [plRes, vatRes, bsRes] = await Promise.all([
        axios.get('/accounting/reports/profit-loss', { params: { start_date: monthStart, end_date: monthEnd, nocache: true } }),
        axios.get('/accounting/reports/vat-report', { params: { start_date: monthStart, end_date: monthEnd } }),
        axios.get('/accounting/reports/balance-sheet', { params: { nocache: true } }),
      ]);
      if (id === reportsRequestId.current) setReports({ profitLoss: plRes.data, vat: vatRes.data, balanceSheet: bsRes.data });
    } catch (error) {
      if (id === reportsRequestId.current) setReportsError(error?.response?.data?.detail || error?.message || 'Raporlar yüklenemedi');
    } finally {
      if (id === reportsRequestId.current) setReportsLoading(false);
    }
  }, [dashboard?.business_date]);

  useEffect(() => () => { ++reportsRequestId.current; }, [loadReports]);

  useEffect(() => {
    if (activeSection === 'expenses') { loadExpenses(); loadSuppliers(); }
    if (activeSection === 'suppliers') loadSuppliers();
    if (activeSection === 'banks') loadBanks();
    if (activeSection === 'inventory') loadInventory();
    if (activeSection === 'cashflow') loadCashFlow();
    if (activeSection === 'reports') loadReports();
  }, [activeSection, loadBanks, loadCashFlow, loadExpenses, loadInventory, loadReports, loadSuppliers]);

  const updateInvoiceStatus = async (invoiceId, newStatus) => {
    const previous = invoices;
    setInvoices(prev => prev.map(inv => (inv.id === invoiceId ? { ...inv, status: newStatus } : inv)));
    try {
      await axios.put(`/accounting/invoices/${invoiceId}`, { status: newStatus });
      toast.success(t('messages.success.saved') || 'Kaydedildi');
      try {
        const dashRes = await axios.get('/accounting/dashboard', { params: { nocache: true } });
        setDashboard(dashRes.data || null);
      } catch { /* non-fatal */ }
    } catch (error) {
      setInvoices(previous);
      toast.error(t('messages.error.saveFailed') || 'Güncellenemedi');
    }
  };

  const downloadEfaturaXml = async (invoiceId) => {
    try {
      const response = await axios.get(`/accounting/invoices/${invoiceId}/efatura-xml`, { responseType: 'blob' });
      const disposition = response.headers['content-disposition'] || '';
      const match = /filename="?([^"]+)"?/.exec(disposition);
      const filename = match ? match[1] : `efatura-${invoiceId}.xml`;
      const url = window.URL.createObjectURL(new Blob([response.data], { type: 'application/xml' }));
      const link = document.createElement('a');
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.URL.revokeObjectURL(url);
    } catch (error) {
      toast.error(t('invoice.efatura.downloadFailed') || 'XML indirilemedi');
    }
  };

  const sendViaNilvera = async (invoiceId) => {
    try {
      const response = await axios.post(`/accounting/invoices/${invoiceId}/send-nilvera`);
      setInvoices(prev => prev.map(inv => (inv.id === invoiceId ? { ...inv, efatura_status: 'queued_nilvera', nilvera_document_kind: response.data?.document_kind } : inv)));
      toast.success(response.data?.message || 'Nilvera gönderimi kuyruğa alındı');
    } catch (error) {
      toast.error(error?.response?.data?.detail || 'Nilvera gönderimi başlatılamadı');
    }
  };

  const reportEfaturaExternal = async (invoiceId) => {
    const previous = invoices;
    setInvoices(prev => prev.map(inv => (inv.id === invoiceId ? { ...inv, efatura_status: 'reported_externally' } : inv)));
    try {
      await axios.post(`/accounting/invoices/${invoiceId}/report-efatura-external`);
      toast.success(t('invoice.efatura.reportedSuccess') || 'E-Fatura harici olarak bildirildi');
    } catch (error) {
      setInvoices(previous);
      toast.error(t('invoice.efatura.reportFailed') || 'İşaretlenemedi');
    }
  };

  if (!user || !tenant) {
    return (
      <>
        <div className="p-6 text-sm text-slate-600">{t('common.loading')}</div>
      </>
    );
  }

  const _userRoles = Array.isArray(user?.roles) ? user.roles : [];
  const _isAllowed = ['super_admin', 'admin', 'finance'].includes(user?.role) || _userRoles.includes('super_admin') || _userRoles.includes('admin') || _userRoles.includes('finance');
  if (!_isAllowed) {
    return (
      <>
        <div className="p-6 text-sm text-slate-600">{t('common.noAccess') || 'Bu modüle erişim izniniz yok.'}</div>
      </>
    );
  }

  if (loading) {
    return (
      <>
        <div className="p-6 text-center">{t('common.loading')}</div>
      </>
    );
  }

  if (fatal) {
    return (
      <>
        <div className="p-6 space-y-2">
          <div className="text-sm font-medium text-red-600">{t('common.error') || 'Hata'}</div>
          <pre className="text-xs bg-slate-950/80 text-slate-200 p-3 rounded-md overflow-auto">{String(fatal)}</pre>
        </div>
      </>
    );
  }

  const money = (value, currency) => value == null ? '—' : formatCurrency(
    value,
    currency || dashboard?.currency || tenantCurrency,
    { decimals: 2, compactDecimals: false },
  );
  const moneyTotals = (totals, fallbackValue) => {
    const entries = Object.entries(totals || {}).filter(([, value]) => Number(value) !== 0);
    if (!entries.length) return money(fallbackValue);
    return entries.map(([currency, value]) => money(value, currency)).join(' · ');
  };

  return (
    <>
      <div className="p-6 space-y-6">
        <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-start">
          <div>
            <h1 className="text-2xl font-semibold mb-2" >{t('invoice.title')}</h1>
            <p className="text-gray-600">{t('invoice.subtitle')}</p>
          </div>
          {canAccessPath(user, '/app/general-ledger?tab=integrations') && <Button variant="outline" onClick={() => navigate('/app/general-ledger?tab=integrations')}>
            Muhasebe entegrasyon ayarları
          </Button>}
        </div>

        {dashboard && (
          <p className="text-sm text-gray-500">İş günü: {dashboard.business_date || '—'} · Satış/gider dönemi: {dashboard.period?.start || '—'} – {dashboard.period?.end || '—'}. Belgeler düzenlendikleri takvim gününe göre sayılır. Açık borçlar tüm dönemleri kapsar. Ödenmiş belge toplamı, ödeme tarihine göre nakit tahsilat değildir.</p>
        )}
        {dashboard?.unknown_bank_balance_count > 0 && <p role="alert" className="text-sm text-amber-700">{dashboard.unknown_bank_balance_count} banka hesabının bakiyesi bilinmiyor; banka toplamı yalnızca bilinen bakiyeleri içerir.</p>}
        {dashboard && (
          <div className="grid grid-cols-1 md:grid-cols-3 lg:grid-cols-6 gap-4 [&>div]:min-w-0 [&>div]:break-words [&>div]:tabular-nums">
            <Card>
              <CardHeader className="pb-2"><CardTitle className="text-sm text-gray-600">{t('invoice.kpi.paidDocuments', 'Ödenmiş satış belgeleri')}</CardTitle></CardHeader>
              <CardContent><div className="text-2xl font-bold text-green-600">{moneyTotals(dashboard.collected_income_by_currency, dashboard.collected_income ?? dashboard.monthly_income)}</div></CardContent>
            </Card>
            <Card>
              <CardHeader className="pb-2"><CardTitle className="text-sm text-gray-600">{t('invoice.kpi.accrued')}</CardTitle></CardHeader>
              <CardContent><div className="text-2xl font-bold text-blue-600">{moneyTotals(dashboard.accrued_revenue_by_currency, dashboard.accrued_revenue ?? 0)}</div></CardContent>
            </Card>
            <Card>
              <CardHeader className="pb-2"><CardTitle className="text-sm text-gray-600">{t('invoice.kpi.pendingAmount')}</CardTitle></CardHeader>
              <CardContent><div className="text-2xl font-bold text-yellow-600">{moneyTotals(dashboard.pending_amount_by_currency, dashboard.pending_amount ?? 0)}</div></CardContent>
            </Card>
            <Card>
              <CardHeader className="pb-2"><CardTitle className="text-sm text-gray-600">{t('dashboard.monthlyExpenses')}</CardTitle></CardHeader>
              <CardContent><div className="text-2xl font-bold text-red-600">{moneyTotals(dashboard.monthly_expenses_by_currency, dashboard.monthly_expenses)}</div></CardContent>
            </Card>
            <Card>
              <CardHeader className="pb-2"><CardTitle className="text-sm text-gray-600">{t('dashboard.bankBalance')}</CardTitle></CardHeader>
              <CardContent><div className="text-2xl font-bold">{moneyTotals(dashboard.bank_balance_by_currency, dashboard.total_bank_balance)}</div></CardContent>
            </Card>
            <Card>
              <CardHeader className="pb-2"><CardTitle className="text-sm text-gray-600">{t('dashboard.overdue')}</CardTitle></CardHeader>
              <CardContent>
                <div className="text-2xl font-bold text-red-600">{dashboard.overdue_invoices ?? 0}</div>
                {(Object.values(dashboard.overdue_amount_by_currency || {}).some(value => Number(value) > 0) || (dashboard.overdue_amount ?? 0) > 0) && (
                  <div className="text-xs text-gray-500 mt-1">{moneyTotals(dashboard.overdue_amount_by_currency, dashboard.overdue_amount)}</div>
                )}
              </CardContent>
            </Card>
          </div>
        )}

        <Tabs value={activeSection} onValueChange={handleSectionChange}>
          <TabsList className="flex h-auto w-full flex-wrap justify-start gap-1">
            <TabsTrigger value="invoices" data-testid="tab-invoices"><FileText className="w-4 h-4 mr-2" />{t('invoice.tabs.invoices')}</TabsTrigger>
            <TabsTrigger value="incoming" data-testid="tab-incoming"><Inbox className="w-4 h-4 mr-2" />{t('invoice.tabs.incoming') || 'Gelen e-Faturalar'}</TabsTrigger>
            <TabsTrigger value="expenses" data-testid="tab-expenses"><Receipt className="w-4 h-4 mr-2" />{t('invoice.tabs.expenses')}</TabsTrigger>
            <TabsTrigger value="suppliers" data-testid="tab-suppliers"><Building2 className="w-4 h-4 mr-2" />{t('invoice.tabs.suppliers')}</TabsTrigger>
            <TabsTrigger value="banks" data-testid="tab-banks"><Wallet className="w-4 h-4 mr-2" />{t('invoice.tabs.banks')}</TabsTrigger>
            <TabsTrigger value="inventory" data-testid="tab-inventory"><Package className="w-4 h-4 mr-2" />{t('invoice.tabs.inventory')}</TabsTrigger>
            <TabsTrigger value="reports" data-testid="tab-reports"><BarChart3 className="w-4 h-4 mr-2" />{t('invoice.tabs.reports')}</TabsTrigger>
          </TabsList>

          <TabsContent value="invoices" className="space-y-4">
            <div className="bg-blue-50 border border-blue-200 rounded-lg p-4 flex items-start gap-3">
              <Info className="w-5 h-5 text-blue-600 shrink-0 mt-0.5" />
              <div className="text-sm">
                <div className="font-medium text-blue-900">{t('invoice.info.noEInvoiceTitle')}</div>
                <div className="text-blue-800 mt-1">{t('invoice.info.noEInvoiceBody')}</div>
              </div>
            </div>

            <div className="flex flex-col justify-between gap-3 sm:flex-row sm:items-center">
              <h2 className="text-2xl font-semibold">{t('invoice.headers.invoices', { count: invoices.length })}</h2>
              <Button onClick={() => setOpenDialog('invoice')} data-testid="create-invoice-btn">
                <Plus className="mr-2 h-4 w-4" />Yeni Fatura
              </Button>
            </div>

            <div className="space-y-2">
              {invoices.map((invoice) => (
                <Card key={invoice.id} data-testid={`invoice-card-${invoice.invoice_number}`}>
                  <CardContent className="p-4">
                    <div className="flex flex-wrap justify-between items-start gap-4">
                      <div>
                        <div className="font-bold text-lg">{invoice.invoice_number}</div>
                        <div className="text-sm text-gray-600">
                          {(invoice.customer_name || '').trim()
                            ? invoice.customer_name
                            : <span className="italic text-gray-400">(İsimsiz Müşteri)</span>}
                        </div>
                        {invoice.customer_tax_number && (
                          <div className="text-xs text-gray-500">{t('invoice.labels.taxNo')}: {invoice.customer_tax_number}</div>
                        )}
                        <div className="text-sm text-gray-500 mt-1">
                          {t('invoice.labels.issue')}: {formatHotelEventDay(invoice.issue_date)} | {t('invoice.labels.due')}: {formatHotelEventDay(invoice.due_date)}
                        </div>
                        <div className="text-xs text-gray-400 mt-1">{t('invoice.labels.type')}: {invoiceTypeLabel(t, invoice.invoice_type)}</div>
                        {invoice.efatura_status && (() => {
                          const dispatch = invoice.efatura_status === 'queued_nilvera' ? nilveraDispatches[invoice.id] : null;
                          const kindLabel = (dispatch?.document_kind || invoice.nilvera_document_kind) === 'E_INVOICE' ? 'e-Fatura' : 'e-Arşiv';
                          const dispatchFailed = Boolean(dispatch?.can_resend) || dispatch?.state === 'MANUAL_REVIEW_REQUIRED';
                          const cfg = dispatch ? {
                            cls: dispatchFailed ? 'bg-red-100 text-red-700' : dispatch.state === 'ACCEPTED' ? 'bg-green-100 text-green-700' : 'bg-indigo-100 text-indigo-700',
                            label: `${kindLabel}: ${dispatch.message}`,
                          } : {
                            pending: { cls: 'bg-yellow-100 text-yellow-700', label: t('invoice.efatura.pending') || 'E-Fatura: Kuyrukta' },
                            xml_ready: { cls: 'bg-blue-100 text-blue-700', label: t('invoice.efatura.xmlReady') || 'E-Fatura: XML Hazır' },
                            reported_externally: { cls: 'bg-green-100 text-green-700', label: t('invoice.efatura.reportedExternally') || 'E-Fatura: Harici Bildirildi' },
                            queued_nilvera: { cls: 'bg-indigo-100 text-indigo-700', label: `${kindLabel}: Nilvera kuyruğunda` },
                            error: { cls: 'bg-red-100 text-red-700', label: t('invoice.efatura.error') || 'E-Fatura: Hata' },
                          }[invoice.efatura_status] || { cls: 'bg-gray-100 text-gray-600', label: `E-Fatura: ${invoice.efatura_status}` };
                          return (
                            <div className="mt-2">
                              <span className={`inline-block px-2 py-1 rounded text-xs font-medium ${cfg.cls}`}>{cfg.label}</span>
                              {invoice.efatura_status === 'error' && invoice.efatura_last_error && (
                                <div className="text-xs text-red-600 mt-1 break-all">{invoice.efatura_last_error}</div>
                              )}
                              {dispatchFailed && dispatch.error && (
                                <div className="text-xs text-red-600 mt-1 break-words">{dispatch.error}</div>
                              )}
                              {dispatch?.can_resend && (
                                <div className="mt-2">
                                  <Button size="sm" variant="secondary" onClick={() => setResendInvoice(invoice)} data-testid={`efatura-resend-${invoice.id}`}>
                                    Düzelt ve yeniden gönder
                                  </Button>
                                </div>
                              )}
                              {invoice.efatura_status === 'xml_ready' && (
                                <div className="mt-2 flex flex-wrap gap-2">
                                  <Button size="sm" variant="outline" onClick={() => downloadEfaturaXml(invoice.id)} data-testid={`efatura-download-${invoice.id}`}>
                                    {t('invoice.efatura.downloadXml') || 'UBL XML İndir'}
                                  </Button>
                                  <Button size="sm" onClick={() => reportEfaturaExternal(invoice.id)} data-testid={`efatura-report-${invoice.id}`}>
                                    {t('invoice.efatura.reportExternal') || 'Harici Bildirildi İşaretle'}
                                  </Button>
                                </div>
                              )}
                              {['pending', 'xml_ready', 'error'].includes(invoice.efatura_status) && invoice.invoice_type === 'sales' && (
                                <div className="mt-2">
                                  <Button size="sm" variant="secondary" onClick={() => sendViaNilvera(invoice.id)} data-testid={`efatura-nilvera-${invoice.id}`}>
                                    Nilvera ile gönder (e-Fatura / e-Arşiv)
                                  </Button>
                                </div>
                              )}
                              {invoice.efatura_status === 'reported_externally' && (
                                <div className="mt-2">
                                  <Button size="sm" variant="outline" onClick={() => downloadEfaturaXml(invoice.id)} data-testid={`efatura-download-${invoice.id}`}>
                                    {t('invoice.efatura.downloadXml') || 'UBL XML İndir'}
                                  </Button>
                                </div>
                              )}
                            </div>
                          );
                        })()}
                      </div>
                      <div className="text-right">
                        <div className="text-2xl font-bold text-blue-600">{money(invoice.total, invoice.currency)}</div>
                        <div className="text-xs text-gray-500">{t('invoice.labels.vat')}: {money(invoice.total_vat, invoice.currency)}</div>
                        <div className="mt-2">
                          <Select value={invoice.status} onValueChange={(v) => updateInvoiceStatus(invoice.id, v)}>
                            <SelectTrigger className="w-32 h-8"><SelectValue /></SelectTrigger>
                            <SelectContent>
                              <SelectItem value="pending">{t('invoice.pending')}</SelectItem>
                              <SelectItem value="paid">{t('invoice.paid')}</SelectItem>
                              <SelectItem value="partial">{t('invoice.partial')}</SelectItem>
                              <SelectItem value="overdue">{t('invoice.overdue')}</SelectItem>
                            </SelectContent>
                          </Select>
                        </div>
                      </div>
                    </div>
                  </CardContent>
                </Card>
              ))}
            </div>
          </TabsContent>

          <TabsContent value="incoming" className="space-y-4">
            <IncomingInvoicesTab />
          </TabsContent>

          <TabsContent value="expenses" className="space-y-4">
            <div className="flex justify-between items-center">
              <h2 className="text-2xl font-semibold">{t('invoice.headers.expenses', { count: expenses.length })}</h2>
              <Button onClick={() => setOpenDialog('expense')} data-testid="create-expense-btn">
                <Plus className="w-4 h-4 mr-2" />{t('invoice.actions.addExpense')}
              </Button>
            </div>
            <div className="space-y-4">
              {expenses.map((expense) => (
                <Card key={expense.id}>
                  <CardContent className="pt-6">
                    <div className="flex justify-between items-start">
                      <div>
                        <div className="font-bold">{expense.expense_number}</div>
                        <div className="text-sm text-gray-600">{expenseCategoryLabel(t, expense.category)} - {expense.description}</div>
                        <div className="text-sm text-gray-500">{t('invoice.labels.date')}: {formatHotelEventDay(expense.date)}</div>
                        {expense.payment_method && <div className="text-xs text-gray-400 mt-1">{t('invoice.labels.payment')}: {paymentMethodLabel(t, expense.payment_method)}</div>}
                      </div>
                      <div className="text-right">
                        <div className="text-xl font-bold text-red-600">{money(expense.total_amount, expense.currency)}</div>
                        <div className="text-xs text-gray-500">{t('invoice.labels.vat')}: {money(expense.vat_amount, expense.currency)}</div>
                        <span className={`mt-2 inline-block px-2 py-1 rounded text-xs ${expense.payment_status === 'paid' ? 'bg-green-100 text-green-700' : 'bg-yellow-100 text-yellow-700'}`}>
                          {expense.payment_status === 'paid' ? t('invoice.paid') : t('invoice.pending')}
                        </span>
                      </div>
                    </div>
                  </CardContent>
                </Card>
              ))}
            </div>
          </TabsContent>

          <TabsContent value="suppliers" className="space-y-4">
            <div className="flex justify-between items-center">
              <h2 className="text-2xl font-semibold">{t('invoice.headers.suppliers', { count: suppliers.length })}</h2>
              <Button onClick={() => setOpenDialog('supplier')}><Plus className="w-4 h-4 mr-2" />{t('invoice.actions.addSupplier')}</Button>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
              {suppliers.map((supplier) => (
                <Card key={supplier.id}>
                  <CardHeader><CardTitle className="text-lg">{supplier.name}</CardTitle></CardHeader>
                  <CardContent className="space-y-2 text-sm">
                    {supplier.tax_number && <div className="flex justify-between"><span className="text-gray-600">{t('invoice.labels.taxNo')}:</span><span className="font-medium">{supplier.tax_number}</span></div>}
                    {supplier.email && <div className="flex justify-between"><span className="text-gray-600">{t('invoice.labels.email')}:</span><span className="font-medium">{supplier.email}</span></div>}
                    {supplier.phone && <div className="flex justify-between"><span className="text-gray-600">{t('invoice.labels.phone')}:</span><span className="font-medium">{supplier.phone}</span></div>}
                    <div className="flex justify-between gap-3 pt-2 border-t"><span className="text-gray-600">{t('invoice.labels.balance')}:</span><span className="text-right font-bold text-red-600">{moneyTotals(supplier.account_balance_by_currency, supplier.account_balance)}</span></div>
                  </CardContent>
                </Card>
              ))}
            </div>
          </TabsContent>

          <TabsContent value="banks" className="space-y-4">
            <div className="flex justify-between items-center">
              <h2 className="text-2xl font-semibold">{t('invoice.headers.banks', { count: bankAccounts.length })}</h2>
              <Button onClick={() => setOpenDialog('bank')}><Plus className="w-4 h-4 mr-2" />{t('invoice.actions.addAccount')}</Button>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
              {bankAccounts.map((account) => {
                const code = (account.currency || 'TRY').toUpperCase();
                return (
                  <Card key={account.id}>
                    <CardHeader>
                      <CardTitle className="text-lg">{account.name}</CardTitle>
                      <div className="text-sm text-gray-600">{account.bank_name}</div>
                    </CardHeader>
                    <CardContent className="space-y-2 text-sm">
                      <div className="flex justify-between"><span className="text-gray-600">{t('invoice.labels.accountNo')}:</span><span className="font-medium">{account.account_number}</span></div>
                      {account.iban && <div className="flex justify-between"><span className="text-gray-600">{t('invoice.labels.iban')}:</span><span className="font-medium text-xs">{account.iban}</span></div>}
                      <div className="flex justify-between pt-2 border-t">
                        <span className="text-gray-600">{t('invoice.labels.balance')}:</span>
                        <span className="text-xl font-bold text-green-600">{money(account.balance, code)}</span>
                      </div>
                      <div className="text-xs text-gray-500">{code}</div>
                    </CardContent>
                  </Card>
                );
              })}
            </div>
          </TabsContent>

          <TabsContent value="inventory" className="space-y-4">
            <div className="flex justify-between items-center">
              <h2 className="text-2xl font-semibold">{t('invoice.headers.inventory', { count: inventory.length })}</h2>
              <Button onClick={() => setOpenDialog('inventory')}><Plus className="w-4 h-4 mr-2" />{t('invoice.actions.addItem')}</Button>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
              {inventory.map((item) => (
                <Card key={item.id}>
                  <CardHeader>
                    <div className="flex justify-between items-start">
                      <div>
                        <CardTitle className="text-lg">{item.name}</CardTitle>
                        <div className="text-sm text-gray-600">{inventoryCategoryLabel(t, item.category)}</div>
                      </div>
                      {item.quantity <= item.reorder_level && <AlertCircle className="w-5 h-5 text-amber-500" />}
                    </div>
                  </CardHeader>
                  <CardContent className="space-y-2 text-sm">
                    {item.sku && <div className="flex justify-between"><span className="text-gray-600">{t('invoice.labels.sku')}:</span><span className="font-medium">{item.sku}</span></div>}
                    <div className="flex justify-between"><span className="text-gray-600">{t('invoice.labels.qty')}:</span><span className="font-bold">{item.quantity} {inventoryUnitLabel(t, item.unit)}</span></div>
                    <div className="flex justify-between"><span className="text-gray-600">{t('invoice.labels.unitPrice')}:</span><span className="font-medium">{money(item.unit_cost, item.currency)}</span></div>
                    <div className="flex justify-between pt-2 border-t"><span className="text-gray-600">{t('invoice.labels.totalValue')}:</span><span className="font-bold text-blue-600">{money((item.quantity || 0) * (item.unit_cost || 0), item.currency)}</span></div>
                    {item.quantity <= item.reorder_level && <div className="text-xs text-amber-600 font-medium">{t('invoice.labels.lowStock')}</div>}
                  </CardContent>
                </Card>
              ))}
            </div>
          </TabsContent>

          <TabsContent value="reports" className="space-y-6">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h2 className="text-2xl font-bold">{t('invoice.reports.title')}</h2>
              <Button variant="outline" onClick={loadReports} disabled={reportsLoading || !dashboard?.business_date}>Raporları yenile</Button>
            </div>
            <p className="text-sm text-gray-500">Belge dönemi: {dashboard?.business_date?.slice(0, 7)}-01 – {dashboard?.business_date}. Para birimleri birbirine eklenmez.</p>
            {reportsLoading && <p role="status">Raporlar hesaplanıyor…</p>}
            {reportsError && <p role="alert" className="text-sm text-red-600">Raporlar yüklenemedi: {String(reportsError)}</p>}

            {reports.profitLoss && (
              <Card>
                <CardHeader>
                  <CardTitle>{t('invoice.reports.profitLoss')}</CardTitle>
                  <div className="text-sm text-gray-500">Fatura tarihine göre ödenmiş satış belgeleri eksi gider tahakkukları. Nakit akışı veya genel muhasebe gelir tablosu değildir.</div>
                </CardHeader>
                <CardContent>
                  <div className="space-y-4">
                    <div className="grid grid-cols-1 gap-4 lg:grid-cols-3 [&>div]:min-w-0 [&>div]:break-words">
                      <div><div className="text-sm text-gray-600">{t('invoice.reports.totalRevenue')}</div><div className="text-3xl font-bold text-green-600">{moneyTotals(reports.profitLoss.total_revenue_by_currency, reports.profitLoss.total_revenue)}</div></div>
                      <div><div className="text-sm text-gray-600">{t('invoice.reports.totalExpenses')}</div><div className="text-3xl font-bold text-red-600">{moneyTotals(reports.profitLoss.total_expenses_by_currency, reports.profitLoss.total_expenses)}</div></div>
                      <div><div className="text-sm text-gray-600">{t('invoice.reports.grossProfit')}</div><div className="text-3xl font-bold text-blue-600">{moneyTotals(reports.profitLoss.gross_profit_by_currency, reports.profitLoss.gross_profit)}</div></div>
                    </div>
                    <div className="pt-4 border-t">
                      <div className="text-sm font-medium mb-2">{t('invoice.reports.profitMargin')}</div>
                      <div className="text-2xl font-bold">{reports.profitLoss.profit_margin_by_currency ? Object.entries(reports.profitLoss.profit_margin_by_currency).map(([code, value]) => `${code} %${value}`).join(' · ') : `${reports.profitLoss.profit_margin}%`}</div>
                    </div>
                    {reports.profitLoss.expense_breakdown && Object.keys(reports.profitLoss.expense_breakdown).length > 0 && (
                      <div className="pt-4 border-t">
                        <div className="text-sm font-medium mb-3">{t('invoice.reports.expenseBreakdown')}</div>
                        <div className="space-y-2">
                          {Object.entries(reports.profitLoss.expense_breakdown).map(([cat, amt]) => (
                            <div key={cat} className="flex justify-between text-sm">
                              <span className="text-gray-600">{expenseCategoryLabel(t, cat)}:</span>
                              <span className="font-medium">{moneyTotals(reports.profitLoss.expense_breakdown_by_currency?.[cat], amt)}</span>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>
                </CardContent>
              </Card>
            )}

            {reports.vat && (
              <Card>
                <CardHeader>
                  <CardTitle>{t('invoice.reports.vat')}</CardTitle>
                  <div className="text-sm text-gray-500">Geçerli satış/gider belgelerinin KDV tutarları; nakit tahsilatı göstermez.</div>
                </CardHeader>
                <CardContent>
                  <div className="grid grid-cols-1 gap-4 lg:grid-cols-3 [&>div]:min-w-0 [&>div]:break-words">
                    <div><div className="text-sm text-gray-600">{t('invoice.reports.vatCollected')}</div><div className="text-2xl font-bold text-green-600">{moneyTotals(reports.vat.sales_vat_by_currency, reports.vat.sales_vat)}</div></div>
                    <div><div className="text-sm text-gray-600">{t('invoice.reports.vatPaid')}</div><div className="text-2xl font-bold text-blue-600">{moneyTotals(reports.vat.purchase_vat_by_currency, reports.vat.purchase_vat)}</div></div>
                    <div><div className="text-sm text-gray-600">{t('invoice.reports.vatPayable')}</div><div className="text-2xl font-bold text-red-600">{moneyTotals(reports.vat.vat_payable_by_currency, reports.vat.vat_payable)}</div></div>
                  </div>
                </CardContent>
              </Card>
            )}

            {reports.balanceSheet && (
              <Card>
                <CardHeader><CardTitle>Operasyonel varlık ve borç özeti</CardTitle>
                  <p className="text-sm text-gray-500">Anlık banka, stok ve belge bakiyeleri. Resmî bilanço için genel muhasebe raporunu kullanın.</p>
                  {reports.balanceSheet.complete === false && <p role="alert" className="text-sm text-amber-700">Banka bakiyesi eksik; varlık ve net pozisyon toplamları kısmi sonuçtur.</p>}
                </CardHeader>
                <CardContent>
                  <div className="grid grid-cols-1 md:grid-cols-3 gap-6">
                    <div>
                      <div className="font-semibold mb-3">{t('invoice.reports.assets')}</div>
                      <div className="space-y-2 text-sm">
                        <div className="flex justify-between"><span className="text-gray-600">{t('invoice.reports.cash')}:</span><span className="font-medium text-right">{moneyTotals(reports.balanceSheet.assets.cash_by_currency, reports.balanceSheet.assets.cash)}</span></div>
                        <div className="flex justify-between"><span className="text-gray-600">{t('invoice.reports.inventory')}:</span><span className="font-medium text-right">{moneyTotals(reports.balanceSheet.assets.inventory_by_currency, reports.balanceSheet.assets.inventory)}</span></div>
                        <div className="flex justify-between"><span className="text-gray-600">{t('invoice.reports.receivables')}:</span><span className="font-medium text-right">{moneyTotals(reports.balanceSheet.assets.receivables_by_currency, reports.balanceSheet.assets.receivables)}</span></div>
                        <div className="flex justify-between pt-2 border-t font-bold"><span>{t('invoice.reports.totalAssets')}:</span><span className="text-blue-600 text-right">{moneyTotals(reports.balanceSheet.assets.total_by_currency, reports.balanceSheet.assets.total)}</span></div>
                      </div>
                    </div>
                    <div>
                      <div className="font-semibold mb-3">{t('invoice.reports.liabilities')}</div>
                      <div className="space-y-2 text-sm">
                        <div className="flex justify-between"><span className="text-gray-600">{t('invoice.reports.payables')}:</span><span className="font-medium text-right">{moneyTotals(reports.balanceSheet.liabilities.payables_by_currency, reports.balanceSheet.liabilities.payables)}</span></div>
                        <div className="flex justify-between pt-2 border-t font-bold"><span>{t('invoice.reports.totalLiabilities')}:</span><span className="text-red-600 text-right">{moneyTotals(reports.balanceSheet.liabilities.total_by_currency, reports.balanceSheet.liabilities.total)}</span></div>
                      </div>
                    </div>
                    <div>
                      <div className="font-semibold mb-3">Operasyonel net pozisyon</div>
                      <div className="space-y-2 text-sm">
                        <div className="flex justify-between pt-2 border-t font-bold"><span>Net operasyonel pozisyon:</span><span className="text-green-600 text-right">{moneyTotals(reports.balanceSheet.equity.total_by_currency, reports.balanceSheet.equity.total)}</span></div>
                      </div>
                    </div>
                  </div>
                </CardContent>
              </Card>
            )}
          </TabsContent>
        </Tabs>

        {resendInvoice && (
          <NilveraResendDialog
            invoice={resendInvoice}
            onClose={() => setResendInvoice(null)}
            onSent={() => { setResendInvoice(null); void loadNilveraDispatches(); }}
          />
        )}
        <ExpenseDialog open={openDialog === 'expense'} onClose={() => { setOpenDialog(null); loadExpenses(true); loadSuppliers(true); refreshDashboard(); }} suppliers={suppliers} />
        <SupplierDialog
          open={openDialog === 'supplier'}
          onClose={() => setOpenDialog(null)}
          onCreated={async (supplier) => {
            setSuppliers((current) => current.some((item) => item.id === supplier.id) ? current : [supplier, ...current]);
            setOpenDialog(null);
            await loadSuppliers(true);
          }}
        />
        <BankAccountDialog open={openDialog === 'bank'} onClose={() => { setOpenDialog(null); loadBanks(true); refreshDashboard(); }} />
        <InventoryDialog open={openDialog === 'inventory'} onClose={() => { setOpenDialog(null); loadInventory(true); }} />
        <InvoiceFormDialog
          open={openDialog === 'invoice'}
          onClose={() => closeInvoiceDialog(false)}
          onCreated={() => closeInvoiceDialog(true)}
        />
      </div>
    </>
  );
};

export default InvoiceModule;
