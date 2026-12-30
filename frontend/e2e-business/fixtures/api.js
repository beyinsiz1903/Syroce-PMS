import fs from 'node:fs';
import { randomUUID } from 'node:crypto';
import path from 'node:path';
import { request } from '@playwright/test';

// process.cwd() Playwright'ta config dizinidir (frontend/).
const TOKEN_FILE = path.join(process.cwd(), 'e2e-business', '.auth', 'token.json');

let cached = null;
export function loadToken() {
    if (cached) return cached;
    try {
        const raw = fs.readFileSync(TOKEN_FILE, 'utf-8');
        const obj = JSON.parse(raw);
        cached = obj.token || null;
    } catch {
        cached = null;
    }
    return cached;
}

export async function makeApi(baseURL) {
    const token = loadToken();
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
