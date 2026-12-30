import { useState } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { Loader2 } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { errorMessage } from '@/utils/errorMessage';
import { isValidMoneyInput, moneyInputProps, parseMoneyInput } from '@/lib/moneyInput';

// Shown when a cash payment is refused because the cashier has no open drawer.
export default function POSCashShiftDialog({ outlet, open, onClose }) {
  const [openingCash, setOpeningCash] = useState('0');
  const [saving, setSaving] = useState(false);
  const valid = isValidMoneyInput(openingCash);

  const openShift = async event => {
    event.preventDefault();
    if (!valid || saving) return;
    setSaving(true);
    try {
      await axios.post('/pos/ext/shifts/open', { outlet_id: outlet.id, opening_cash: parseMoneyInput(openingCash) });
      toast.success('POS vardiyanız açıldı. Ödemeyi yeniden alabilirsiniz.');
      setOpeningCash('0');
      onClose();
    } catch (error) {
      toast.error(errorMessage(error.response?.data?.detail || 'POS vardiyası açılamadı'));
    } finally {
      setSaving(false);
    }
  };

  return <Dialog open={open} onOpenChange={next => { if (!next && !saving) onClose(); }}>
    <DialogContent className="max-w-md" data-testid="pos-cash-shift-dialog">
      <form onSubmit={openShift} className="space-y-4">
        <DialogHeader>
          <DialogTitle>Nakit için POS vardiyası gerekli</DialogTitle>
          <DialogDescription>
            {outlet?.name || 'Bu satış noktası'} için açık vardiyanız yok; ödeme alınmadı. Alacağınız nakit ön büro kasasına değil, burada açacağınız POS vardiyasına yazılır ve vardiya kapanışında sayılır.
          </DialogDescription>
        </DialogHeader>
        <label className="block text-sm font-medium">Açılış nakdi (çekmecedeki bozuk para)
          <Input {...moneyInputProps} className="mt-1" value={openingCash} onChange={event => setOpeningCash(event.target.value)} data-testid="pos-shift-opening-cash" />
        </label>
        <DialogFooter>
          <Button type="button" variant="outline" disabled={saving} onClick={onClose}>Vazgeç</Button>
          <Button type="submit" disabled={!valid || saving} data-testid="pos-shift-open">
            {saving && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}Vardiyayı aç
          </Button>
        </DialogFooter>
      </form>
    </DialogContent>
  </Dialog>;
}
