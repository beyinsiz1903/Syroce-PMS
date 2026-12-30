import fs from 'node:fs';
import { randomUUID } from 'node:crypto';
import path from 'node:path';
import { request } from '@playwright/test';

const TOKEN_FILE = path.join(process.cwd(), 'e2e', '.auth', 'token.json');

// Bu takımın ortak kurulumu yok: belirteç yoksa bir kez giriş yapılır.
async function loadToken(baseURL) {
    try {
        const saved = JSON.parse(fs.readFileSync(TOKEN_FILE, 'utf-8'));
        if (saved.baseURL === baseURL && Date.now() - saved.at < 10 * 60_000) return saved.token;
    } catch { /* henüz giriş yapılmadı */ }
    const ctx = await request.newContext({ baseURL, ignoreHTTPSErrors: true, extraHTTPHeaders: { Origin: baseURL, Referer: baseURL } });
    const r = await ctx.post('/api/auth/login', {
        data: { email: process.env.E2E_EMAIL || 'demo@syroce.com', password: process.env.E2E_PASSWORD || 'demo123' },
    });
    const token = r.ok() ? (await r.json()).access_token : null;
    await ctx.dispose();
    if (!token) throw new Error(`API girişi başarısız: HTTP ${r.status()}`);
    fs.mkdirSync(path.dirname(TOKEN_FILE), { recursive: true });
    fs.writeFileSync(TOKEN_FILE, JSON.stringify({ token, baseURL, at: Date.now() }));
    return token;
}

export async function makeApi(baseURL) {
    const token = await loadToken(baseURL);
    const ctx = await request.newContext({
        baseURL,
        ignoreHTTPSErrors: true,
        extraHTTPHeaders: token 
            ? { Authorization: `Bearer ${token}`, Origin: baseURL, Referer: baseURL } 
            : { Origin: baseURL, Referer: baseURL },
    });
    return ctx;
}

export async function safeGet(ctx, url, opts = {}) {
    try {
        const r = await ctx.get(url, { failOnStatusCode: false, ...opts });
        return { status: r.status(), ok: r.ok(), body: await r.text().catch(() => '') };
    } catch (e) {
        return { status: 0, ok: false, body: '', error: e.message };
    }
}

async function _parse(r) {
    const text = await r.text().catch(() => '');
    let json = null;
    try { json = text ? JSON.parse(text) : null; } catch { json = null; }
    return { status: r.status(), ok: r.ok(), body: text, json };
}

const LOCKED_PATH = /^\/api\/(?:pms\/reservations|frontdesk\/(?:checkin|checkout))\/([^/?]+)/;

// Rezervasyon detayını değiştiren istekler, ekranda olduğu gibi düzenleme
// kilidi ister; kilit istekten hemen önce alınır, sonra bırakılır.
export async function safePost(ctx, url, data, opts = {}) {
    const locked = !url.includes('/edit-lock') && url.match(LOCKED_PATH);
    if (!locked) return rawPost(ctx, url, data, opts);
    const lockId = randomUUID();
    const lockUrl = `/api/pms/reservations/${locked[1]}/edit-lock`;
    const lease = await rawPost(ctx, `${lockUrl}/acquire`, { lock_id: lockId });
    if (!lease.ok) return rawPost(ctx, url, data, opts);
    try {
        return await rawPost(ctx, url, data, { ...opts, headers: { ...(opts.headers ?? {}), 'X-Reservation-Lock-ID': lockId } });
    } finally {
        await rawPost(ctx, `${lockUrl}/release`, { lock_id: lockId });
    }
}

async function rawPost(ctx, url, data, opts = {}) {
    try {
        const r = await ctx.post(url, { data, failOnStatusCode: false, ...opts });
        return await _parse(r);
    } catch (e) {
        return { status: 0, ok: false, body: '', json: null, error: e.message };
    }
}

export async function safeGetJson(ctx, url, opts = {}) {
    try {
        const r = await ctx.get(url, { failOnStatusCode: false, ...opts });
        return await _parse(r);
    } catch (e) {
        return { status: 0, ok: false, body: '', json: null, error: e.message };
    }
}
