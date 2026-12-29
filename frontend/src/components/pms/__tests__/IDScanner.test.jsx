import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const { post } = vi.hoisted(() => ({ post: vi.fn() }));
vi.mock('axios', () => ({ default: { post } }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key, fallback) => fallback ?? key }) }));
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }));

import GuestCreateDialog from '../GuestCreateDialog';

const scan = () => {
  render(<GuestCreateDialog open onClose={vi.fn()} onGuestCreated={vi.fn()} />);
  const file = new File(['x'], 'kimlik.png', { type: 'image/png' });
  fireEvent.change(document.querySelector('input[type=file]'), { target: { files: [file] } });
};

describe('guest ID scan', () => {
  beforeEach(() => {
    post.mockReset();
    vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  });
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it.each([
    ['tc_kimlik', '10000000146'],
    ['passport', 'U1234567'],
  ])('scans through the real endpoint and fills the right number for %s', async (document_type, number) => {
    const doc = { document_type, first_name: 'Test', last_name: 'Misafir', id_number: '10000000146', document_number: 'U1234567' };
    post.mockResolvedValue({ data: { success: true, documents: [doc] } });
    scan();
    expect(await screen.findByDisplayValue('Test Misafir')).toBeInTheDocument();
    expect(screen.getByDisplayValue(number)).toBeInTheDocument();
    expect(post.mock.calls[0][0]).toBe('/quick-id/scan');
  });

  it('does not copy demo people into the form', async () => {
    post.mockResolvedValue({ data: { success: true, demo_mode: true, documents: [{ first_name: 'Demo', last_name: 'Kişi' }] } });
    scan();
    await screen.findByText(/okunamadı/);
    expect(screen.queryByDisplayValue('Demo Kişi')).toBeNull();
  });

  it('shows a structured server error as text', async () => {
    post.mockRejectedValue({ response: { data: { detail: { code: 'QUICKID_DISABLED', message: 'Quick-ID entegrasyonu devre dışı bırakılmış.' } } } });
    scan();
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(/devre dışı/));
  });
});
