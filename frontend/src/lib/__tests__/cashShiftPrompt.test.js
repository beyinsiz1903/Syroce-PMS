import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const { info } = vi.hoisted(() => ({ info: vi.fn() }));
vi.mock('sonner', () => ({ toast: { info } }));

import { registerAppNavigation } from '@/lib/appNavigation';
import { promptForCashShift } from '@/lib/cashShiftPrompt';

const refusal = (detail, status = 409) => ({ response: { status, data: { detail } } });
const MISSING = "Aktif kasa vardiyası yok. Önce 'Vardiya Aç' işlemini yapın.";

describe('front desk cash shift prompt', () => {
  let unregister;
  const navigate = vi.fn();
  beforeEach(() => { vi.clearAllMocks(); unregister = registerAppNavigation(navigate); });
  afterEach(() => { unregister(); window.history.replaceState(null, '', '/'); });

  it('offers a way to the cashier tab from any other screen', () => {
    window.history.replaceState(null, '', '/invoices');
    expect(promptForCashShift(refusal(MISSING))).toBe(true);
    info.mock.calls[0][1].action.onClick();
    expect(navigate).toHaveBeenCalledWith('/app/pms#cashier', {});
  });

  it('switches the tab in place when the PMS page is already open', () => {
    window.history.replaceState(null, '', '/app/pms#frontdesk');
    promptForCashShift(refusal(MISSING));
    info.mock.calls[0][1].action.onClick();
    expect(window.location.hash).toBe('#cashier');
    expect(navigate).not.toHaveBeenCalled();
  });

  it('stays silent for other conflicts and on the cashier tab itself', () => {
    expect(promptForCashShift(refusal('Bu kayıt başka bir kullanıcı tarafından değiştirildi'))).toBe(false);
    expect(promptForCashShift(refusal(MISSING, 400))).toBe(false);
    window.history.replaceState(null, '', '/app/pms#cashier');
    expect(promptForCashShift(refusal(MISSING))).toBe(false);
    expect(info).not.toHaveBeenCalled();
  });
});
