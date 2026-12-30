import { interfaceLabel } from '@/utils/interfaceLabel';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import axios from 'axios';
import { toast } from 'sonner';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Textarea } from '@/components/ui/textarea';

const MaintenanceDialog = ({ open, onClose, maintenanceForm = {}, setMaintenanceForm, onSuccess, source = 'housekeeping' }) => {
  // Odadan açılmadıysa (ör. Teknik Servis sayfasındaki "Yeni iş emri") oda numarası elle girilir; boş bırakılabilir.
  const roomFromContext = Boolean(maintenanceForm.room_id);
  const { t } = useTranslation();
  const [submitting, setSubmitting] = useState(false);

  const handleSubmit = async () => {
    if (!maintenanceForm.description?.trim()) {
      toast.error('Lütfen bir açıklama girin');
      return;
    }
    if (submitting) return;
    setSubmitting(true);
    try {
      const payload = {
        room_id: maintenanceForm.room_id,
        room_number: maintenanceForm.room_number,
        issue_type: maintenanceForm.issue_type || 'other',
        priority: maintenanceForm.priority || 'normal',
        source,
        description: maintenanceForm.description || undefined
      };
      const res = await axios.post('/maintenance/work-orders', payload, {
        headers: { Authorization: `Bearer ${localStorage.getItem('access_token')}` }
      });
      const roomLabel = res.data.room_number || maintenanceForm.room_number;
      toast.success(roomLabel ? `Oda ${roomLabel} için bakım iş emri oluşturuldu` : 'Bakım iş emri oluşturuldu');
      if (onSuccess) onSuccess();
      onClose();
    } catch (error) {
      console.error('Failed to create maintenance work order', error);
      toast.error(t('messages.error.saveFailed'));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>{t('maintenance.createWorkOrder')}</DialogTitle>
          <DialogDescription>
            {roomFromContext ? `${t('common.room')} ${maintenanceForm.room_number}` : 'Arızayı ve varsa odayı yazın.'}
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-4 mt-2">
          {!roomFromContext && (
            <div>
              <Label className="text-xs text-gray-600">{t('common.room')}</Label>
              <Input className="h-9 mt-1 text-sm" value={maintenanceForm.room_number || ''}
                onChange={(e) => setMaintenanceForm(prev => ({ ...prev, room_number: e.target.value }))}
                placeholder="Örn. 204 (boş bırakılabilir)" data-testid="maintenance-room-number" />
            </div>
          )}
          <div>
            <Label className="text-xs text-gray-600">{interfaceLabel("interfaceCopy.IssueType", "Issue Type")}</Label>
            <Select value={maintenanceForm.issue_type} onValueChange={(v) => setMaintenanceForm(prev => ({...prev, issue_type: v}))}>
              <SelectTrigger className="h-9 mt-1 text-sm"><SelectValue placeholder="Sorun türünü seçin" /></SelectTrigger>
              <SelectContent>
                <SelectItem value="housekeeping_damage">{interfaceLabel("maintenance.workOrderPage.issue.housekeeping_damage", "Oda Hasarı")}</SelectItem>
                <SelectItem value="plumbing">{interfaceLabel("maintenance.workOrderPage.issue.plumbing", "Plumbing")}</SelectItem>
                <SelectItem value="hvac">{interfaceLabel("maintenance.workOrderPage.issue.hvac", "Isıtma ve Klima")}</SelectItem>
                <SelectItem value="electrical">{interfaceLabel("maintenance.workOrderPage.issue.electrical", "Electrical")}</SelectItem>
                <SelectItem value="furniture">{interfaceLabel("maintenance.workOrderPage.issue.furniture", "Furniture")}</SelectItem>
                <SelectItem value="other">{t('folio.other')}</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <div>
            <Label className="text-xs text-gray-600">{t('common.priority')}</Label>
            <Select value={maintenanceForm.priority} onValueChange={(v) => setMaintenanceForm(prev => ({...prev, priority: v}))}>
              <SelectTrigger className="h-9 mt-1 text-sm"><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="low">{t('common.low')}</SelectItem>
                <SelectItem value="normal">{t('common.normal')}</SelectItem>
                <SelectItem value="high">{t('common.high')}</SelectItem>
                <SelectItem value="urgent">{t('common.urgent')}</SelectItem>
              </SelectContent>
            </Select>
          </div>
          <div>
            <Label className="text-xs text-gray-600">{t('common.description')}</Label>
            <Textarea className="mt-1 text-sm min-h-[80px]" value={maintenanceForm.description}
              onChange={(e) => setMaintenanceForm(prev => ({...prev, description: e.target.value}))}
              placeholder="Sorunu kısaca yazın" />
          </div>
        </div>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="outline" size="sm" onClick={onClose}>{t('common.cancel')}</Button>
          <Button size="sm" onClick={handleSubmit} disabled={submitting}>{submitting ? 'Kaydediliyor...' : t('maintenance.createWorkOrder')}</Button>
        </div>
      </DialogContent>
    </Dialog>
  );
};

export default MaintenanceDialog;
