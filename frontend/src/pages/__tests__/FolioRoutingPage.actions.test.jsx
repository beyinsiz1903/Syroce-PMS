import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import api from '@/api/axios';
import { alertDialog, confirmDialog } from '@/lib/dialogs';
import FolioRoutingPage from '../FolioRoutingPage';

vi.mock('@/api/axios', () => ({ default: { get: vi.fn(), post: vi.fn(), delete: vi.fn() } }));
vi.mock('@/lib/dialogs', () => ({ alertDialog: vi.fn(), confirmDialog: vi.fn() }));

const formKeys = 'cm.pages_FolioRoutingPage.';
const existingRule = {
  id: 'rule-1',
  source_folio_id: 'source-folio',
  dest_folio_id: 'target-folio',
  charge_codes: ['ROOM'],
};

beforeEach(() => {
  vi.resetAllMocks();
  api.get.mockResolvedValue({ data: [existingRule] });
  api.post.mockResolvedValue({ data: { moved: 1, rules: 1 } });
});
afterEach(cleanup);

it('creates the same routing rule from the labelled form', async () => {
  const user = userEvent.setup();
  render(<FolioRoutingPage />);

  await user.type(screen.getByLabelText('Kaynak folyo'), ' source-folio ');
  await user.type(screen.getByLabelText('Hedef folyo'), ' target-folio ');
  await user.type(screen.getByLabelText(formKeys + 'ucret_kodlari'), 'ROOM, , TAX ');
  await user.type(screen.getByLabelText('Not'), 'Örnek not');
  await user.click(screen.getByRole('button', { name: formKeys + 'kural_ekle' }));

  expect(api.post).toHaveBeenCalledWith('/folio-routing', {
    source_folio_id: 'source-folio',
    dest_folio_id: 'target-folio',
    charge_codes: ['ROOM', 'TAX'],
    note: 'Örnek not',
  });
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
});

it('applies the rule to its source and deletes it only after confirmation', async () => {
  const user = userEvent.setup();
  confirmDialog.mockResolvedValueOnce(false).mockResolvedValueOnce(true);
  api.delete.mockResolvedValue({});
  render(<FolioRoutingPage />);

  const rules = within(await screen.findByRole('table', { name: 'Mevcut Kurallar' }));
  await user.click(rules.getByRole('button', { name: 'Uygula' }));
  expect(api.post).toHaveBeenCalledWith('/folio-routing/apply/source-folio');
  expect(alertDialog).toHaveBeenCalledWith({ message: 'Uygulandı: 1 ücret taşındı (1 kural)' });

  const remove = rules.getByRole('button', { name: formKeys + 'sil' });
  await user.click(remove);
  expect(api.delete).not.toHaveBeenCalled();
  await user.click(remove);
  expect(api.delete).toHaveBeenCalledWith('/folio-routing/rule-1');
  await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2));
});

it('displays the server decision when a role cannot create a rule', async () => {
  const user = userEvent.setup();
  api.post.mockRejectedValue({ response: { status: 403, data: { detail: 'Bu işlem için yetkiniz yok.' } } });
  render(<FolioRoutingPage />);

  await user.type(screen.getByLabelText('Kaynak folyo'), 'source-folio');
  await user.type(screen.getByLabelText('Hedef folyo'), 'target-folio');
  await user.click(screen.getByRole('button', { name: formKeys + 'kural_ekle' }));

  expect(await screen.findByRole('alert')).toHaveTextContent('Bu işlem için yetkiniz yok.');
  expect(screen.getByLabelText('Kaynak folyo')).toHaveValue('source-folio');
  expect(api.get).toHaveBeenCalledTimes(1);
});
