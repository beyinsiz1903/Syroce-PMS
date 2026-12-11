import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useEffect, useState } from 'react';
import { toast } from 'sonner';
import axios from 'axios';
import { useTranslation } from 'react-i18next';
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Textarea } from '@/components/ui/textarea';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { useCurrency } from '@/context/CurrencyContext';
import { formatCurrency } from '@/lib/currency';
import { useBusinessDate } from '@/hooks/useBusinessDate';
import {
  INVENTORY_CATEGORY_OPTIONS,
  INVENTORY_UNIT_OPTIONS,
  inventoryCategoryLabel,
  inventoryUnitLabel,
} from '@/lib/accountingLabels';

export const DEFAULT_EXPENSE_VAT_RATE = 20;
export const createBankAccountInitialState = (currency) => ({
  name: '', bank_name: '', account_number: '', iban: '', currency, balance: 0,
});

export const ExpenseDialog = ({ open, onClose, suppliers }) => {
  const { t } = useTranslation();
  const { code: tenantCurrency } = useCurrency();
  const businessDate = useBusinessDate();
  const [form, setForm] = useState({
    category: 'supplies', description: '', amount: 0, vat_rate: DEFAULT_EXPENSE_VAT_RATE,
    date: businessDate, supplier_id: '', payment_method: 'cash', notes: '', currency: tenantCurrency
  });

  useEffect(() => {
    if (open) {
      setForm((current) => (
        !current.description && !(Number(current.amount) > 0)
          ? { ...current, date: businessDate, currency: tenantCurrency }
          : current
      ));
    }
  }, [businessDate, open, tenantCurrency]);

  const handleSubmit = async (e) => {
    e.preventDefault();
    try {
      const payload = {
        category: form.category,
        description: form.description,
        amount: Number.isFinite(form.amount) ? form.amount : 0,
        vat_rate: Number.isFinite(form.vat_rate) ? form.vat_rate : 0,
        date: form.date,
        supplier_id: form.supplier_id && form.supplier_id !== 'none' ? form.supplier_id : null,
        payment_method: form.payment_method || null,
        notes: form.notes || null,
        currency: form.currency,
      };
      await axios.post('/accounting/expenses', payload);
      toast.success(t('messages.success.saved') || 'Kaydedildi');
      onClose();
      setForm({ category: 'supplies', description: '', amount: 0, vat_rate: DEFAULT_EXPENSE_VAT_RATE, date: businessDate, supplier_id: '', payment_method: 'cash', notes: '', currency: tenantCurrency });
    } catch (error) {
      toast.error(displayErrorMessage(error.response?.data?.detail || t('messages.error.saveFailed') || 'Kaydedilemedi'));
    }
  };

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t('invoice.recordExpense', 'Record Expense')}</DialogTitle>
        </DialogHeader>
        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <Label>{t('common.category', 'Category')}</Label>
            <Select value={form.category} onValueChange={(v) => setForm({...form, category: v})}>
              <SelectTrigger><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="salaries">{t('invoice.salaries', 'Salaries')}</SelectItem>
                <SelectItem value="utilities">{t('invoice.utilities', 'Utilities')}</SelectItem>
                <SelectItem value="supplies">{t('invoice.supplies', 'Supplies')}</SelectItem>
                <SelectItem value="maintenance">{t('invoice.maintenance', 'Maintenance')}</SelectItem>
                <SelectItem value="marketing">{t('invoice.marketing', 'Marketing')}</SelectItem>
                <SelectItem value="rent">{t('invoice.rent', 'Rent')}</SelectItem>
                <SelectItem value="insurance">{t('invoice.insurance', 'Insurance')}</SelectItem>
                <SelectItem value="taxes">{t('invoice.taxes', 'Taxes')}</SelectItem>
                <SelectItem value="other">{t('common.other', 'Other')}</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <div>
            <Label>{t('common.description', 'Description')}</Label>
            <Input value={form.description} onChange={(e) => setForm({...form, description: e.target.value})} required />
          </div>
          <div className="grid grid-cols-3 gap-4">
            <div>
              <Label>{t('invoice.amountExclVAT', 'Amount (excl. VAT)')}</Label>
              <Input type="number" step="0.01" value={form.amount} onChange={(e) => setForm({...form, amount: parseFloat(e.target.value)})} required />
            </div>
            <div>
              <Label>{t('invoice.vatRate', 'VAT Rate %')}</Label>
              <Select value={form.vat_rate.toString()} onValueChange={(v) => setForm({...form, vat_rate: parseFloat(v)})}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="0">0%</SelectItem>
                  <SelectItem value="1">1%</SelectItem>
                  <SelectItem value="8">8%</SelectItem>
                  <SelectItem value="10">10%</SelectItem>
                  <SelectItem value="18">18%</SelectItem>
                  <SelectItem value="20">20%</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div>
              <Label>{t('invoice.currency', 'Para Birimi')}</Label>
              <Select value={form.currency} onValueChange={(currency) => setForm({...form, currency})}>
                <SelectTrigger data-testid="expense-currency"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="TRY">TRY</SelectItem>
                  <SelectItem value="EUR">EUR</SelectItem>
                  <SelectItem value="USD">USD</SelectItem>
                  <SelectItem value="GBP">GBP</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>
          <div>
            <Label>{t('common.date', 'Date')}</Label>
            <Input type="date" value={form.date} onChange={(e) => setForm({...form, date: e.target.value})} required />
          </div>
          <div>
            <Label>{t('invoice.supplierOptional', 'Tedarikçi (isteğe bağlı)')}</Label>
            <Select value={form.supplier_id} onValueChange={(v) => setForm({...form, supplier_id: v})}>
              <SelectTrigger><SelectValue placeholder={t('invoice.selectSupplier', 'Tedarikçi seçin')} /></SelectTrigger>
              <SelectContent>
                <SelectItem value="none">{t('common.none', 'None')}</SelectItem>
                {suppliers.map(s => <SelectItem key={s.id} value={s.id}>{s.name}</SelectItem>)}
              </SelectContent>
            </Select>
          </div>
          <div>
            <Label>{t('invoice.paymentMethod', 'Payment Method')}</Label>
            <Select value={form.payment_method} onValueChange={(v) => setForm({...form, payment_method: v})}>
              <SelectTrigger><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="cash">{t('pms.cash', 'Cash')}</SelectItem>
                <SelectItem value="card">{t('pms.card', 'Card')}</SelectItem>
                <SelectItem value="bank_transfer">{t('pms.bankTransfer', 'Bank Transfer')}</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <div className="pt-4 border-t">
            <div className="flex justify-between text-lg font-bold">
              <span>{t('invoice.totalInclVAT', 'Total (incl. VAT)')}:</span>
              <span>{formatCurrency((form.amount || 0) * (1 + (form.vat_rate || 0) / 100), form.currency, { decimals: 2 })}</span>
            </div>
          </div>
          <Button type="submit" className="w-full">{t('invoice.recordExpense', 'Record Expense')}</Button>
        </form>
      </DialogContent>
    </Dialog>
  );
};

export const SupplierDialog = ({ open, onClose, onCreated }) => {
  const { t } = useTranslation();
  const [form, setForm] = useState({
    name: '', tax_office: '', tax_number: '', email: '', phone: '', address: '', category: 'general'
  });

  const handleSubmit = async (e) => {
    e.preventDefault();
    try {
      const response = await axios.post('/accounting/suppliers', {
        name: form.name,
        tax_office: form.tax_office || null,
        tax_number: form.tax_number || null,
        email: form.email || null,
        phone: form.phone || null,
        address: form.address || null,
        category: form.category || 'general',
      });
      if (!response.data?.id) throw new Error('Tedarikçi kaydı doğrulanamadı.');
      toast.success(t('messages.success.saved') || 'Kaydedildi');
      setForm({ name: '', tax_office: '', tax_number: '', email: '', phone: '', address: '', category: 'general' });
      if (onCreated) onCreated(response.data); else onClose();
    } catch (error) {
      toast.error(displayErrorMessage(error.response?.data?.detail || t('messages.error.saveFailed') || 'Kaydedilemedi'));
    }
  };

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t('invoice.addSupplier', 'Add Supplier')}</DialogTitle>
        </DialogHeader>
        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <Label>{t('common.name', 'Name')} *</Label>
            <Input value={form.name} onChange={(e) => setForm({...form, name: e.target.value})} required />
          </div>
          <div className="grid grid-cols-2 gap-4">
            <div>
              <Label>{t('invoice.taxOffice', 'Tax Office')}</Label>
              <Input value={form.tax_office} onChange={(e) => setForm({...form, tax_office: e.target.value})} />
            </div>
            <div>
              <Label>{t('invoice.taxNumber', 'Tax No')}</Label>
              <Input value={form.tax_number} onChange={(e) => setForm({...form, tax_number: e.target.value})} />
            </div>
          </div>
          <div className="grid grid-cols-2 gap-4">
            <div>
              <Label>{t('common.email', 'Email')}</Label>
              <Input type="email" value={form.email} onChange={(e) => setForm({...form, email: e.target.value})} />
            </div>
            <div>
              <Label>{t('common.phone', 'Phone')}</Label>
              <Input value={form.phone} onChange={(e) => setForm({...form, phone: e.target.value})} />
            </div>
          </div>
          <div>
            <Label>{t('common.address', 'Address')}</Label>
            <Textarea value={form.address} onChange={(e) => setForm({...form, address: e.target.value})} rows={2} />
          </div>
          <Button type="submit" className="w-full">{t('invoice.addSupplier', 'Add Supplier')}</Button>
        </form>
      </DialogContent>
    </Dialog>
  );
};

export const BankAccountDialog = ({ open, onClose }) => {
  const { t } = useTranslation();
  const { code: tenantCurrency } = useCurrency();
  const [form, setForm] = useState(() => createBankAccountInitialState(tenantCurrency));

  useEffect(() => {
    if (open) {
      setForm((current) => (
        !current.name && !current.bank_name && !current.account_number && !(Number(current.balance) > 0)
          ? { ...current, currency: tenantCurrency }
          : current
      ));
    }
  }, [open, tenantCurrency]);

  const handleSubmit = async (e) => {
    e.preventDefault();
    try {
      await axios.post('/accounting/bank-accounts', {
        name: form.name,
        bank_name: form.bank_name,
        account_number: form.account_number,
        iban: form.iban || null,
        currency: form.currency || tenantCurrency,
        balance: Number.isFinite(form.balance) ? form.balance : 0,
      });
      toast.success(t('messages.success.saved') || 'Kaydedildi');
      onClose();
      setForm(createBankAccountInitialState(tenantCurrency));
    } catch (error) {
      toast.error(displayErrorMessage(error.response?.data?.detail || t('messages.error.saveFailed') || 'Kaydedilemedi'));
    }
  };

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t('invoice.addBankAccount', 'Add Bank Account')}</DialogTitle>
        </DialogHeader>
        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <Label>{t('invoice.accountName', 'Account Name')} *</Label>
            <Input value={form.name} onChange={(e) => setForm({...form, name: e.target.value})} required />
          </div>
          <div>
            <Label>{t('invoice.bankName', 'Bank Name')} *</Label>
            <Input value={form.bank_name} onChange={(e) => setForm({...form, bank_name: e.target.value})} required />
          </div>
          <div>
            <Label>{t('invoice.accountNumber', 'Account No')} *</Label>
            <Input value={form.account_number} onChange={(e) => setForm({...form, account_number: e.target.value})} required />
          </div>
          <div>
            <Label>IBAN</Label>
            <Input value={form.iban} onChange={(e) => setForm({...form, iban: e.target.value})} />
          </div>
          <div className="grid grid-cols-2 gap-4">
            <div>
              <Label>{t('invoice.currency', 'Currency')}</Label>
              <Select value={form.currency} onValueChange={(v) => setForm({...form, currency: v})}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="USD">USD</SelectItem>
                  <SelectItem value="EUR">EUR</SelectItem>
                  <SelectItem value="TRY">TRY</SelectItem>
                  <SelectItem value="GBP">GBP</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div>
              <Label>{t('invoice.openingBalance', 'Opening Balance')}</Label>
              <Input type="number" step="0.01" value={form.balance} onChange={(e) => setForm({...form, balance: parseFloat(e.target.value)})} />
            </div>
          </div>
          <Button type="submit" className="w-full">{t('invoice.addBankAccount', 'Add Bank Account')}</Button>
        </form>
      </DialogContent>
    </Dialog>
  );
};

export const InventoryDialog = ({ open, onClose }) => {
  const { t } = useTranslation();
  const { code: tenantCurrency } = useCurrency();
  const [form, setForm] = useState({
    name: '', category: 'supplies', unit: 'piece', quantity: 0, unit_cost: 0, reorder_level: 10, sku: '', currency: tenantCurrency
  });

  const handleSubmit = async (e) => {
    e.preventDefault();
    try {
      await axios.post('/accounting/inventory', {
        name: form.name,
        category: form.category,
        unit: form.unit,
        quantity: Number.isFinite(form.quantity) ? form.quantity : 0,
        unit_cost: Number.isFinite(form.unit_cost) ? form.unit_cost : 0,
        reorder_level: Number.isFinite(form.reorder_level) ? form.reorder_level : 0,
        sku: form.sku || null,
        currency: form.currency,
      });
      toast.success(t('messages.success.saved') || 'Kaydedildi');
      onClose();
      setForm({ name: '', category: 'supplies', unit: 'piece', quantity: 0, unit_cost: 0, reorder_level: 10, sku: '', currency: tenantCurrency });
    } catch (error) {
      toast.error(displayErrorMessage(error.response?.data?.detail || t('messages.error.saveFailed') || 'Kaydedilemedi'));
    }
  };

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t('invoice.addInventoryItem', 'Add Inventory Item')}</DialogTitle>
        </DialogHeader>
        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <Label>{t('invoice.itemName', 'Item Name')} *</Label>
            <Input value={form.name} onChange={(e) => setForm({...form, name: e.target.value})} required />
          </div>
          <div className="grid grid-cols-2 gap-4">
            <div>
              <Label>{t('common.category', 'Category')}</Label>
              <Select value={form.category} onValueChange={(category) => setForm({...form, category})}>
                <SelectTrigger data-testid="inventory-category"><SelectValue /></SelectTrigger>
                <SelectContent>
                  {INVENTORY_CATEGORY_OPTIONS.map((category) => (
                    <SelectItem key={category} value={category}>{inventoryCategoryLabel(t, category)}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div>
              <Label>SKU</Label>
              <Input value={form.sku} onChange={(e) => setForm({...form, sku: e.target.value})} />
            </div>
          </div>
          <div className="grid grid-cols-4 gap-4">
            <div>
              <Label>{t('invoice.quantity', 'Quantity')}</Label>
              <Input type="number" step="0.01" value={form.quantity} onChange={(e) => setForm({...form, quantity: parseFloat(e.target.value)})} required />
            </div>
            <div>
              <Label>{t('invoice.unit', 'Unit')}</Label>
              <Select value={form.unit} onValueChange={(unit) => setForm({...form, unit})}>
                <SelectTrigger data-testid="inventory-unit"><SelectValue /></SelectTrigger>
                <SelectContent>
                  {INVENTORY_UNIT_OPTIONS.map((unit) => (
                    <SelectItem key={unit} value={unit}>{inventoryUnitLabel(t, unit)}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div>
              <Label>{t('invoice.unitPrice', 'Unit Price')}</Label>
              <Input type="number" step="0.01" value={form.unit_cost} onChange={(e) => setForm({...form, unit_cost: parseFloat(e.target.value)})} required />
            </div>
            <div>
              <Label>{t('invoice.currency', 'Para Birimi')}</Label>
              <Select value={form.currency} onValueChange={(currency) => setForm({...form, currency})}>
                <SelectTrigger data-testid="inventory-currency"><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="TRY">TRY</SelectItem>
                  <SelectItem value="EUR">EUR</SelectItem>
                  <SelectItem value="USD">USD</SelectItem>
                  <SelectItem value="GBP">GBP</SelectItem>
                </SelectContent>
              </Select>
            </div>
          </div>
          <div>
            <Label>{t('invoice.reorderLevel', 'Reorder Level')}</Label>
            <Input type="number" value={form.reorder_level} onChange={(e) => setForm({...form, reorder_level: parseFloat(e.target.value)})} />
          </div>
          <Button type="submit" className="w-full">{t('invoice.addItem', 'Add Item')}</Button>
        </form>
      </DialogContent>
    </Dialog>
  );
};
