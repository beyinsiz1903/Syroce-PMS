import { interfaceLabel } from '@/utils/interfaceLabel';
import React from 'react';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Textarea } from '@/components/ui/textarea';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter } from '@/components/ui/dialog';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { Wallet, CreditCard, TrendingUp, AlertTriangle, FileText, DollarSign, ArrowDownCircle, ArrowUpCircle, Receipt, Banknote, Clock, CheckCircle, XCircle, Calendar, Filter, Download, Upload, Eye, Search, Plus, Minus, RefreshCw, ChevronRight, ChevronDown, BarChart3, PieChart, Activity, Users, Building, User, Briefcase, ShoppingCart, Coffee, Utensils, Bed, Home } from 'lucide-react';
import { useTranslation } from 'react-i18next';

export default function CashierShiftModal(props) {
  const { t } = useTranslation();
  const { cashierShiftModalOpen, formatCurrency, setCashierShiftModalOpen, shiftReportData, user } = props;
  const formatTotals = (totals, fallback = 0) => {
    const entries = Object.entries(totals || {}).filter(([, amount]) => Number(amount) !== 0);
    return entries.length
      ? entries.map(([currency, amount]) => formatCurrency(amount, currency)).join(' · ')
      : fallback == null ? 'Doğrulanmadı' : formatCurrency(fallback, shiftReportData?.currency);
  };
  const collections = shiftReportData?.collections || {};
  return (
    <Dialog open={cashierShiftModalOpen} onOpenChange={setCashierShiftModalOpen}>
      <DialogContent className="max-w-full w-[95vw] max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle className="flex items-center space-x-2">
            <User className="w-5 h-5 text-indigo-600" />
            <span>Kasiyer Vardiya Raporu</span>
          </DialogTitle>
        </DialogHeader>
    
        {shiftReportData ? (
          <div className="space-y-4">
            {/* Shift Info */}
            <Card className="bg-gradient-to-r from-indigo-50 to-indigo-50">
              <CardContent className="p-4">
                <div className="grid grid-cols-2 gap-4">
                  <div>
                    <p className="text-xs text-gray-600">Kasiyer</p>
                    <p className="font-bold text-gray-900">{shiftReportData.cashier_name || user?.name || 'N/A'}</p>
                  </div>
                  <div>
                    <p className="text-xs text-gray-600">Vardiya</p>
                    <p className="font-bold text-gray-900">{shiftReportData.shift_name || 'Günlük ödeme hareketleri'}</p>
                  </div>
                  <div>
                    <p className="text-xs text-gray-600">{t('cm.components_mobilefinance_dialogs_CashierShiftModal.baslangic')}</p>
                    <p className="text-sm font-medium">
                      <Clock className="w-3 h-3 inline mr-1" />
                      {shiftReportData.shift_start ? new Date(shiftReportData.shift_start).toLocaleTimeString('tr-TR', { hour: '2-digit', minute: '2-digit' }) : 'Vardiya seçilmedi'}
                    </p>
                  </div>
                  <div>
                    <p className="text-xs text-gray-600">{t('cm.components_mobilefinance_dialogs_CashierShiftModal.bitis')}</p>
                    <p className="text-sm font-medium">
                      <Clock className="w-3 h-3 inline mr-1" />
                      {shiftReportData.shift_end ? new Date(shiftReportData.shift_end).toLocaleTimeString('tr-TR', { hour: '2-digit', minute: '2-digit' }) : 'Vardiya seçilmedi'}
                    </p>
                  </div>
                </div>
              </CardContent>
            </Card>

            {/* Opening/Closing Balance */}
            <Card>
              <CardHeader className="pb-3">
                <CardTitle className="text-base">Kasa Durumu</CardTitle>
              </CardHeader>
              <CardContent className="space-y-2">
                <div className="flex justify-between p-3 bg-blue-50 rounded">
                  <span className="text-gray-700">{t('cm.components_mobilefinance_dialogs_CashierShiftModal.acilis_bakiyesi')}</span>
                  <span className="font-bold text-blue-700">
                    {shiftReportData.opening_balance == null ? 'Doğrulanmadı' : formatCurrency(shiftReportData.opening_balance)}
                  </span>
                </div>
                <div className="flex justify-between p-3 bg-green-50 rounded">
                  <span className="text-gray-700">{t('cm.components_mobilefinance_dialogs_CashierShiftModal.toplam_tahsilat')}</span>
                  <span className="font-bold text-green-700">
                    {formatTotals(shiftReportData.totals_by_currency, collections.total)}
                  </span>
                </div>
                <div className="flex justify-between p-3 bg-red-50 rounded">
                  <span className="text-gray-700">{t('cm.components_mobilefinance_dialogs_CashierShiftModal.odemeler')}</span>
                  <span className="font-bold text-red-700">
                    {shiftReportData.total_paid_out == null ? 'Doğrulanmadı' : formatCurrency(shiftReportData.total_paid_out, shiftReportData.currency)}
                  </span>
                </div>
                <div className="flex justify-between p-4 bg-indigo-100 rounded-lg border-2 border-indigo-300">
                  <span className="font-bold text-indigo-900">{t('cm.components_mobilefinance_dialogs_CashierShiftModal.beklenen_bakiye')}</span>
                  <span className="font-bold text-2xl text-indigo-700">
                    {shiftReportData.expected_closing_balance == null && shiftReportData.expected_balance == null ? 'Doğrulanmadı' : formatCurrency(shiftReportData.expected_closing_balance ?? shiftReportData.expected_balance, shiftReportData.currency)}
                  </span>
                </div>
            
                {shiftReportData.actual_balance !== undefined && (
                  <>
                    <div className="flex justify-between p-3 bg-yellow-50 rounded mt-2">
                      <span className="text-gray-700">{t('cm.components_mobilefinance_dialogs_CashierShiftModal.fiili_bakiye')}</span>
                      <span className="font-bold">
                        {formatCurrency(shiftReportData.actual_balance)}
                      </span>
                    </div>
                    <div className={`flex justify-between p-3 rounded ${
                      Math.abs(shiftReportData.variance || 0) < 0.01 ? 'bg-green-50' : 'bg-red-50'
                    }`}>
                      <span className="text-gray-700">Fark:</span>
                      <span className={`font-bold ${
                        Math.abs(shiftReportData.variance || 0) < 0.01 ? 'text-green-700' : 'text-red-700'
                      }`}>
                        {shiftReportData.variance == null ? 'Doğrulanmadı' : `${shiftReportData.variance >= 0 ? '+' : ''}${formatCurrency(shiftReportData.variance)}`}
                      </span>
                    </div>
                  </>
                )}
              </CardContent>
            </Card>

            {/* Transaction Summary */}
            <Card>
              <CardHeader className="pb-3">
                <CardTitle className="text-base">{t('cm.components_mobilefinance_dialogs_CashierShiftModal.islem_ozeti')}</CardTitle>
              </CardHeader>
              <CardContent>
                <div className="grid grid-cols-2 gap-3">
                  <div className="text-center p-3 bg-green-50 rounded">
                    <p className="text-xs text-green-600">{t('cm.components_mobilefinance_dialogs_CashierShiftModal.toplam_islem')}</p>
                    <p className="text-2xl font-bold text-green-900">
                      {shiftReportData.transaction_count || 0}
                    </p>
                  </div>
                  <div className="text-center p-3 bg-blue-50 rounded">
                    <p className="text-xs text-blue-600">{interfaceLabel("interfaceCopy.CheckIn", "Check-in")}</p>
                    <p className="text-2xl font-bold text-blue-900">
                      {shiftReportData.checkin_count ?? 'Doğrulanmadı'}
                    </p>
                  </div>
                  <div className="text-center p-3 bg-indigo-50 rounded">
                    <p className="text-xs text-indigo-600">{interfaceLabel("interfaceCopy.CheckOut", "Check-out")}</p>
                    <p className="text-2xl font-bold text-indigo-900">
                      {shiftReportData.checkout_count ?? 'Doğrulanmadı'}
                    </p>
                  </div>
                  <div className="text-center p-3 bg-amber-50 rounded">
                    <p className="text-xs text-amber-600">{t('cm.components_mobilefinance_dialogs_CashierShiftModal.ort_islem')}</p>
                    <p className="text-2xl font-bold text-amber-900">
                      {formatTotals(shiftReportData.average_by_currency, shiftReportData.average_transaction)}
                    </p>
                  </div>
                </div>
              </CardContent>
            </Card>

            {/* Payment Methods Breakdown */}
            {(shiftReportData.payment_methods_by_currency || shiftReportData.payment_methods) && (
              <Card>
                <CardHeader className="pb-3">
                  <CardTitle className="text-base">{t('cm.components_mobilefinance_dialogs_CashierShiftModal.odeme_yontemleri')}</CardTitle>
                </CardHeader>
                <CardContent className="space-y-2">
                  {Object.entries(shiftReportData.payment_methods_by_currency || shiftReportData.payment_methods).map(([method, data]) => (
                    <div key={method} className="p-3 bg-gray-50 rounded border">
                      <div className="flex items-center justify-between">
                        <div className="flex-1">
                          <p className="font-bold text-gray-900 capitalize">
                            {method === 'cash' ? 'Nakit' : 
                             method === 'card' ? 'Kredi Kartı' :
                             method === 'transfer' ? 'Havale' :
                             method === 'check' ? 'Çek' : method}
                          </p>
                          <p className="text-xs text-gray-500">
                            {shiftReportData.payment_method_counts?.[method] ?? data?.count ?? '—'} {t('cm.components_mobilefinance_dialogs_CashierShiftModal.islem')}
                          </p>
                        </div>
                        <p className="font-bold text-lg text-indigo-700">
                          {typeof data === 'object' ? formatTotals(data) : formatCurrency(data || 0, shiftReportData.currency)}
                        </p>
                      </div>
                    </div>
                  ))}
                </CardContent>
              </Card>
            )}

            {/* Shift Notes */}
            {shiftReportData.notes && (
              <Card className="bg-yellow-50">
                <CardHeader className="pb-3">
                  <CardTitle className="text-base">Notlar</CardTitle>
                </CardHeader>
                <CardContent>
                  <p className="text-sm text-gray-700">{shiftReportData.notes}</p>
                </CardContent>
              </Card>
            )}

            <Button 
              className="w-full bg-indigo-600 hover:bg-indigo-700"
              onClick={() => setCashierShiftModalOpen(false)}
            >
              <CheckCircle className="w-4 h-4 mr-2" />
              {t('common.closeReport', { defaultValue: 'Raporu kapat' })}
            </Button>
          </div>
        ) : (
          <div className="text-center py-8">
            <User className="w-12 h-12 mx-auto text-gray-300 mb-2" />
            <p className="text-gray-500">{t('cm.components_mobilefinance_dialogs_CashierShiftModal.vardiya_raporu_yukleniyor')}</p>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
