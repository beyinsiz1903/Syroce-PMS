// Serves the demo form of syroce.com. Pages are static files and never run this.
// A request is e-mailed to the team and is neither stored nor logged here.

const MAX_BODY_BYTES = 20_000;
const FIELDS = [
  // name, label, maximum length, required
  ['full_name', 'Ad soyad', 200, true],
  ['company', 'İşletme', 200, true],
  ['phone', 'Telefon', 40, true],
  ['email', 'E-posta', 254, true],
  ['business_type', 'İşletme türü', 120, false],
  ['message', 'Mesaj', 5000, false],
];
const SOURCE_FIELDS = [
  ['utm_source', 'Kampanya kaynağı'],
  ['utm_medium', 'Kampanya aracı'],
  ['utm_campaign', 'Kampanya'],
  ['landing_path', 'Geldiği sayfa'],
];

const json = (body, status = 200) => Response.json(body, {
  status,
  headers: { 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff' },
});

// Everything except the message is a single line, so no field can imitate another.
const oneLine = value => value.replace(/[\p{Cc}\p{Zl}\p{Zp}]+/gu, ' ').trim();

/** Returns the cleaned fields, or null when the form is not valid. */
export function parseLead(input) {
  if (!input || typeof input !== 'object' || Array.isArray(input)) return null;
  const lead = {};
  for (const [name, , max, required] of FIELDS) {
    const raw = input[name] ?? '';
    if (typeof raw !== 'string') return null;
    const value = name === 'message' ? raw.trim() : oneLine(raw);
    if (value.length > max || (required && !value)) return null;
    lead[name] = value;
  }
  if (!/^[^\s@<>",;:]+@[^\s@<>",;:]+\.[^\s@<>",;:.]{2,}$/.test(lead.email)) return null;
  const metadata = input.metadata && typeof input.metadata === 'object' ? input.metadata : {};
  for (const [name] of SOURCE_FIELDS) {
    if (typeof metadata[name] === 'string') lead[name] = oneLine(metadata[name]).slice(0, 200);
  }
  return lead;
}

export function buildMail(lead, env, now = new Date()) {
  const lines = [...FIELDS.filter(([name]) => name !== 'message'), ...SOURCE_FIELDS]
    .filter(([name]) => lead[name])
    .map(([name, label]) => `${label}: ${lead[name]}`);
  lines.push(`Tarih: ${now.toLocaleString('tr-TR', { timeZone: 'Europe/Istanbul' })}`);
  if (lead.message) lines.push('', 'Mesaj:', lead.message);
  return {
    from: { email: env.LEAD_FROM, name: 'Syroce demo formu' },
    to: env.LEAD_TO,
    replyTo: lead.email,
    subject: `Yeni demo talebi: ${lead.company}`.slice(0, 150),
    text: lines.join('\n'),
  };
}

/** Cloudflare Email Service when bound, otherwise Resend when its key is set. */
async function sendMail(mail, env) {
  if (!env.LEAD_FROM || !env.LEAD_TO) throw new Error('mail_not_configured');
  if (env.EMAIL) return void await env.EMAIL.send(mail);
  if (!env.RESEND_API_KEY) throw new Error('mail_not_configured');
  const response = await fetch('https://api.resend.com/emails', {
    method: 'POST',
    headers: { Authorization: `Bearer ${env.RESEND_API_KEY}`, 'Content-Type': 'application/json' },
    body: JSON.stringify({
      from: `${mail.from.name} <${mail.from.email}>`,
      to: [mail.to],
      reply_to: mail.replyTo,
      subject: mail.subject,
      text: mail.text,
    }),
    signal: AbortSignal.timeout(10_000),
  });
  if (!response.ok) throw new Error(`resend_${response.status}`);
}

/** Reads at most MAX_BODY_BYTES, whatever Content-Length claims. */
async function readBody(request) {
  const chunks = [];
  let size = 0;
  for await (const chunk of request.body ?? []) {
    size += chunk.byteLength;
    if (size > MAX_BODY_BYTES) return null;
    chunks.push(chunk);
  }
  return new Blob(chunks).text();
}

async function handleLead(request, env) {
  if (request.method !== 'POST') return json({ ok: false }, 405);
  // Only the form on this site may post; JSON also forces a CORS preflight elsewhere.
  if (request.headers.get('Origin') !== new URL(request.url).origin) return json({ ok: false }, 403);
  if (!request.headers.get('Content-Type')?.startsWith('application/json')) return json({ ok: false }, 415);
  if (env.LEAD_LIMIT) {
    const { success } = await env.LEAD_LIMIT.limit({ key: request.headers.get('CF-Connecting-IP') || 'unknown' });
    if (!success) return json({ ok: false }, 429);
  }

  const body = await readBody(request);
  if (body === null) return json({ ok: false }, 413);
  let lead;
  try {
    lead = parseLead(JSON.parse(body));
  } catch {
    lead = null;
  }
  if (!lead) return json({ ok: false }, 422);

  try {
    await sendMail(buildMail(lead, env), env);
  } catch (error) {
    // The visitor is told it failed; a lost request must never look delivered.
    // Error codes only: messages can quote addresses.
    console.error('demo lead mail failed', error?.code || error?.name);
    return json({ ok: false }, 502);
  }
  return json({ ok: true, deduped: false });
}

export default {
  async fetch(request, env) {
    const { pathname } = new URL(request.url);
    if (pathname === '/api/leads/contact') return handleLead(request, env);
    // The home page asks for edited texts; the public site uses the built-in ones.
    if (pathname === '/api/site-content') return json({});
    if (pathname.startsWith('/api/')) return json({ ok: false }, 404);
    return env.ASSETS.fetch(request);
  },
};
