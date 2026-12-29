// @vitest-environment node
import { afterEach, describe, expect, it, vi } from 'vitest';
import worker, { buildMail, parseLead } from '../../public-site/worker.mjs';

const lead = { full_name: 'Ada Test', company: 'Örnek Otel', phone: '5551234567', email: 'ada@example.com' };

function post(body, headers = {}) {
  return new Request('https://syroce.com/api/leads/contact', {
    method: 'POST',
    headers: { Origin: 'https://syroce.com', 'Content-Type': 'application/json', ...headers },
    body: typeof body === 'string' ? body : JSON.stringify(body),
  });
}

function environment(overrides = {}) {
  return { LEAD_FROM: 'demo@syroce.com', LEAD_TO: 'info@syroce.com', EMAIL: { send: vi.fn() }, ...overrides };
}

describe('public site demo form', () => {
  afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });

  it('mails a valid request to the configured address only', async () => {
    const env = environment();
    const response = await worker.fetch(post({
      ...lead, message: 'Merhaba\n40 oda', to: 'other@example.com', metadata: { utm_source: 'google', ip: '1.2.3.4' },
    }), env);
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ ok: true, deduped: false });
    const mail = env.EMAIL.send.mock.calls[0][0];
    expect(mail).toMatchObject({ to: 'info@syroce.com', replyTo: 'ada@example.com', subject: 'Yeni demo talebi: Örnek Otel' });
    expect(mail.text).toContain('Kampanya kaynağı: google');
    expect(mail.text).toContain('Mesaj:\nMerhaba\n40 oda');
    expect(mail.text).not.toContain('1.2.3.4');
  });

  it.each([
    ['missing name', { ...lead, full_name: '  ' }],
    ['invalid e-mail', { ...lead, email: 'ada@example' }],
    ['two addresses', { ...lead, email: 'ada@example.com,b@example.com' }],
    ['wrong type', { ...lead, phone: 5551234567 }],
    ['too long', { ...lead, message: 'a'.repeat(5001) }],
    ['broken JSON', '{'],
    ['no object', 'null'],
  ])('answers 422 and sends nothing for %s', async (_, body) => {
    const env = environment();
    expect((await worker.fetch(post(body), env)).status).toBe(422);
    expect(env.EMAIL.send).not.toHaveBeenCalled();
  });

  it('refuses other sites, other methods, other content types and oversized bodies', async () => {
    const env = environment();
    expect((await worker.fetch(post(lead, { Origin: 'https://evil.example' }), env)).status).toBe(403);
    expect((await worker.fetch(post(lead, { 'Content-Type': 'text/plain' }), env)).status).toBe(415);
    expect((await worker.fetch(post('a'.repeat(20_001)), env)).status).toBe(413);
    expect((await worker.fetch(new Request('https://syroce.com/api/leads/contact'), env)).status).toBe(405);
    expect(env.EMAIL.send).not.toHaveBeenCalled();
  });

  it('stops repeated requests from one visitor', async () => {
    const limit = vi.fn().mockResolvedValue({ success: false });
    const env = environment({ LEAD_LIMIT: { limit } });
    expect((await worker.fetch(post(lead, { 'CF-Connecting-IP': '203.0.113.7' }), env)).status).toBe(429);
    expect(limit).toHaveBeenCalledWith({ key: '203.0.113.7' });
    expect(env.EMAIL.send).not.toHaveBeenCalled();
  });

  it('never reports success when the mail was not sent, and logs no personal data', async () => {
    const log = vi.spyOn(console, 'error').mockImplementation(() => {});
    const failing = environment({ EMAIL: { send: vi.fn().mockRejectedValue(new Error('rejected ada@example.com')) } });
    expect((await worker.fetch(post(lead), failing)).status).toBe(502);
    expect((await worker.fetch(post(lead), environment({ EMAIL: undefined }))).status).toBe(502);
    expect((await worker.fetch(post(lead), environment({ LEAD_TO: '' }))).status).toBe(502);
    expect(JSON.stringify(log.mock.calls)).not.toContain('ada@');
  });

  it('can send through Resend instead', async () => {
    const request = vi.fn().mockResolvedValue(new Response('{}'));
    vi.stubGlobal('fetch', request);
    const env = environment({ EMAIL: undefined, RESEND_API_KEY: 'test' });
    expect((await worker.fetch(post(lead), env)).status).toBe(200);
    expect(JSON.parse(request.mock.calls[0][1].body)).toMatchObject({ to: ['info@syroce.com'], reply_to: 'ada@example.com' });
    request.mockResolvedValue(new Response('{}', { status: 403 }));
    vi.spyOn(console, 'error').mockImplementation(() => {});
    expect((await worker.fetch(post(lead), env)).status).toBe(502);
  });

  it('keeps single-line fields on one line', () => {
    const parsed = parseLead({ ...lead, company: 'Otel\r\nTelefon: sahte' });
    expect(parsed.company).toBe('Otel Telefon: sahte');
    expect(buildMail(parsed, environment()).subject).not.toMatch(/[\r\n]/);
  });

  it('answers the home page text request and leaves pages to the static files', async () => {
    const ASSETS = { fetch: vi.fn().mockResolvedValue(new Response('page')) };
    expect(await (await worker.fetch(new Request('https://syroce.com/api/site-content'), environment())).json()).toEqual({});
    expect((await worker.fetch(new Request('https://syroce.com/api/auth/login'), environment())).status).toBe(404);
    expect(await (await worker.fetch(new Request('https://syroce.com/yok'), environment({ ASSETS }))).text()).toBe('page');
  });
});
