import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import React, { useState, useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { PageHeader } from '@/components/ui/page-header';
import { toast } from 'sonner';
import { confirmDialog } from '@/lib/dialogs';
import { fetchJsonWithRetry, fetchWithRetry } from '@/lib/fetchRetry';
import { formatCurrency as formatCurrencyValue } from '@/lib/currency';
import { Database, Columns, Filter, Play, FileSpreadsheet, FileText, Plus, X, Trash2, Save, FolderOpen, Loader2, ChevronDown, ChevronUp, BarChart3, Table2, ArrowUpDown, Settings2, BookmarkPlus, RefreshCw } from 'lucide-react';

// Yerel tarih (UTC değil) — Türkiye saat dilimine göre "Bugün" doğru gelir.
const localISO = (d = new Date()) => {
  const tz = d.getTimezoneOffset() * 60000;
  return new Date(d.getTime() - tz).toISOString().split('T')[0];
};
const startOfWeekMonday = (d = new Date()) => {
  const day = d.getDay(); // 0 = Sunday
  const diff = day === 0 ? -6 : 1 - day; // Pazar ise geriye 6 gün
  const s = new Date(d);
  s.setDate(d.getDate() + diff);
  return s;
};
const DATE_PRESETS = [{
  id: 'today',
  label: 'Bugün',
  calc: () => {
    const s = localISO();
    return {
      from: s,
      to: s
    };
  }
}, {
  id: 'week',
  label: 'Bu Hafta',
  calc: () => {
    const d = new Date();
    return {
      from: localISO(startOfWeekMonday(d)),
      to: localISO(d)
    };
  }
}, {
  id: 'month',
  label: 'Bu Ay',
  calc: () => {
    const d = new Date();
    return {
      from: localISO(new Date(d.getFullYear(), d.getMonth(), 1)),
      to: localISO(d)
    };
  }
}, {
  id: 'last30',
  label: 'Son 30 Gün',
  calc: () => {
    const d = new Date();
    const s = new Date(d);
    s.setDate(d.getDate() - 29);
    return {
      from: localISO(s),
      to: localISO(d)
    };
  }
}, {
  id: 'last90',
  label: 'Son 90 Gün',
  calc: () => {
    const d = new Date();
    const s = new Date(d);
    s.setDate(d.getDate() - 89);
    return {
      from: localISO(s),
      to: localISO(d)
    };
  }
}, {
  id: 'quarter',
  label: 'Bu Çeyrek',
  calc: () => {
    const d = new Date();
    const q = Math.floor(d.getMonth() / 3);
    return {
      from: localISO(new Date(d.getFullYear(), q * 3, 1)),
      to: localISO(d)
    };
  }
}, {
  id: 'ytd',
  label: 'Yıl Başından',
  calc: () => {
    const d = new Date();
    return {
      from: localISO(new Date(d.getFullYear(), 0, 1)),
      to: localISO(d)
    };
  }
}];
const OPERATORS = [{
  value: 'eq',
  label: 'Eşit'
}, {
  value: 'ne',
  label: 'Eşit Değil'
}, {
  value: 'gt',
  label: 'Büyük'
}, {
  value: 'gte',
  label: 'Büyük veya Eşit'
}, {
  value: 'lt',
  label: 'Küçük'
}, {
  value: 'lte',
  label: 'Küçük veya Eşit'
}, {
  value: 'contains',
  label: 'İçerir'
}, {
  value: 'in',
  label: 'Listede'
}];
const ReportBuilder = () => {
  const { t, i18n } = useTranslation();
  // Config state
  const [dataSources, setDataSources] = useState({});
  const [maxLimit, setMaxLimit] = useState(5000);
  const [currencyCode, setCurrencyCode] = useState('TRY');
  const [selectedSource, setSelectedSource] = useState('');
  const [selectedColumns, setSelectedColumns] = useState([]);
  const [filters, setFilters] = useState([]);
  const [dateFrom, setDateFrom] = useState('');
  const [dateTo, setDateTo] = useState('');
  const dateFromInput = useRef(null);
  const dateToInput = useRef(null);
  const [datePreset, setDatePreset] = useState('');
  const [sortBy, setSortBy] = useState('');
  const [sortOrder, setSortOrder] = useState('desc');
  const [limit, setLimit] = useState(500);

  // Results state
  const [reportData, setReportData] = useState(null);
  const [resultColumns, setResultColumns] = useState([]);
  const [resultScope, setResultScope] = useState(null);
  const [columnLabels, setColumnLabels] = useState({});
  const [summary, setSummary] = useState({});
  const [piiMasked, setPiiMasked] = useState(false);
  const [loading, setLoading] = useState(false);
  const [exporting, setExporting] = useState(false);

  // Templates state
  const [templates, setTemplates] = useState([]);
  const [templatesError, setTemplatesError] = useState(false);
  const [showTemplates, setShowTemplates] = useState(false);
  const [templateName, setTemplateName] = useState('');
  const [showSaveDialog, setShowSaveDialog] = useState(false);

  // UI state
  const [showFilters, setShowFilters] = useState(false);
  const [configLoading, setConfigLoading] = useState(true);
  useEffect(() => {
    const fetchConfig = async () => {
      try {
        const data = await fetchJsonWithRetry(`/api/reports/builder/config`, {
          headers: {}
        });
        setDataSources(data.data_sources || {});
        if (data.max_limit) setMaxLimit(data.max_limit);
        if (data.currency_code) setCurrencyCode(data.currency_code);
      } catch {
        toast.error(t('reportBuilder.configError'));
      } finally {
        setConfigLoading(false);
      }
    };
    fetchConfig();
    fetchTemplates();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const fetchTemplates = async () => {
    try {
      const data = await fetchJsonWithRetry(`/api/reports/builder/templates`, {
        headers: {}
      });
      setTemplates(data.templates || []);
      setTemplatesError(false);
    } catch {
      setTemplatesError(true);
    }
  };
  const handleSourceChange = source => {
    setSelectedSource(source);
    setSelectedColumns([]);
    setFilters([]);
    setSortBy('');
    setReportData(null);
    setColumnLabels({});
    setSummary({});
    setPiiMasked(false);
  };
  const toggleColumn = col => {
    setSelectedColumns(prev => prev.includes(col) ? prev.filter(c => c !== col) : [...prev, col]);
  };
  const selectAllColumns = () => {
    const src = dataSources[selectedSource];
    if (src) setSelectedColumns(Object.keys(src.columns));
  };
  const clearAllColumns = () => setSelectedColumns([]);
  const addFilter = () => setFilters([...filters, {
    field: '',
    operator: 'eq',
    value: ''
  }]);
  const updateFilter = (idx, key, val) => setFilters(prev => prev.map((f, i) => i === idx ? {
    ...f,
    [key]: val
  } : f));
  const removeFilter = idx => setFilters(prev => prev.filter((_, i) => i !== idx));
  const applyDatePreset = presetId => {
    setDatePreset(presetId);
    const preset = DATE_PRESETS.find(p => p.id === presetId);
    if (preset) {
      const {
        from,
        to
      } = preset.calc();
      setDateFrom(from);
      setDateTo(to);
    }
  };
  const buildConfig = () => ({
    data_source: selectedSource,
    columns: selectedColumns,
    filters: filters.filter(f => f.field && f.value !== '' && selectedColumns.includes(f.field)),
    date_from: dateFrom || null,
    date_to: dateTo || null,
    sort_by: sortBy && dataSources[selectedSource]?.columns?.[sortBy] ? sortBy : null,
    sort_order: sortOrder,
    limit: Math.max(1, Math.min(parseInt(limit, 10) || 500, maxLimit))
  });
  const configKey = JSON.stringify(buildConfig());
  const currentConfigKey = useRef(configKey);
  const activeRequest = useRef({ id: 0, key: null });
  currentConfigKey.current = configKey;
  useEffect(() => {
    setReportData(null);
    setSummary({});
    setResultScope(null);
    if (activeRequest.current.key !== configKey) setLoading(false);
  }, [configKey]);
  useEffect(() => () => { activeRequest.current.id += 1; }, []);
  const formatCurrency = (value, code = currencyCode) => formatCurrencyValue(value, code, {
    decimals: 2,
    compactDecimals: false
  });
  const validateDateRange = () => {
    // Safari exposes a partially typed date as an empty value with badInput.
    // Treating it as an omitted boundary would export a different period.
    if ([dateFromInput, dateToInput].some(input => input.current && !input.current.validity.valid)) {
      toast.error('Başlangıç ve bitiş tarihlerini gün, ay ve yıl olarak tamamlayın.');
      return false;
    }
    if (dateFrom && dateTo && dateFrom > dateTo) {
      toast.error('Başlangıç tarihi bitiş tarihinden sonra olamaz');
      return false;
    }
    return true;
  };
  const generateReport = async (override = {}) => {
    if (!selectedSource) return toast.error(t('reportBuilder.selectSource'));
    if (selectedColumns.length === 0) return toast.error(t('reportBuilder.selectColumns'));
    if (!validateDateRange()) return;
    setLoading(true);
    setReportData(null);
    setColumnLabels({});
    setSummary({});
    setPiiMasked(false);
    const config = { ...buildConfig(), ...('sort_by' in override ? override : {}) };
    const requestKey = JSON.stringify(config);
    const requestId = activeRequest.current.id + 1;
    activeRequest.current = { id: requestId, key: requestKey };
    const isCurrentRequest = () => currentConfigKey.current === requestKey && activeRequest.current.id === requestId;
    try {
      const res = await fetchWithRetry(`/api/reports/builder/generate`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json'
        },
        body: JSON.stringify(config)
      });
      if (!res.ok) {
        let detail = '';
        try {
          const j = await res.json();
          detail = j.detail || '';
        } catch {/* ignore */}
        throw new Error(detail || t('reportBuilder.generateError'));
      }
      const result = await res.json();
      if (!isCurrentRequest()) return;
      setReportData(result.data || []);
      setResultColumns(result.columns || config.columns);
      setResultScope({ truncated: result.truncated, matchedCount: result.matched_count, grain: result.row_grain });
      setColumnLabels(result.column_labels || {});
      setSummary(result.summary || {});
      setPiiMasked(!!result.pii_masked);
      toast.success(`${result.total_count} ${t('reportBuilder.recordsFound')}`);
    } catch (err) {
      if (!isCurrentRequest()) return;
      toast.error(displayErrorMessage(err.message || 'Rapor oluşturulurken hata oluştu'));
    } finally {
      if (isCurrentRequest()) setLoading(false);
    }
  };
  const exportFile = async format => {
    if (!selectedSource || selectedColumns.length === 0) return;
    if (!validateDateRange()) return;
    setExporting(true);
    try {
      const res = await fetchWithRetry(`/api/reports/builder/export/${format}`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json'
        },
        body: JSON.stringify(buildConfig())
      });
      if (!res.ok) {
        let detail = '';
        try {
          const payload = await res.json();
          detail = payload.detail || '';
        } catch {/* response is not JSON */}
        throw new Error(detail || t('reportBuilder.exportFailed'));
      }
      const blob = await res.blob();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      const ext = format === 'excel' ? 'xlsx' : 'pdf';
      a.download = `rapor_${selectedSource}_${localISO()}.${ext}`;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      window.URL.revokeObjectURL(url);
      toast.success(t(format === 'excel' ? 'reportBuilder.excelDownloaded' : 'reportBuilder.pdfDownloaded'));
    } catch (err) {
      toast.error(displayErrorMessage(err.message || 'Dışa aktarma hatası'));
    } finally {
      setExporting(false);
    }
  };
  const saveTemplate = async () => {
    if (!templateName.trim()) return toast.error(t('reportBuilder.enterTemplateName'));
    if (!selectedSource || selectedColumns.length === 0) return toast.error(t('reportBuilder.selectColumns'));
    try {
      // Not idempotent — backend insert_one her seferinde yeni UUID üretir.
      // Transient clone retry duplicate template oluşturabilir; plain fetch.
      const res = await fetch(`/api/reports/builder/templates`, {
        credentials: "include",
        method: 'POST',
        headers: {
          'Content-Type': 'application/json'
        },
        body: JSON.stringify({
          name: templateName,
          config: buildConfig()
        })
      });
      if (!res.ok) throw new Error('Şablon kaydedilemedi');
      toast.success(t('reportBuilder.templateSaved'));
      setShowSaveDialog(false);
      setTemplateName('');
      fetchTemplates();
    } catch (err) {
      toast.error(displayErrorMessage(err.message));
    }
  };
  const loadTemplate = tpl => {
    const c = tpl.config;
    const source = dataSources[c.data_source];
    if (!source) {
      toast.error('Bu şablonun veri kaynağı artık kullanılamıyor');
      return;
    }
    const validColumns = (c.columns || []).filter(col => source.columns[col]);
    if (validColumns.length === 0) {
      toast.error('Bu şablonda kullanılabilir sütun kalmamış');
      return;
    }
    setSelectedSource(c.data_source);
    setSelectedColumns(validColumns);
    setFilters((c.filters || []).filter(f => validColumns.includes(f.field)));
    setDateFrom(c.date_from || '');
    setDateTo(c.date_to || '');
    setSortBy(validColumns.includes(c.sort_by) ? c.sort_by : '');
    setSortOrder(c.sort_order || 'desc');
    setLimit(c.limit || 500);
    setShowTemplates(false);
    setReportData(null);
    setColumnLabels({});
    setSummary({});
    setPiiMasked(false);
    toast.success(`"${tpl.name}" ${t('reportBuilder.templateLoaded')}`);
  };
  const deleteTemplate = async (id, name) => {
    const ok = await confirmDialog({
      title: 'Şablonu Sil',
      message: `"${name}" şablonu kalıcı olarak silinsin mi?`,
      confirmText: 'Sil',
      cancelText: 'Vazgeç',
      variant: 'danger'
    });
    if (!ok) return;
    try {
      // Not idempotent — ilk DELETE başarılıysa retry 404 ile false-failure
      // toast üretir; plain fetch.
      const res = await fetch(`/api/reports/builder/templates/${id}`, {
        credentials: "include",
        method: 'DELETE',
        headers: {}
      });
      if (!res.ok) {
        let detail = '';
        try {
          const j = await res.json();
          detail = j.detail || '';
        } catch {/* ignore */}
        throw new Error(detail || 'Silinemedi');
      }
      fetchTemplates();
      toast.success(t('reportBuilder.templateDeleted'));
    } catch (err) {
      toast.error(displayErrorMessage(err.message || t('messages.error.deleteFailed')));
    }
  };
  const sourceColumns = dataSources[selectedSource]?.columns || {};
  const piiColumnSet = new Set(dataSources[selectedSource]?.pii_columns || []);

  // Filtre değer input'u: tipe göre
  const renderFilterValueInput = (f, i) => {
    const colDef = sourceColumns[f.field];
    if (!colDef) {
      return <Input value={f.value} onChange={e => updateFilter(i, 'value', e.target.value)} placeholder="Önce alan seçin..." className="h-8 text-xs flex-1" disabled />;
    }
    if (colDef.options) {
      return <Select value={f.value} onValueChange={v => updateFilter(i, 'value', v)}>
          <SelectTrigger className="h-8 text-xs flex-1"><SelectValue placeholder="Değer..." /></SelectTrigger>
          <SelectContent>{colDef.options.map(opt => <SelectItem key={opt} value={opt}>{opt}</SelectItem>)}</SelectContent>
        </Select>;
    }
    if (colDef.type === 'boolean') {
      return <Select value={String(f.value)} onValueChange={v => updateFilter(i, 'value', v)}>
          <SelectTrigger className="h-8 text-xs flex-1"><SelectValue placeholder="Değer..." /></SelectTrigger>
          <SelectContent>
            <SelectItem value="true">Evet</SelectItem>
            <SelectItem value="false">Hayır</SelectItem>
          </SelectContent>
        </Select>;
    }
    if (colDef.type === 'number' || colDef.type === 'currency') {
      return <Input type="number" value={f.value} onChange={e => updateFilter(i, 'value', e.target.value)} placeholder="Sayısal değer..." className="h-8 text-xs flex-1" />;
    }
    if (colDef.type === 'date') {
      return <Input type="date" value={f.value} onChange={e => updateFilter(i, 'value', e.target.value)} className="h-8 text-xs flex-1" />;
    }
    return <Input value={f.value} onChange={e => updateFilter(i, 'value', e.target.value)} placeholder="Değer..." className="h-8 text-xs flex-1" />;
  };
  if (configLoading) {
    return <div className="flex items-center justify-center min-h-[60vh]">
        <Loader2 className="w-8 h-8 animate-spin text-sky-600" />
      </div>;
  }
  return <div className="p-4 md:p-6 max-w-7xl mx-auto space-y-6" data-testid="report-builder-page">
      <PageHeader icon={Settings2} title={t('reportBuilder.title') || 'Rapor Oluşturucu'} subtitle={t('reportBuilder.subtitle') || 'Özel raporlar oluşturun, filtreleyin ve dışa aktarın'} actions={<div className="flex gap-2">
            <Button variant="outline" size="sm" onClick={() => setShowTemplates(!showTemplates)} data-testid="templates-toggle-btn">
              <FolderOpen className="w-4 h-4 mr-1.5" />
              Şablonlar {templatesError ? '(!)' : `(${templates.length})`}
            </Button>
            <Button variant="outline" size="sm" onClick={() => setShowSaveDialog(true)} disabled={!selectedSource || selectedColumns.length === 0} data-testid="save-template-btn">
              <BookmarkPlus className="w-4 h-4 mr-1.5" />Kaydet
            </Button>
          </div>} />

      {templatesError && <Card className="border-rose-200 bg-rose-50/40">
          <CardContent className="py-3 text-xs text-rose-700">
            Şablonlar yüklenemedi. Bağlantınızı kontrol edip
            <button className="underline ml-1" onClick={fetchTemplates}>tekrar deneyin</button>.
          </CardContent>
        </Card>}

      {/* Save Template Dialog */}
      {showSaveDialog && <Card className="border-sky-200 bg-sky-50/40" data-testid="save-template-dialog">
          <CardContent className="pt-4 pb-3 flex items-end gap-3">
            <div className="flex-1">
              <Label className="text-xs text-gray-600">Şablon Adı</Label>
              <Input value={templateName} onChange={e => setTemplateName(e.target.value)} placeholder="Aylık gelir raporu..." className="mt-1 h-9" data-testid="template-name-input" />
            </div>
            <Button size="sm" onClick={saveTemplate} data-testid="save-template-confirm-btn">
              <Save className="w-4 h-4 mr-1" />Kaydet
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setShowSaveDialog(false)}>
              <X className="w-4 h-4" />
            </Button>
          </CardContent>
        </Card>}

      {/* Templates Panel */}
      {showTemplates && templates.length > 0 && <Card data-testid="templates-panel">
          <CardHeader className="pb-2"><CardTitle className="text-sm">Kayıtlı Şablonlar</CardTitle></CardHeader>
          <CardContent>
            <div className="grid gap-2 md:grid-cols-2 lg:grid-cols-3">
              {templates.map(tpl => <div key={tpl.id} className="flex items-center gap-2 p-2.5 border rounded-lg hover:bg-slate-50 transition-colors">
                  <button onClick={() => loadTemplate(tpl)} className="flex-1 text-left" data-testid={`template-load-${tpl.id}`}>
                    <p className="text-sm font-medium text-gray-900">{tpl.name}</p>
                    <p className="text-xs text-gray-500">{tpl.config?.data_source} | {tpl.config?.columns?.length} sütun</p>
                  </button>
                  <Button size="sm" variant="ghost" className="text-rose-500 hover:text-rose-700 h-7 w-7 p-0" onClick={() => deleteTemplate(tpl.id, tpl.name)} data-testid={`template-delete-${tpl.id}`}>
                    <Trash2 className="w-3.5 h-3.5" />
                  </Button>
                </div>)}
            </div>
          </CardContent>
        </Card>}

      {/* Step 1: Data Source */}
      <Card data-testid="step-data-source">
        <CardHeader className="pb-3">
          <CardTitle className="text-sm flex items-center gap-2">
            <Database className="w-4 h-4 text-sky-600" />
            1. Veri Kaynağı
          </CardTitle>
        </CardHeader>
        <CardContent>
          <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-2">
            {Object.entries(dataSources).map(([key, src]) => <button key={key} onClick={() => handleSourceChange(key)} className={`p-3 rounded-lg border text-left transition-all ${selectedSource === key ? 'border-sky-500 bg-sky-50 ring-1 ring-sky-200' : 'border-gray-200 hover:border-gray-300 hover:bg-slate-50'}`} data-testid={`source-${key}`}>
                <p className="text-sm font-medium text-gray-900">{src.label}</p>
                <p className="text-xs text-gray-500 mt-0.5">{Object.keys(src.columns).length} alan</p>
              </button>)}
          </div>
        </CardContent>
      </Card>

      {/* Step 2: Columns */}
      {selectedSource && <Card data-testid="step-columns">
          <CardHeader className="pb-3">
            <div className="flex items-center justify-between">
              <CardTitle className="text-sm flex items-center gap-2">
                <Columns className="w-4 h-4 text-emerald-600" />
                2. Sütunlar
                {selectedColumns.length > 0 && <Badge variant="secondary" className="text-xs">{selectedColumns.length} seçili</Badge>}
              </CardTitle>
              <div className="flex gap-1">
                <Button size="sm" variant="ghost" className="text-xs h-7" onClick={selectAllColumns}>Tümünü Seç</Button>
                <Button size="sm" variant="ghost" className="text-xs h-7" onClick={clearAllColumns}>{t('common.clear')}</Button>
              </div>
            </div>
          </CardHeader>
          <CardContent>
            <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-4 gap-1.5">
              {Object.entries(sourceColumns).map(([key, col]) => {
            const isPii = piiColumnSet.has(key);
            const selected = selectedColumns.includes(key);
            return <button key={key} onClick={() => toggleColumn(key)} className={`flex items-center gap-2 px-3 py-2 rounded-md text-sm transition-all ${selected ? 'bg-emerald-50 border border-emerald-300 text-emerald-800' : 'bg-white border border-gray-200 text-gray-700 hover:bg-slate-50'}`} data-testid={`col-${key}`}>
                    <div className={`w-3.5 h-3.5 rounded border flex items-center justify-center text-xs ${selected ? 'bg-emerald-500 border-emerald-500 text-white' : 'border-gray-300'}`} />
                    <span className="truncate">{col.label}</span>
                    {isPii && <Badge variant="outline" className="text-[9px] border-rose-200 text-rose-600">KVKK</Badge>}
                    <Badge variant="outline" className="text-[9px] ml-auto shrink-0 capitalize">{col.type}</Badge>
                  </button>;
          })}
            </div>
          </CardContent>
        </Card>}

      {/* Step 3: Date Range & Filters */}
      {selectedSource && selectedColumns.length > 0 && <Card data-testid="step-filters">
          <CardHeader className="pb-3">
            <div className="flex items-center justify-between">
              <CardTitle className="text-sm flex items-center gap-2">
                <Filter className="w-4 h-4 text-amber-600" />
                3. Tarih Aralığı & Filtreler
              </CardTitle>
              <Button size="sm" variant="ghost" className="text-xs h-7" onClick={() => setShowFilters(!showFilters)}>
                {showFilters ? <ChevronUp className="w-3 h-3 mr-1" /> : <ChevronDown className="w-3 h-3 mr-1" />}
                {showFilters ? 'Gizle' : 'Gelişmiş'}
              </Button>
            </div>
          </CardHeader>
          <CardContent className="space-y-4">
            <div>
              <Label className="text-xs text-gray-500 mb-2 block">Hızlı Tarih Seçimi</Label>
              <div className="flex flex-wrap gap-1.5">
                {DATE_PRESETS.map(p => <button key={p.id} onClick={() => applyDatePreset(p.id)} className={`px-3 py-1.5 rounded-full text-xs font-medium transition-all ${datePreset === p.id ? 'bg-amber-100 text-amber-800 border border-amber-300' : 'bg-slate-100 text-slate-600 hover:bg-slate-200 border border-transparent'}`} data-testid={`preset-${p.id}`}>
                    {p.label}
                  </button>)}
              </div>
            </div>

            <div className="grid grid-cols-2 gap-3 max-w-md">
              <div>
                <Label className="text-xs text-gray-500">Başlangıç</Label>
                <Input ref={dateFromInput} type="date" value={dateFrom} onChange={e => {
              setDateFrom(e.target.value);
              setDatePreset('');
            }} className="mt-1 h-9" data-testid="date-from-input" />
              </div>
              <div>
                <Label className="text-xs text-gray-500">Bitiş</Label>
                <Input ref={dateToInput} type="date" value={dateTo} onChange={e => {
              setDateTo(e.target.value);
              setDatePreset('');
            }} className="mt-1 h-9" data-testid="date-to-input" />
              </div>
            </div>

            <div className="grid grid-cols-2 md:grid-cols-3 gap-3 max-w-2xl">
              <div>
                <Label className="text-xs text-gray-500">Sıralama Sütunu</Label>
                <Select value={sortBy} onValueChange={setSortBy}>
                  <SelectTrigger className="mt-1 h-9" data-testid="sort-by-select"><SelectValue placeholder="Seçiniz..." /></SelectTrigger>
                  <SelectContent>
                    {selectedColumns.map(col => <SelectItem key={col} value={col}>{sourceColumns[col]?.label || col}</SelectItem>)}
                  </SelectContent>
                </Select>
              </div>
              <div>
                <Label className="text-xs text-gray-500">Sıralama Yönü</Label>
                <Select value={sortOrder} onValueChange={setSortOrder}>
                  <SelectTrigger className="mt-1 h-9" data-testid="sort-order-select"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="desc">Azalan</SelectItem>
                    <SelectItem value="asc">Artan</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              <div>
                <Label className="text-xs text-gray-500">Limit (max {maxLimit})</Label>
                <Input type="number" value={limit} onChange={e => setLimit(Math.max(1, Math.min(parseInt(e.target.value, 10) || 500, maxLimit)))} className="mt-1 h-9" min={1} max={maxLimit} data-testid="limit-input" />
              </div>
            </div>

            {showFilters && <div className="space-y-3 pt-2 border-t">
                <div className="flex items-center justify-between">
                  <Label className="text-xs text-gray-500">Gelişmiş Filtreler</Label>
                  <Button size="sm" variant="outline" className="text-xs h-7" onClick={addFilter} data-testid="add-filter-btn">
                    <Plus className="w-3 h-3 mr-1" />Filtre Ekle
                  </Button>
                </div>
                {filters.map((f, i) => <div key={f.id || i} className="flex items-center gap-2 bg-slate-50 p-2.5 rounded-lg" data-testid={`filter-row-${i}`}>
                    <Select value={f.field} onValueChange={v => updateFilter(i, 'field', v)}>
                      <SelectTrigger className="h-8 text-xs flex-1"><SelectValue placeholder="Alan..." /></SelectTrigger>
                      <SelectContent>
                        {selectedColumns.map(col => <SelectItem key={col} value={col}>{sourceColumns[col]?.label || col}</SelectItem>)}
                      </SelectContent>
                    </Select>
                    <Select value={f.operator} onValueChange={v => updateFilter(i, 'operator', v)}>
                      <SelectTrigger className="h-8 text-xs w-32"><SelectValue /></SelectTrigger>
                      <SelectContent>
                        {OPERATORS.map(op => <SelectItem key={op.value} value={op.value}>{op.label}</SelectItem>)}
                      </SelectContent>
                    </Select>
                    {renderFilterValueInput(f, i)}
                    <Button size="sm" variant="ghost" className="h-8 w-8 p-0 text-rose-500" onClick={() => removeFilter(i)}>
                      <X className="w-3.5 h-3.5" />
                    </Button>
                  </div>)}
                {filters.length === 0 && <p className="text-xs text-gray-400">Henüz filtre eklenmedi. "Filtre Ekle" ile başlayın.</p>}
              </div>}
          </CardContent>
        </Card>}

      {/* Generate / Export */}
      {selectedSource && selectedColumns.length > 0 && <div className="flex flex-wrap gap-2" data-testid="action-buttons">
          <Button onClick={generateReport} disabled={loading} data-testid="generate-report-btn">
            {loading ? <Loader2 className="w-4 h-4 mr-2 animate-spin" /> : <Play className="w-4 h-4 mr-2" />}
            Rapor Oluştur
          </Button>
          {reportData && <Button variant="outline" size="sm" onClick={generateReport} disabled={loading}>
              <RefreshCw className="w-4 h-4 mr-1.5" />Yenile
            </Button>}
          <Button variant="outline" onClick={() => exportFile('excel')} disabled={exporting || !selectedSource} data-testid="export-excel-btn">
            {exporting ? <Loader2 className="w-4 h-4 mr-2 animate-spin" /> : <FileSpreadsheet className="w-4 h-4 mr-2" />}
            Excel
          </Button>
          <Button variant="outline" onClick={() => exportFile('pdf')} disabled={exporting || !selectedSource} data-testid="export-pdf-btn">
            {exporting ? <Loader2 className="w-4 h-4 mr-2 animate-spin" /> : <FileText className="w-4 h-4 mr-2" />}
            PDF {selectedColumns.length > 8 && <span className="ml-1 text-[10px] text-amber-600">(geniş)</span>}
          </Button>
        </div>}

      {/* Results */}
      {reportData && <Card data-testid="report-results">
          <CardHeader className="pb-3">
            <div className="flex items-center justify-between flex-wrap gap-2">
              <CardTitle className="text-sm flex items-center gap-2">
                <Table2 className="w-4 h-4 text-indigo-600" />
                Sonuçlar
                <Badge variant="secondary" className="text-xs">{reportData.length} kayıt</Badge>
                {piiMasked && <Badge variant="outline" className="text-[10px] border-rose-200 text-rose-600">PII maskeli</Badge>}
              </CardTitle>
              <div className="flex gap-1.5">
                <Button size="sm" variant="outline" className="text-xs h-7" onClick={() => exportFile('excel')}>
                  <FileSpreadsheet className="w-3 h-3 mr-1" />Excel
                </Button>
                <Button size="sm" variant="outline" className="text-xs h-7" onClick={() => exportFile('pdf')}>
                  <FileText className="w-3 h-3 mr-1" />PDF
                </Button>
              </div>
            </div>
          </CardHeader>
          <CardContent>
            {resultScope?.truncated && <p role="status" className="mb-3 text-sm text-amber-800">
              Sınırlı rapor: {resultScope.matchedCount} kaydın ilk {reportData.length} satırı alındı. Özet ve Excel/PDF yalnız bu satırları içerir. Tam rapor için tarih aralığını daraltın veya satır limitini artırın.
            </p>}
            {resultScope?.grain === 'folio_currency' && <p className="mb-3 text-xs text-slate-500">Her folyo ve para birimi ayrı satırdır. Farklı dövizler birbirine eklenmez.</p>}
            {Object.keys(summary).length > 0 && <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">
                {Object.entries(summary).map(([col, stats]) => {
            const colType = sourceColumns[col]?.type;
            const groups = colType === 'currency' && stats.by_currency ? Object.entries(stats.by_currency) : [[null, stats]];
            return <div key={col} className="p-3 bg-white border border-slate-200 rounded-lg border-l-4 border-l-sky-500" data-testid={`summary-${col}`}>
                      <p className="text-xs text-gray-500 font-medium">{columnLabels[col] || col}</p>
                      {groups.map(([code, values]) => {
                        const fmt = colType === 'currency' ? v => formatCurrency(v, code || currencyCode) : v => v?.toLocaleString(i18n.language);
                        return <div key={code || col}>
                          <p className="text-lg font-bold text-gray-900 mt-0.5 break-words">{fmt(values.sum)}</p>
                          <div className="flex flex-wrap gap-x-3 mt-1 text-[10px] text-gray-500">
                            <span>Ort: {fmt(values.avg)}</span><span>Min: {fmt(values.min)}</span><span>Max: {fmt(values.max)}</span>
                          </div>
                        </div>;
                      })}
                    </div>;
          })}
              </div>}

            <div className="overflow-x-auto rounded-lg border">
              <table className="w-full text-sm" data-testid="report-table">
                <thead>
                  <tr className="bg-slate-50 border-b">
                    <th className="py-2.5 px-3 text-left text-xs font-semibold text-gray-500 w-10">#</th>
                    {resultColumns.map(col => <th key={col} className="py-2.5 px-3 text-left text-xs font-semibold text-gray-600 cursor-pointer hover:text-sky-600" onClick={() => {
                  const nextOrder = sortBy === col && sortOrder === 'asc' ? 'desc' : 'asc';
                  setSortBy(col);
                  setSortOrder(nextOrder);
                  generateReport({ sort_by: col, sort_order: nextOrder });
                }}>
                        <span className="flex items-center gap-1">
                          {columnLabels[col] || sourceColumns[col]?.label || col}
                          {sortBy === col && <ArrowUpDown className="w-3 h-3 text-sky-500" />}
                        </span>
                      </th>)}
                  </tr>
                </thead>
                <tbody>
                  {reportData.slice(0, 100).map((row, i) => <tr key={row.id || i} className="border-b hover:bg-sky-50/30 transition-colors">
                      <td className="py-2 px-3 text-xs text-gray-400">{i + 1}</td>
                      {resultColumns.map(col => {
                  const val = row[col];
                  const colType = sourceColumns[col]?.type;
                  let display;
                  if (colType === 'currency' && typeof val === 'number') display = formatCurrency(val, row.currency || currencyCode);else if (colType === 'boolean') display = val ? 'Evet' : 'Hayır';else if (Array.isArray(val)) display = val.join(', ');else display = val !== null && val !== undefined && val !== '' ? String(val) : '-';
                  return <td key={col} className="py-2 px-3 text-xs text-gray-700 max-w-[200px] truncate" title={String(display)}>
                            {colType === 'select' ? <Badge variant="outline" className="text-[10px] capitalize">{display}</Badge> : display}
                          </td>;
                })}
                    </tr>)}
                </tbody>
              </table>
              {reportData.length > 100 && <div className="p-3 text-center text-xs text-gray-400 bg-slate-50 border-t">
                  Toplam {reportData.length} kayıttan ilk 100 tanesi gösteriliyor. Tamamını görmek için Excel/PDF olarak dışa aktarın.
                </div>}
            </div>

            {reportData.length === 0 && <div className="text-center py-12 text-gray-400">
                <BarChart3 className="w-12 h-12 mx-auto mb-3 opacity-30" />
                <p className="text-sm">Seçilen kriterlere uygun kayıt bulunamadı</p>
                <p className="text-xs mt-1">Filtrelerinizi genişletmeyi veya tarih aralığını değiştirmeyi deneyin</p>
              </div>}
          </CardContent>
        </Card>}

      {!selectedSource && <Card className="border-dashed border-2" data-testid="empty-state">
          <CardContent className="py-16">
            <div className="text-center">
              <Settings2 className="w-16 h-16 text-gray-300 mx-auto mb-4" />
              <h3 className="text-lg font-semibold text-gray-700 mb-2">Özel Rapor Oluşturun</h3>
              <p className="text-sm text-gray-500 max-w-md mx-auto">
                Yukarıdan bir veri kaynağı seçerek başlayın. Sütunları, filtreleri ve tarih aralığını belirleyip
                raporunuzu anında oluşturabilir, Excel veya PDF olarak indirebilirsiniz.
              </p>
            </div>
          </CardContent>
        </Card>}
    </div>;
};
export default ReportBuilder;
