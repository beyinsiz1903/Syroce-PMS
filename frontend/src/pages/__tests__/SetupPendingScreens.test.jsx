// Kurulumu bekleyen modüller: ekran neyin eksik olduğunu ve nereden
// ayarlanacağını söylemeli, sahte bağlantı ya da örnek veri göstermemeli.
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const { get, post } = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }));
vi.mock('axios', () => ({ default: { get, post, put: vi.fn(), delete: vi.fn(), isAxiosError: () => false } }));
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn(), info: vi.fn(), warning: vi.fn() } }));

import WhatsAppFastSetupHint from '@/components/WhatsAppFastSetupHint';
import AIChatbot from '@/pages/AIChatbot';
import ReputationManager from '@/pages/ReputationManager';
import SocialMediaRadar from '@/pages/SocialMediaRadar';
import QuickIdSettings from '@/pages/admin/QuickIdSettings';

const show = (ui) => render(<MemoryRouter>{ui}</MemoryRouter>);
const answer = (routes) => get.mockImplementation((url) => Promise.resolve({ data: routes[url] ?? {} }));

beforeEach(() => {
  get.mockReset();
  post.mockReset();
  window.Element.prototype.scrollIntoView = vi.fn();
});
afterEach(() => cleanup());

describe('setup-pending screens', () => {
  it('chatbot names the missing server setting', async () => {
    answer({ '/ai/setup-status': { llm_configured: false, missing: ['OPENAI_API_KEY'] } });
    show(<AIChatbot />);
    expect(await screen.findByTestId('ai-chat-setup')).toHaveTextContent('OPENAI_API_KEY');
  });

  it('chatbot stays quiet when the connection is set up', async () => {
    answer({ '/ai/setup-status': { llm_configured: true, missing: [] } });
    show(<AIChatbot />);
    await waitFor(() => expect(get).toHaveBeenCalledWith('/ai/setup-status'));
    expect(screen.queryByTestId('ai-chat-setup')).not.toBeInTheDocument();
  });

  it('messaging settings explain why Facebook setup is closed', async () => {
    answer({ '/whatsapp/oauth-config': { available: false, app_id: null } });
    show(<WhatsAppFastSetupHint />);
    const notice = await screen.findByTestId('messaging-whatsapp-fast-setup');
    expect(notice).toHaveTextContent('FACEBOOK_APP_ID, FACEBOOK_APP_SECRET');
  });

  it('messaging settings link to Facebook setup when the server supports it', async () => {
    answer({ '/whatsapp/oauth-config': { available: true, app_id: '1' } });
    show(<WhatsAppFastSetupHint />);
    expect(await screen.findByRole('button', { name: /Facebook ile Bağlan/ })).toBeEnabled();
  });

  it('messaging settings claim nothing when the state cannot be read', async () => {
    get.mockRejectedValue(new Error('offline'));
    const { container } = show(<WhatsAppFastSetupHint />);
    await waitFor(() => expect(get).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  it('reputation page says no review source is connected', async () => {
    get.mockImplementation((url) => Promise.resolve({
      data: url.includes('overview') ? { data_available: false, total_reviews: 0 } : {},
    }));
    show(<ReputationManager />);
    expect(await screen.findByTestId('reputation-setup')).toHaveTextContent('TripAdvisor');
  });

  it('social media radar neither fakes a connection nor shows sample messages', async () => {
    get.mockResolvedValue({ data: [] });
    show(<SocialMediaRadar />);
    expect(screen.getByTestId('social-radar-setup')).toHaveTextContent('Meta');
    fireEvent.mouseDown(screen.getByRole('tab', { name: /Bağlantılar/ }), { button: 0, ctrlKey: false });
    const buttons = await screen.findAllByRole('button', { name: /Henüz bağlanamıyor/ });
    expect(buttons).toHaveLength(3);
    buttons.forEach((button) => expect(button).toBeDisabled());
    expect(post).not.toHaveBeenCalled();
  });

  it('Quick-ID settings say which key is missing', async () => {
    get.mockResolvedValue({ data: {
      openai: { configured: false, env_fallback: false }, gemini: { configured: false, env_fallback: false },
      demo_mode: false, service_key_configured: true,
    } });
    show(<QuickIdSettings />);
    expect(await screen.findByTestId('quickid-setup')).toHaveTextContent('OpenAI veya Google Gemini');
  });
});
