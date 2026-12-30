import { toast } from 'sonner';
import { navigateInternal } from '@/lib/appNavigation';

const PMS_PATH = '/app/pms';
const CASHIER_TAB = 'cashier';

const detailText = detail => (typeof detail === 'string' ? detail : detail?.message || '');

export const isFrontDeskShiftMissing = error => error?.response?.status === 409
  && detailText(error.response.data?.detail).startsWith('Aktif kasa vardiyası yok');

export function openCashierTab() {
  // The PMS page follows the native hashchange event, which a router
  // navigation within the same page does not fire.
  if (window.location.pathname === PMS_PATH) window.location.hash = CASHIER_TAB;
  else navigateInternal(`${PMS_PATH}#${CASHIER_TAB}`);
}

/** Any cash collection screen can hit this refusal; offer the way out once. */
export function promptForCashShift(error) {
  if (!isFrontDeskShiftMissing(error)) return false;
  if (window.location.pathname === PMS_PATH && window.location.hash === `#${CASHIER_TAB}`) return false;
  toast.info('Nakit almak için kasa vardiyanızı açın.', {
    id: 'cash-shift-required',
    duration: 12000,
    action: { label: 'Kasaya git', onClick: openCashierTab },
  });
  return true;
}
