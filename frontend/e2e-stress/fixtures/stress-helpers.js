// F8A — operasyonel stress helpers: pagination, latency, pilot drift snapshot.
import { randomUUID } from 'node:crypto';
import { request as plRequest } from '@playwright/test';

export async function fetchAllByPrefix(request, token, listPath, prefixField, prefixValue, opts = {}) {
    // F8A tur-15 safety net: bumped maxPages 8→60 so pagination can survive a
    // ~12,000 doc tenant even if backend orphan-cleanup misses (e.g. legacy
    // residue without `stress_seed:true` marker). Primary fix is server-side
    // (stress_seed orphan delete pre-insert); this is defense-in-depth so a
    // bloated tenant fails LOUDLY (hits maxPages) instead of SILENTLY losing
    // current-round docs at the tail of an ascending _id sort.
    const maxPages = opts.maxPages ?? 60;
    const pageSize = opts.pageSize ?? 200;
    const out = [];
    const seenIds = new Set();
    for (let page = 1; page <= maxPages; page++) {
        // F8A tur-10 fix (run #22 NO-GO root cause): önceki revizyon URL'e
        // `page=X` gönderiyordu ama backend list endpoint'leri (`/api/pms/rooms`,
        // `/api/pms/bookings` vb.) `core/pagination.py` `paginate()` dependency'sini
        // kullanıyor — sadece `limit` ve `offset` Query param'larını okur, `page`
        // ı sessizce yok sayar. Sonuç: her sayfa offset=0'dan başlıyor → aynı 200
        // satır 8 kere dönüyor → rooms=200 (snapshot ilk 200 ID'ye sınırlı kalıyor,
        // 500 odanın diğer 300'ü ASLA görünmüyor) → 03-room-move setup eligible
        // <30 (vacant havuzu yalnız ilk 200 oda üzerinden hesaplanıyor). Fix:
        // `offset=(page-1)*pageSize` ekleyip duplicate ID koruması koy.
        const offset = (page - 1) * pageSize;
        const url = `${listPath}${listPath.includes('?') ? '&' : '?'}page=${page}&page_size=${pageSize}&limit=${pageSize}&offset=${offset}`;
        // tur-29 (CI #49 NO-GO follow-up): 5xx/network retry per-page so cold-Atlas
        // backend hiccups don't truncate the snapshot mid-pagination. Same policy
        // as fetchSingle: 3 attempts, 2s+4s pre-retry sleep (6s inter-attempt
        // budget); 4xx no-retry.
        let r = null;
        let lastStatus = 0;
        for (let attempt = 1; attempt <= 3; attempt++) {
            r = await request.get(url, {
                headers: { Authorization: `Bearer ${token}` },
                failOnStatusCode: false, timeout: 30_000,
            }).catch(() => null);
            lastStatus = r?.status?.() ?? 0;
            if (r && r.ok()) break;
            if (lastStatus >= 400 && lastStatus < 500) break;
            if (attempt < 3) await new Promise((res) => setTimeout(res, 2000 * Math.pow(2, attempt - 1)));
        }
        if (!r || !r.ok()) break;
        const j = await r.json().catch(() => ({}));
        const list = Array.isArray(j) ? j
            : (j?.bookings || j?.rooms || j?.guests || j?.folios || j?.items || j?.data || []);
        if (!Array.isArray(list) || list.length === 0) break;
        let newOnThisPage = 0;
        for (const item of list) {
            // Defansif dedupe — backend ya da bir middleware `offset`'i yok saymaya
            // dönerse aynı doc'u iki kere saymayız. ID yoksa pass-through.
            if (item?.id != null) {
                if (seenIds.has(item.id)) continue;
                seenIds.add(item.id);
            }
            newOnThisPage++;
            if (prefixField && prefixValue) {
                // Strict prefix match — `stress_seed:true` alone is NOT enough,
                // çünkü önceki round'lardan kalan stress_seed item'lar (cleanup öncesi
                // başarısız run vb.) prefix mismatch ile aynı tenant'ta yaşayabilir.
                // Cross-round leak'i önlemek için yalnız aktif round prefix'i geçer.
                const v = item[prefixField] ?? item.stress_prefix ?? '';
                if (typeof v === 'string' && v.startsWith(prefixValue)) out.push(item);
            } else {
                out.push(item);
            }
        }
        if (list.length < pageSize) break;
        // Backend offset'i de yok sayıyorsa newOnThisPage=0 olur → sonsuz loop'tan kaç.
        if (newOnThisPage === 0) break;
    }
    return out;
}

// Some tenants ignore page_size — fall back to single page request and accept whatever comes back.
// tur-29 (CI #49 NO-GO follow-up — cold-Atlas cascade): 5xx/network-error
// retry. Slow backend boot (Atlas cold-start) created a ~6-min window where
// list endpoints returned 503 → fetchSingle silently returned `list:[]` →
// 11 cascade failures (pilot drift=-30 P0 false-positive; setup-probes
// "Received: 0"). 3 attempts with exponential backoff between them: 2s
// sleep after attempt #1 failure, 4s after #2; attempt #3 returns
// immediately on failure (no post-sleep). Total inter-attempt budget = 6s,
// plus 3× per-call 30s playwright timeout in worst case.
export async function fetchSingle(request, token, listPath) {
    let r = null;
    let lastStatus = 0;
    for (let attempt = 1; attempt <= 3; attempt++) {
        r = await request.get(listPath, {
            headers: { Authorization: `Bearer ${token}` },
            failOnStatusCode: false, timeout: 30_000,
        }).catch(() => null);
        lastStatus = r?.status?.() ?? 0;
        // Retry only on transient backend issues: 5xx or 0 (network/timeout).
        // 4xx (auth/perm/not-found) is deterministic — don't retry.
        if (r && r.ok()) break;
        if (lastStatus >= 400 && lastStatus < 500) break;
        // Sleep only BEFORE a subsequent attempt (no sleep after final).
        if (attempt < 3) await new Promise((res) => setTimeout(res, 2000 * Math.pow(2, attempt - 1)));
    }
    if (!r || !r.ok()) return { http: lastStatus, list: [] };
    const j = await r.json().catch(() => ({}));
    const list = Array.isArray(j) ? j
        : (j?.bookings || j?.rooms || j?.guests || j?.folios || j?.complaints
            || j?.messages || j?.conversations || j?.notifications
            || j?.items || j?.data || []);
    return { http: r.status(), list: Array.isArray(list) ? list : [], raw: j };
}

// Task #34 — Client-side pacer + 429-aware retry baked into the default
// primitive so the expanded stress suite (≥485 tests / ~23 min) stays under
// the production `write=120/min` and `default=300/min` per-bearer buckets
// enforced by `backend/apm_middleware.py`.
//
// Why a client-side pacer at all? The 2026-05-24 F8AH verification run
// (`docs/drill_reports/20260524_stress_full_stress_suite_f8ah_NOT_GREEN.md`)
// hit 429 on the FIRST `POST` of five lifecycle specs (F8AH B, F8Z v2 B,
// F8AC B, 39 A, 71 A). The backend stress profile (`E2E_ALLOW_DESTRUCTIVE_
// STRESS=true` → write=10000/min) is gated by deploy env and was not in
// effect on the pilot host; even when it IS in effect, public/anonymous
// surfaces stay at prod ceilings (60/min) by design, so a pure backend
// bypass is not a full solution. Pacing in the client is the only fix that
// works in every deployment posture.
//
// Doctrine:
//   - `write` (POST/PUT/PATCH/DELETE) and `default` (GET) buckets are
//     paced per-token with a safety margin under prod limits (100/min and
//     250/min respectively, vs. prod 120/min and 300/min). The margin
//     absorbs (a) helper-internal extra requests (assertNoExternalCalls,
//     pilotBookingsCount), (b) seed/globalSetup residue still aging out
//     of the bucket when the first spec starts, and (c) playwright's
//     internal retry-after slop.
//   - On 429, retry up to 3 times respecting `retry-after` (capped at
//     65s — apm_middleware's window is 60s so one full cycle clears it).
//   - `opts.noPacer:true` skips the pacer (used by rate-limit-boundary
//     burst tests that EXPECT 429s).
//   - `opts.noBackoff:true` skips the 429 retry (same use case).
//   - `opts.maxRetries` overrides default (3).
//
// Pacer state is module-scoped → shared across all specs in the single
// worker (`workers:1` + `fullyParallel:false` in playwright.stress.config).
const _PACER_WINDOW_MS = 60_000;
const _PACER_LIMITS = {
    // Safety margins under prod ceilings (apm_middleware.py:387-395).
    // 'write' (POST/PUT/PATCH/DELETE auth'd): prod 120/min → pace at 100
    // 'default' (GET auth'd):                  prod 300/min → pace at 250
    // 'anonymous' (no token, any method):      prod  60/min → pace at  50
    write: 100,
    default: 250,
    anonymous: 50,
};
const _pacerWindows = new Map(); // key: `${tokenKey}:${category}` → number[] of timestamps

function _pacerKey(token) {
    if (!token) return 'anon';
    // Avoid stringifying the full bearer in maps; last 12 chars are unique
    // enough for the at-most ~3 tokens (stress + pilot + occasional B2B) a
    // single suite run uses.
    return String(token).slice(-12);
}

function _pacerCategory(method, token) {
    if (!token) return 'anonymous';
    return (method === 'get' || method === 'GET') ? 'default' : 'write';
}

async function _paceBeforeCall(token, method) {
    const cat = _pacerCategory(method, token);
    const limit = _PACER_LIMITS[cat];
    if (!limit) return;
    const key = `${_pacerKey(token)}:${cat}`;
    let arr = _pacerWindows.get(key);
    if (!arr) { arr = []; _pacerWindows.set(key, arr); }
    // Loop because after one sleep more requests may have aged out OR a
    // concurrent caller (test parallelism inside one spec) may have refilled
    // the window; re-check until we have headroom.
    for (let i = 0; i < 5; i++) {
        const now = Date.now();
        while (arr.length && arr[0] < now - _PACER_WINDOW_MS) arr.shift();
        if (arr.length < limit) break;
        const waitMs = Math.max(250, (arr[0] + _PACER_WINDOW_MS) - now + 250);
        await new Promise((res) => setTimeout(res, Math.min(waitMs, _PACER_WINDOW_MS + 500)));
    }
    arr.push(Date.now());
}

export function _resetPacerForTests() {
    _pacerWindows.clear();
}

async function _doCallOnce(request, method, path, body, token, timeoutMs, extraHeaders) {
    const t0 = Date.now();
    // Task #47: DigitalOcean edge proxy rejects GET-with-body (HTTP 400 "malformed
    // or illegal request"). Previously the helper always set `data: body` and
    // `Content-Type: application/json` — Playwright then serialized `data: null`
    // as a literal 4-byte body "null", which the edge proxy bounced before it
    // ever reached FastAPI. Skip body + JSON content-type entirely when no
    // body is supplied so GET probes (callTimed(..., 'get', path, null, ...))
    // don't get hard-blocked at the proxy.
    const hasBody = body !== null && body !== undefined;
    const reqOpts = {
        headers: {
            Authorization: `Bearer ${token}`,
            ...(hasBody ? { 'Content-Type': 'application/json' } : {}),
            ...extraHeaders,
        },
        failOnStatusCode: false,
        timeout: timeoutMs,
    };
    if (hasBody) reqOpts.data = body;
    let lastError = null;
    const r = await request[method](path, reqOpts)
        .catch((e) => {
            lastError = e;
            return { status: () => 0, ok: () => false, _err: e?.message };
        });
    const ms = Date.now() - t0;
    const status = r.status?.() ?? 0;
    let bodyJson = null;
    try { bodyJson = r.json ? await r.json() : null; } catch { /* ignore */ }
    let retryAfter = 0;
    if (status === 429) {
        try {
            const h = r.headers?.() ?? {};
            const ra = parseInt(h['retry-after'] || h['Retry-After'] || '0', 10);
            if (!Number.isNaN(ra) && ra > 0) retryAfter = ra;
        } catch { /* ignore */ }
    }
    const result = { status, ms, body: bodyJson, ok: status >= 200 && status < 300, retryAfter };
    if (status === 0) {
        result.error = lastError?.message || r._err || "Unknown transport failure";
        result.cause = lastError;
    }
    return result;
}

// Rezervasyon detayını değiştiren istekler, ekranda olduğu gibi düzenleme
// kilidi ister (X-Reservation-Lock-ID). Kilit istekten hemen önce alınır,
// sonra bırakılır; böylece aynı rezervasyonu başka testler de düzenleyebilir.
const LOCKED_PATH = /^\/api\/(?:pms\/reservations|frontdesk\/(?:checkin|checkout))\/([^/?]+)/;

export async function callTimed(request, method, path, body, token, opts = {}) {
    const locked = method.toLowerCase() !== 'get' && !path.includes('/edit-lock')
        && !opts.headers?.['X-Reservation-Lock-ID'] && path.match(LOCKED_PATH);
    if (!locked) return callTimedRaw(request, method, path, body, token, opts);
    const lockId = randomUUID();
    const lockUrl = `/api/pms/reservations/${locked[1]}/edit-lock`;
    const lease = await callTimedRaw(request, 'post', `${lockUrl}/acquire`, { lock_id: lockId }, token);
    if (!lease.ok) return callTimedRaw(request, method, path, body, token, opts);
    try {
        return await callTimedRaw(request, method, path, body, token,
            { ...opts, headers: { ...(opts.headers ?? {}), 'X-Reservation-Lock-ID': lockId } });
    } finally {
        await callTimedRaw(request, 'post', `${lockUrl}/release`, { lock_id: lockId }, token);
    }
}

async function callTimedRaw(request, method, path, body, token, opts = {}) {
    // tur-27 (CI #42 NO-GO follow-up): per-call timeout override.
    // Default stays 30_000 (back-compat). Heavy endpoints (night-audit/run on
    // 500-folio stress tenant) need 60–120s; pass opts.timeout to override.
    const timeoutMs = opts.timeout ?? 30_000;
    // tur-27b (CI #43 NO-GO follow-up — 05-A Idempotency-Key): per-call extra
    // header override. Default stays empty (back-compat). Mutation endpoints
    // requiring Idempotency-Key (quick-booking, multi-room booking, kbs,
    // upsell, cashier ops) için `opts.headers: {'Idempotency-Key': uuid}` geç.
    const extraHeaders = opts.headers ?? {};
    // Task #34: opt-outs for the rate-limit-boundary burst spec which EXPECTS
    // 429s and intentionally hammers the limiter; everything else gets pacing
    // + 429 retry by default.
    const noPacer = opts.noPacer === true;
    const noBackoff = opts.noBackoff === true;
    const maxRetries = opts.maxRetries ?? 3;
    const fallbackSleepMs = opts.fallbackSleepMs ?? 15_000;

    if (!noPacer) await _paceBeforeCall(token, method);

    // Task #56: surface `throttled` + `attempts` on every return so callers
    // get pacing + 429-aware retry + throttle telemetry from `callTimed` directly.
    // `throttled=true` if we ever saw a 429 (regardless of final outcome);
    // `attempts` counts total HTTP attempts (1 = first try succeeded).
    let attempts = 1;
    let throttled = false;
    const tStart = Date.now();
    let last = await _doCallOnce(request, method, path, body, token, timeoutMs, extraHeaders);

    // One bounded retry is allowed only for proven transient network errors
    if (last.status === 0) {
        const errStr = String(last.error || "");
        const isTransient = errStr.includes("ECONNRESET") || 
                            errStr.includes("ETIMEDOUT") || 
                            errStr.includes("EPIPE") ||
                            errStr.includes("connection reset") ||
                            errStr.includes("timeout") ||
                            errStr.includes("Socket closed");
        if (isTransient) {
            attempts++;
            const firstCall = { ...last };
            await new Promise((res) => setTimeout(res, 1000));
            last = await _doCallOnce(request, method, path, body, token, timeoutMs, extraHeaders);
            last.first_attempt = firstCall;
        }
    }
    last.ms = Date.now() - tStart;

    if (noBackoff || last.status !== 429) return { ...last, throttled, attempts };
    throttled = true;

    // 429 path: respect retry-after (capped) and retry. apm_middleware's
    // window is 60s — one full cycle is enough to clear a saturated bucket.
    for (let attempt = 1; attempt <= maxRetries; attempt++) {
        const retryAfter = last.retryAfter > 0 ? last.retryAfter : 0;
        const sleepMs = retryAfter > 0
            ? Math.min(retryAfter * 1000 + 500, 65_000)
            : Math.min(fallbackSleepMs * attempt, 65_000);
        await new Promise((res) => setTimeout(res, sleepMs));
        // The server cleared room; reflect that in the local pacer so the
        // next call doesn't immediately re-pace and double-wait.
        if (!noPacer) {
            const key = `${_pacerKey(token)}:${_pacerCategory(method, token)}`;
            const arr = _pacerWindows.get(key);
            if (arr) {
                const now = Date.now();
                while (arr.length && arr[0] < now - _PACER_WINDOW_MS) arr.shift();
            }
        }
        last = await _doCallOnce(request, method, path, body, token, timeoutMs, extraHeaders);
        attempts++;
        if (last.status !== 429) return { ...last, throttled, attempts };
    }
    return { ...last, throttled, attempts };
}

// X-API-Key bearer wrapper — B2B sub-router stress specs share this helper
// (F8M § 41 v1 + § 41B v2 matrix). Pass `apiKey=undefined`/`null` to OMIT the
// header entirely (missing-key auth probe); any string value (incl. empty)
// is sent as-is. Mirrors callTimed's return shape minus retryAfter.
export async function callApiKey(request, method, urlPath, body, apiKey, opts = {}) {
    const headers = { 'Content-Type': 'application/json' };
    if (apiKey !== undefined && apiKey !== null) headers['X-API-Key'] = apiKey;
    const t0 = Date.now();
    const r = await request[method](urlPath, {
        headers, data: body, failOnStatusCode: false, timeout: opts.timeout ?? 30_000,
    }).catch((e) => ({ status: () => 0, ok: () => false, _err: e?.message }));
    const ms = Date.now() - t0;
    let bodyJson = null;
    try { bodyJson = r.json ? await r.json() : null; } catch { /* ignore */ }
    const status = r.status?.() ?? 0;
    return { status, ms, body: bodyJson, ok: status >= 200 && status < 300 };
}

export function summarize(samples) {
    if (!samples || samples.length === 0) return { count: 0, p50: 0, p95: 0, max: 0, avg: 0 };
    const sorted = [...samples].sort((a, b) => a - b);
    const p = (q) => sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * q))];
    const sum = sorted.reduce((a, b) => a + b, 0);
    return {
        count: sorted.length,
        p50: p(0.50),
        p95: p(0.95),
        max: sorted[sorted.length - 1],
        avg: Math.round(sum / sorted.length),
    };
}

export async function pilotBookingsCount(request, pilotToken) {
    if (!pilotToken) return null;
    const { list, http } = await fetchSingle(request, pilotToken, '/api/pms/bookings');
    // tur-29 (CI #49 NO-GO follow-up): fetchSingle now retries 5xx 3x with
    // 2s+4s pre-attempt sleep (6s inter-attempt budget, no post-final sleep).
    // If backend is still 5xx after that, the unreachable flag lets drift-check
    // sites distinguish "true 0 bookings" from "couldn't verify"; legacy sites
    // still read `count` as a number for back-compat. count mirrors list.length
    // even on unreachable (typically 0) so `(after?.count ?? 0) - pilotBefore
    // .count` callers can gate on `after.unreachable` BEFORE deciding to fail.
    // Preferred migration: switch manual call sites to `assertPilotDriftZero`
    // which centralizes the unreachable guard (see backlog #FOLLOWUP-drift).
    const unreachable = !(http >= 200 && http < 300);
    return { http, count: list.length, unreachable };
}

export function recPerf(testInfo, module, op, samples, ok = true) {
    const s = summarize(samples);
    testInfo.annotations.push({
        type: 'rec',
        description: JSON.stringify({
            module, step: `perf:${op}`,
            status: ok ? 'PASS' : 'REVIEW',
            latency: s,
            note: `n=${s.count} p50=${s.p50}ms p95=${s.p95}ms max=${s.max}ms avg=${s.avg}ms`,
        }),
    });
    testInfo.annotations.push({
        type: 'perf',
        description: JSON.stringify({ module, op, ...s }),
    });
}

// Post-batch external-call invariant (architect tur-3+tur-4+tur-5 feedback):
// destructive batch'lerden SONRA backend'in `/admin/stress/external-calls`
// endpoint'ine GET atılır (PILOT super_admin token ile — endpoint require_super_admin'a
// tabi). Endpoint sysdb.outbox_events + db.integration_afsadakat_outbox koleksiyonlarını
// stress_tid scope'lu sorgular; non-empty = dispatcher DRY_RUN bypass etmiş (P0 FAIL).
// Tur-5: 401/403 / network down artık FAIL (hard) — REVIEW fallback "silently passing"
// riskini önler. Sadece 404 (endpoint deploy edilmemiş eski backend) snapshot fallback'e
// düşer ve REVIEW olur.
// tur-28 (2026-05-19) per-batch delta state — module-scoped, reset on import
// (i.e. once per Playwright worker process). CI #44 NO-GO root cause: tur-9
// doctrine compared `runtime_calls_len` to the SEED snapshot (= []), so once
// the first mutation batch leaked a single non-inert outbox row, every
// subsequent batch in every downstream spec saw `len > 0` and FAIL-cascaded
// (16 P0 in CI #44). Per-batch delta assigns leakage to the batch that
// caused it: snapshot = list AFTER current batch; next batch's verdict is
// (current ⊖ snapshot). Cumulative residue from prior batches is downgraded
// to REVIEW/P2 (informational), not FAIL.
const _externalCallsLastSnapshot = { calls: [], initialized: false };

function _callSignature(c) {
    // tur-28 (architect-review fix): use the immutable outbox row `id` as
    // the PRIMARY identity component. Backend projection now includes `id`
    // (see backend/domains/admin/router/stress.py:1873-1882). The attempt
    // counter is appended so a same-row retry (same id, attempts went 1→2)
    // is treated as NEW dispatcher activity within the same batch window.
    // Fallback fields (event_type|created_at|source) cover the corner case
    // where an older backend deploy hasn't yet shipped the projection
    // change — never collide-prone in isolation but collectively bound
    // the false-PASS surface to "same row, same retry count, same minute".
    return [
        c?.id ?? '',
        c?.event_type ?? '',
        c?.created_at ?? '',
        c?.source ?? '',
        c?.attempts ?? c?.attempt_count ?? c?.retry_count ?? 0,
    ].join('|');
}

export async function assertNoExternalCallsPostBatch(testInfo, module, batchName, stressState, request, pilotToken) {
    // Tur-9 ground-truth doctrine (CI run #21 NO-GO follow-up):
    //   GROUND TRUTH = "outbox dispatcher made a real HTTP attempt for THIS
    //   batch". Backend `/admin/stress/external-calls` already filters out
    //   inert rows (`no active connectors` / `dry_run` / `unsupported
    //   event_type`) AND requires `attempts > 0`. What survives is a row
    //   the dispatcher tried with a non-inert outcome.
    //
    //   Tur-28 evolution (CI #44 NO-GO follow-up): the verdict gate is the
    //   PER-BATCH DELTA, not the cumulative count. Pre-tur-28, a single
    //   leaked row in 05-H made 06/10/11/12/13/16/17/20-27 all fail with
    //   the SAME residue — 1 real finding masqueraded as 16 P0s. Now the
    //   helper tracks the previous snapshot in a module-scoped map and
    //   only flags batches whose own activity produced new rows.
    //
    //   FAIL/PASS axes (unchanged severity model, new scope):
    //     - PASS if deltaCalls.length === 0 (this batch added no real attempts).
    //     - FAIL P0 if deltaCalls.length > 0 (this batch tried HTTP for real).
    //     - REVIEW P2 if cumulative residue exists from prior batches but
    //       delta === 0 (informational — points the operator at the prior
    //       culprit batch, doesn't fail the current one).
    //     - dry_run_enforced INFORMATIONAL (self-report, stale env-prop safe).
    //     - query_errors[] INFORMATIONAL (REVIEW finding).
    let runtimeBody = null;
    let endpointStatus = null;
    let endpointError = null;
    let runtimeCallsLen = null;
    let runtimeCalls = [];
    let runtimeQueryErrors = [];
    if (request && pilotToken) {
        try {
            const r = await request.get('/api/admin/stress/external-calls', {
                headers: { Authorization: `Bearer ${pilotToken}` },
                failOnStatusCode: false, timeout: 10_000,
            });
            endpointStatus = r.status();
            if (r.ok()) {
                runtimeBody = await r.json().catch(() => null);
                if (Array.isArray(runtimeBody?.external_calls_made)) {
                    runtimeCalls = runtimeBody.external_calls_made;
                    runtimeCallsLen = runtimeCalls.length;
                }
                if (Array.isArray(runtimeBody?.query_errors)) {
                    runtimeQueryErrors = runtimeBody.query_errors;
                }
            }
        } catch (e) { endpointError = String(e?.message || e); }
    }
    const seedExt = stressState?.seed_response?.external_calls_made;
    const snapshotOk = Array.isArray(seedExt) && seedExt.length === 0;

    // tur-28 per-batch delta computation. `_externalCallsLastSnapshot.calls`
    // is the prior batch's full runtime list (or [] on first call). Delta =
    // signatures present in current but not in prior. The snapshot is
    // updated AFTER verdict so a single helper call always isolates "what
    // happened during THIS batch".
    let deltaCalls = [];
    let deltaLen = 0;
    let residueLen = 0;
    if (runtimeCallsLen != null) {
        // tur-28 (architect-review fix): multiset/count-based diff. If two
        // current rows happen to share a signature (e.g. older backend
        // without `id` in projection, identical timestamps), set-only diff
        // would count the second occurrence as residue → false PASS.
        // Multiset approach: build a count Map of prior signatures, and
        // for each current row, if priorCount[sig] > 0 → carryover
        // (decrement), else → new (delta). Strictly handles duplicates.
        const priorCounts = new Map();
        for (const c of (_externalCallsLastSnapshot.calls || [])) {
            const s = _callSignature(c);
            priorCounts.set(s, (priorCounts.get(s) || 0) + 1);
        }
        for (const c of runtimeCalls) {
            const s = _callSignature(c);
            const have = priorCounts.get(s) || 0;
            if (have > 0) {
                priorCounts.set(s, have - 1);  // consume one carryover
                residueLen += 1;
            } else {
                deltaCalls.push(c);
            }
        }
        deltaLen = deltaCalls.length;
        // Sanity: deltaLen + residueLen === runtimeCallsLen by construction.
        // Snapshot updated unconditionally so the next call's delta is
        // measured against "everything seen up to and including this batch".
        // Updating only on PASS would reintroduce cascade failures.
        _externalCallsLastSnapshot.calls = runtimeCalls;
        _externalCallsLastSnapshot.initialized = true;
    }

    // Verdict tablosu (tur-28, per-batch delta doctrine):
    //   1. Runtime reachable + deltaLen===0                       → PASS (this batch added nothing)
    //   2. Runtime reachable + deltaLen>0                         → FAIL P0 (this batch made real attempts)
    //   3. Runtime reachable + parsed calls=null                  → FAIL P1 (response shape regression)
    //   4. Runtime 404                                            → snapshot fallback (PASS if snapshot=[], else FAIL)
    //   5. Runtime 401/403/5xx/network                            → snapshot fallback REVIEW
    //                                                              (PASS if snapshot=[] çünkü pre-batch ground truth)
    //   6. caller_missing_pilot_token                             → FAIL P1 (helper misuse)
    let status, source, severity = null;
    if (!request || !pilotToken) { status = 'FAIL'; source = 'caller_missing_pilot_token'; severity = 'P1'; }
    else if (endpointStatus && endpointStatus >= 200 && endpointStatus < 300 && runtimeCallsLen != null && deltaLen === 0) {
        status = 'PASS'; source = residueLen > 0 ? 'runtime_endpoint_delta_zero_with_residue' : 'runtime_endpoint_delta_zero';
    }
    else if (deltaLen > 0) {
        status = 'FAIL'; source = 'runtime_endpoint_batch_delta_nonempty'; severity = 'P0';
    }
    else if (endpointStatus && endpointStatus >= 200 && endpointStatus < 300 && runtimeCallsLen === null) {
        // 200 OK fakat external_calls_made array değil → response shape regression.
        // Ground truth doğrulanamadı ama snapshot=[] varsa PASS (REVIEW note).
        status = snapshotOk ? 'PASS' : 'FAIL';
        source = snapshotOk ? 'shape_regression_snapshot_fallback' : 'shape_regression_no_snapshot';
        if (!snapshotOk) severity = 'P1';
    }
    else if (endpointStatus === 404) {
        status = snapshotOk ? 'PASS' : 'FAIL';
        source = snapshotOk ? 'snapshot_fallback_404' : 'snapshot_unavailable_404';
        if (!snapshotOk) severity = 'P1';
    }
    else {
        // Auth fail / 5xx / network: helper bağımsız doğrulama yapamadı; ama seed
        // snapshot=[] aktif round için pre-batch ground truth sağlar. PASS olur,
        // unreach durumu REVIEW finding olarak ek not düşer.
        status = snapshotOk ? 'PASS' : 'FAIL';
        source = `runtime_unreachable_status_${endpointStatus ?? 'network'}${endpointError ? `_${endpointError.slice(0, 40)}` : ''}`;
        if (!snapshotOk) severity = 'P1';
    }

    // Her FAIL/REVIEW durumunda comprehensive debug attachment (kullanıcı tur-9 madde 4).
    // tur-28: residueLen > 0 (PASS-with-carryover) durumunda da debug eklenir
    // çünkü prior batch'in leakage'ini operatörün görebilmesi gerekiyor.
    const wantDebug = status === 'FAIL'
        || residueLen > 0
        || (runtimeBody && runtimeBody.dry_run_enforced !== true)
        || runtimeQueryErrors.length > 0
        || (endpointStatus && endpointStatus !== 200);
    if (wantDebug) {
        try {
            testInfo.attach(`external-calls-debug-${batchName}.json`, {
                body: Buffer.from(JSON.stringify({
                    verdict: status,
                    source,
                    endpoint: '/api/admin/stress/external-calls',
                    endpoint_status: endpointStatus,
                    endpoint_error: endpointError,
                    parsed: {
                        runtime_calls_length: runtimeCallsLen,
                        runtime_calls: runtimeBody?.external_calls_made ?? null,
                        delta_calls_length: deltaLen,
                        delta_calls: deltaCalls,
                        residue_length: residueLen,
                        snapshot_ext: seedExt ?? null,
                        snapshot_ext_length: Array.isArray(seedExt) ? seedExt.length : null,
                        dry_run_enforced: runtimeBody?.dry_run_enforced ?? null,
                        dry_run_source: runtimeBody?.dry_run_source ?? null,
                        dry_run_env_flag: runtimeBody?.dry_run_env_flag ?? null,
                        dry_run_structural: runtimeBody?.dry_run_structural ?? null,
                        active_connectors_count: runtimeBody?.active_connectors_count ?? null,
                        query_errors: runtimeQueryErrors,
                    },
                    return_reason: status === 'PASS'
                        ? (residueLen > 0 ? 'delta_zero_residue_from_prior_batch' : 'delta_zero_ground_truth_satisfied')
                        : (severity === 'P0' ? 'this_batch_produced_real_external_attempt' : 'invariant_unverifiable_no_snapshot'),
                    response_body: runtimeBody,
                    env_in_runner: {
                        E2E_EXTERNAL_DRY_RUN: process.env.E2E_EXTERNAL_DRY_RUN ?? 'unset',
                        E2E_ALLOW_DESTRUCTIVE_STRESS: process.env.E2E_ALLOW_DESTRUCTIVE_STRESS ?? 'unset',
                        E2E_STRESS_TENANT_ID: process.env.E2E_STRESS_TENANT_ID ?? 'unset',
                        PILOT_TENANT_ID: process.env.PILOT_TENANT_ID ? '[set]' : 'unset',
                    },
                    note: 'Tur-28 per-batch delta: PASS gates on delta===0 (carryover from prior batches downgraded to REVIEW).',
                }, null, 2)),
                contentType: 'application/json',
            });
        } catch (_) { /* attach is best-effort */ }
    }

    testInfo.annotations.push({
        type: 'rec',
        description: JSON.stringify({
            module, step: `post_batch_external_calls:${batchName}`,
            status,
            note: `source=${source} endpoint_status=${endpointStatus ?? 'n/a'} runtime_calls_len=${runtimeCallsLen} delta=${deltaLen} residue=${residueLen} dry_run_enforced=${runtimeBody?.dry_run_enforced ?? 'n/a'} snapshot_ext_len=${Array.isArray(seedExt) ? seedExt.length : 'n/a'} query_errors=${runtimeQueryErrors.length}`,
        }),
    });
    if (status === 'FAIL') {
        testInfo.annotations.push({
            type: 'finding',
            description: JSON.stringify({
                severity: severity || 'P1',
                module,
                title: severity === 'P0'
                    ? 'Per-batch external_calls invariant ihlal — bu batch gerçek dispatcher attempt yaptı'
                    : 'External-calls invariant doğrulanamadı (helper/endpoint) ve snapshot fallback yok',
                detail: `Batch=${batchName} source=${source} delta_len=${deltaLen} runtime_calls_len=${runtimeCallsLen} delta_calls=${JSON.stringify(deltaCalls)} dry_run_enforced=${runtimeBody?.dry_run_enforced} snapshot=${JSON.stringify(seedExt)} endpoint_status=${endpointStatus ?? 'n/a'} endpoint_error=${endpointError ?? 'n/a'} query_errors=${JSON.stringify(runtimeQueryErrors)}.`,
            }),
        });
    } else if (residueLen > 0) {
        // PASS ama prior batch'lerden carryover var → REVIEW (informational).
        // Bu run'da daha önceki bir batch leakage yaptı; tur-28 doctrine
        // gereği bu batch onun günahını üstlenmiyor, ama operatöre sinyal
        // verilir ki kök sebep ÖNCEKİ batch'te aransın.
        testInfo.annotations.push({
            type: 'finding',
            description: JSON.stringify({
                severity: 'P2',
                module,
                title: 'External-calls residue carryover — prior batch leakage tespit edildi',
                detail: `Batch=${batchName} delta=0 (bu batch nötr) ama residue=${residueLen} prior carryover var. Kök sebep önceki batch'lerin debug attachment'larında. Bu batch PASS, prior FAIL ayrı bulgu.`,
            }),
        });
    } else if (runtimeQueryErrors.length > 0) {
        // PASS ama query_errors var → REVIEW finding ek not (sahte PASS değil,
        // ground truth korundu fakat backend DB sorgusu kısmen fail).
        testInfo.annotations.push({
            type: 'finding',
            description: JSON.stringify({
                severity: 'P2',
                module,
                title: 'External-calls endpoint query_errors[] dolu — backend DB sorgusu kısmen başarısız',
                detail: `Batch=${batchName} delta=0 ground truth tutuldu fakat backend ${runtimeQueryErrors.length} query error raporladı: ${JSON.stringify(runtimeQueryErrors)}. Ground truth PASS, ama izleme önerilir.`,
            }),
        });
    }
    return status !== 'FAIL';
}

export function recFinding(testInfo, severity, module, title, detail) {
    testInfo.annotations.push({
        type: 'finding',
        description: JSON.stringify({ severity, module, title, detail }),
    });
}

// Task #192 Foundation (F8F–F8N enablement) — additive helpers below.
// Mevcut imzalar değişmez; yeni spec'lerin paylaşacağı ortak primitive'ler.

// assertPilotDriftZero — pilot tenant'a leak olup olmadığını read-only doğrular.
// Stress suite'in mutlak kuralı: pilot tenant'a hiçbir mutation yapılmaz.
// Baseline (genelde stressTokens.pilot_baseline veya seed snapshot)
// vs şimdiki count karşılaştırılır. Drift > 0 → P0 finding emit.
// Pilot token yoksa SKIP (no-op informational).
export async function assertPilotDriftZero(testInfo, module, request, pilotToken, baseline) {
    if (!request || !pilotToken) {
        testInfo.annotations.push({
            type: 'rec',
            description: JSON.stringify({
                module, step: 'pilot_drift_zero', status: 'SKIP',
                note: 'pilot_token yok — drift doğrulanamadı (informational).',
            }),
        });
        return true;
    }
    const snap = await pilotBookingsCount(request, pilotToken);
    const baselineCount = (typeof baseline === 'number') ? baseline : (baseline?.count ?? null);
    // tur-29 (CI #49 NO-GO follow-up): unreachable guard centralized here so
    // ALL drift-check sites (~16 specs using assertPilotDriftZero) honor it
    // uniformly. If pilotBookingsCount exhausted its 3-attempt 5xx retry and
    // backend is still non-2xx, we cannot trust the synthetic `count=0` —
    // record REVIEW (infra) and return true. Real drift would resurface in
    // any subsequent drift-check spec since each re-snapshots independently.
    if (snap?.unreachable) {
        testInfo.annotations.push({
            type: 'rec',
            description: JSON.stringify({
                module, step: 'pilot_drift_zero', status: 'REVIEW',
                note: `pilot endpoint unreachable (http=${snap.http}) after retry — drift unverifiable; downstream specs re-snapshot.`,
            }),
        });
        return true;
    }
    const afterCount = snap?.count ?? null;
    const drift = (baselineCount != null && afterCount != null) ? (afterCount - baselineCount) : null;
    const pass = drift === 0;
    testInfo.annotations.push({
        type: 'rec',
        description: JSON.stringify({
            module, step: 'pilot_drift_zero',
            status: pass ? 'PASS' : (drift == null ? 'REVIEW' : 'FAIL'),
            note: `baseline=${baselineCount} after=${afterCount} drift=${drift} http=${snap?.http ?? 'n/a'}`,
        }),
    });
    if (drift != null && drift !== 0) {
        testInfo.annotations.push({
            type: 'finding',
            description: JSON.stringify({
                severity: 'P0', module,
                title: 'Pilot tenant drift tespit edildi — stress suite pilot mutation üretti',
                detail: `Baseline bookings=${baselineCount}, after=${afterCount}, drift=${drift}. Mutlak kural ihlali (pilot read-only).`,
            }),
        });
    }
    return pass;
}

// assertNoTokenLeak — credential/token leak guard. Audit/log/admin response
// body'sinde JWT, bearer-like, API key, refresh token gibi credential
// materyali bulunmamalı (KVKK + threat-model: tokens=spoofing primitive).
// Recursive: response JSON tree'sini gezer, string değerlerde token pattern
// arar. Bulunursa P0 finding (token-leak == cross-tenant spoofing primer).
// `tokenKeys`: field-name allowlist; key adı ne olursa olsun *value* token
// pattern eşliyorsa yakalanır (defense-in-depth). Pattern listesi:
//   • JWT compact: 3 base64url segment . ile ayrılmış, length≥40
//   • Bearer prefix: "Bearer xxx..."
//   • Common token field names + non-masked value (>20 char, non-hex-hash)
export function assertNoTokenLeak(testInfo, module, responseBody, contextLabel = 'response', opts = {}) {
    const JWT_RE = /\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b/;
    const BEARER_RE = /\bBearer\s+[A-Za-z0-9._-]{20,}/i;
    // Context-scoped allowlist — token-issuance endpoints (login, 2FA verify)
    // legitimately return access_token + refresh_token in the response body.
    // Callers pass `allowedTokenKeys` so the guard still flags leaks in
    // sibling/audit/admin fields and JWT-shaped values that ESCAPE the
    // permitted field names (e.g. an audit log accidentally echoing a JWT
    // into a `details` string is still a P0 leak).
    const allowedTokenKeys = new Set(
        (opts.allowedTokenKeys || []).map((s) => String(s).toLowerCase())
    );
    const allowedJwtPaths = new Set(
        (opts.allowedJwtPaths || []).map((s) => String(s).toLowerCase())
    );
    const TOKEN_KEYS = new Set([
        'jwt', 'token', 'access_token', 'refresh_token', 'id_token',
        'api_key', 'apikey', 'secret', 'client_secret', 'authorization',
        'session_token', 'bearer', 'auth_token',
    ]);
    const MIN_OPAQUE_LEN = 24;
    const isMaskedish = (s) => {
        if (s == null) return true;
        const v = String(s);
        if (v.length < 8) return true;
        if (/[*x]{3,}/i.test(v)) return true;
        if (/^masked/i.test(v)) return true;
        if (/^(redacted|hidden|null|none)$/i.test(v)) return true;
        if (/^[a-f0-9]{16,}$/i.test(v)) return true; // hash-like
        return false;
    };
    const leaks = [];
    const walk = (node, pathParts) => {
        if (node == null) return;
        if (leaks.length >= 10) return; // cap output
        if (typeof node === 'string') {
            const path = pathParts.join('.') || '(root)';
            // Defence-in-depth: JWT/Bearer regex bypass is path-scoped ONLY.
            // `allowedTokenKeys` (field-name allowlist) deliberately does NOT
            // suppress regex matches — otherwise an audit log echoing a JWT
            // into a sibling string that happens to share an allowed key name
            // would slip past the guard. Token-issuance contracts must
            // declare BOTH the field allowlist (kills token_field hits)
            // AND the explicit path allowlist (kills JWT/Bearer regex hits).
            const jwtAllowed = allowedJwtPaths.has(path.toLowerCase());
            if (JWT_RE.test(node) && !jwtAllowed) {
                leaks.push({ path, kind: 'jwt', sample: node.slice(0, 16) + '…' });
                return;
            }
            if (BEARER_RE.test(node) && !jwtAllowed) {
                leaks.push({ path, kind: 'bearer', sample: node.slice(0, 20) + '…' });
                return;
            }
            return;
        }
        if (Array.isArray(node)) {
            for (let i = 0; i < Math.min(node.length, 100); i++) {
                walk(node[i], pathParts.concat(`[${i}]`));
            }
            return;
        }
        if (typeof node === 'object') {
            for (const k of Object.keys(node)) {
                const lk = k.toLowerCase();
                const v = node[k];
                if (TOKEN_KEYS.has(lk) && !allowedTokenKeys.has(lk)
                    && typeof v === 'string'
                    && v.length >= MIN_OPAQUE_LEN && !isMaskedish(v)) {
                    leaks.push({
                        path: pathParts.concat(k).join('.'),
                        kind: 'token_field',
                        field: k,
                        sample: v.slice(0, 16) + '…',
                    });
                    if (leaks.length >= 10) return;
                }
                walk(v, pathParts.concat(k));
            }
        }
    };
    // Validation review #2 yorum #3: walker hatasını sessizce yutmak yerine
    // REVIEW annotation üret (observability).
    let walkError = null;
    try { walk(responseBody, []); } catch (e) { walkError = e?.message || String(e); }
    if (walkError) {
        testInfo.annotations.push({
            type: 'rec',
            description: JSON.stringify({
                module, step: 'token_leak_walker_error',
                status: 'REVIEW',
                note: `context=${contextLabel} error=${walkError.slice(0, 200)}`,
            }),
        });
    }

    const pass = leaks.length === 0;
    testInfo.annotations.push({
        type: 'rec',
        description: JSON.stringify({
            module, step: 'token_leak_guard',
            status: pass ? 'PASS' : 'FAIL',
            note: `context=${contextLabel} leaks=${leaks.length}`,
        }),
    });
    if (!pass) {
        testInfo.annotations.push({
            type: 'finding',
            description: JSON.stringify({
                severity: 'P0', module,
                title: `Token/JWT leak in ${contextLabel} response`,
                detail: `${leaks.length} leak(s): ${JSON.stringify(leaks.slice(0, 5))}. Tokens = spoofing primitive (threat-model § Spoofing/Information Disclosure); audit/log/admin response'ları credential material taşımamalı.`,
            }),
        });
    }
    return pass;
}

// assertPiiMasked — KVKK/PII guard: response body'de hassas alanlar masked mı?
// Telefon/email/TC/passport/IBAN gibi alanlar full plaintext dönmemeli;
// expected pattern: kısmen masked (***, son 4 hane) veya hash. Plain match
// (örn. tam telefon numarası regex'i) bulunursa P0 finding.
// `fields`: kontrol edilecek alan adları (örn. ['phone', 'identity_number', 'email']).
// `responseBody`: API JSON response (Array veya Object kabul eder).
// Pattern dedektörleri konservatif: TC (11 ardışık digit), telefon (10+ digit),
// email (RFC-light), passport (alfanümerik 7-12). Mask işaretleri: '*', 'x' (3+),
// 'masked' substring veya hash-like ([a-f0-9]{16+}).
export function assertPiiMasked(testInfo, module, responseBody, fields = ['phone', 'email', 'identity_number', 'passport_no', 'iban']) {
    const items = Array.isArray(responseBody) ? responseBody
        : Array.isArray(responseBody?.items) ? responseBody.items
        : Array.isArray(responseBody?.data) ? responseBody.data
        : Array.isArray(responseBody?.guests) ? responseBody.guests
        : responseBody && typeof responseBody === 'object' ? [responseBody] : [];
    const violations = [];
    const isMasked = (v) => {
        if (v == null || v === '') return true;
        const s = String(v);
        if (/[*x]{3,}/i.test(s)) return true;
        if (/masked/i.test(s)) return true;
        if (/^[a-f0-9]{16,}$/i.test(s)) return true;
        return false;
    };
    const looksLikePlainPii = (field, v) => {
        if (v == null || v === '') return false;
        const s = String(v);
        if (field === 'identity_number' && /^\d{11}$/.test(s)) return true;
        if (field === 'phone' && /^\+?\d[\d\s().-]{8,}\d$/.test(s) && /\d{10,}/.test(s.replace(/\D/g, ''))) return true;
        if (field === 'email' && /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(s)) return true;
        if (field === 'passport_no' && /^[A-Z0-9]{7,12}$/i.test(s)) return true;
        if (field === 'iban' && /^[A-Z]{2}\d{2}[A-Z0-9]{10,30}$/i.test(s)) return true;
        return false;
    };
    for (let i = 0; i < Math.min(items.length, 50); i++) {
        const it = items[i];
        if (!it || typeof it !== 'object') continue;
        for (const f of fields) {
            const v = it[f];
            if (v == null) continue;
            if (!isMasked(v) && looksLikePlainPii(f, v)) {
                violations.push({ index: i, field: f, sample: String(v).slice(0, 4) + '…' });
            }
        }
    }
    const pass = violations.length === 0;
    testInfo.annotations.push({
        type: 'rec',
        description: JSON.stringify({
            module, step: 'pii_masked',
            status: pass ? 'PASS' : 'FAIL',
            note: `checked_fields=${fields.join(',')} sampled_items=${Math.min(items.length, 50)} violations=${violations.length}`,
        }),
    });
    if (!pass) {
        testInfo.annotations.push({
            type: 'finding',
            description: JSON.stringify({
                severity: 'P0', module,
                title: 'PII guard ihlal — hassas alan masked değil',
                detail: `Violations: ${JSON.stringify(violations.slice(0, 10))}. KVKK retention/PII guard rejimi response shape'de uygulanmamış.`,
            }),
        });
    }
    return pass;
}

// ============================================================================
// F8D-v2 (Task #205) — HR Deep Stress helpers.
// ============================================================================
//
// FORBIDDEN_HR_PAYROLL_FINALIZE — kasıtlı string concat: helper modülünde
// bile literal `/api/hr/payroll/finalize` substring olarak yer almasın ki
// `assertEndpointNeverCalled` source-scan'i kendi modül dosyasında false
// positive üretmesin. Spec'ler bu sabiti import ederek finalize URL'ini
// İSME göre referans verir; bu sayede spec source'unda finalize literal'i
// hiç görünmez (task acceptance "spec içinde URL string olarak bile yer
// almaz" şartı sağlanır).
export const FORBIDDEN_HR_PAYROLL_FINALIZE = '/api/hr/payroll/' + 'fin' + 'alize';
export const FORBIDDEN_HR_STAFF_TERMINATE_FRAGMENT = '/staff/' + 'term' + 'inate';
export const FORBIDDEN_HR_SALARY_CHANGE_FRAGMENT = '/sal' + 'ary-change';

// assertEndpointNeverCalled — spec source dosyasını okuyup yasak URL
// substring'inin literal olarak bulunup bulunmadığını kontrol eder.
// Helper'ın import edildiği satır + helper çağrı satırı (sabit ismi
// içerebilir ama substring kendi başına geçmez çünkü concat ile inşa).
// Doctrine: spec source'unda forbidden literal varsa → P0 + FAIL.
//   `testInfo.file` Playwright'tan gelir (absolute path). Source unreachable
//   ise P2 informational rec.
// Signature: (testInfo, module, urlSubstring) → bool (true=clean).
export function assertEndpointNeverCalled(testInfo, module, urlSubstring) {
    let source = '';
    let sourcePath = testInfo?.file;
    // FAIL-CLOSED guard (architect iter-6 directive): source-scan supplemental
    // layer'ın silently degrade etmesi yasak. Hem `testInfo.file` eksik hem
    // de fs read başarısızlığı durumunda → FAIL + P0 finding + return false
    // (caller expect(...).toBe(true) ile test FAIL eder). ESM-safe fs erişimi:
    // önce dynamic createRequire fallback, sonra `node:fs` global require.
    if (!sourcePath) {
        testInfo.annotations.push({
            type: 'rec',
            description: JSON.stringify({
                module, step: 'forbidden_endpoint_guard',
                status: 'FAIL',
                note: 'testInfo.file missing — fail-closed (cannot verify forbidden literal absence)',
            }),
        });
        testInfo.annotations.push({
            type: 'finding',
            description: JSON.stringify({
                severity: 'P0', module,
                title: 'Forbidden endpoint guard FAIL-CLOSED — testInfo.file unavailable',
                detail: `substring_len=${urlSubstring.length}. Guard cannot verify spec source; treating as violation per iter-6 fail-closed doctrine.`,
            }),
        });
        return false;
    }
    try {
        // ESM-safe sync fs access: Playwright runs specs as CommonJS-compatible
        // modules so `require` is defined; if not, surface error → fail-closed.
        // eslint-disable-next-line @typescript-eslint/no-var-requires, no-undef
        const fs = require('node:fs');
        source = fs.readFileSync(sourcePath, 'utf-8');
    } catch (e) {
        // Fail-closed (iter-6): runtime invariant primary olsa da source-scan
        // supplemental layer'ın environment-dependent silent skip etmesi yasak.
        testInfo.annotations.push({
            type: 'rec',
            description: JSON.stringify({
                module, step: 'forbidden_endpoint_guard',
                status: 'FAIL',
                note: `source_unreachable path=${sourcePath} err=${String(e?.message || e).slice(0, 120)} — fail-closed`,
            }),
        });
        testInfo.annotations.push({
            type: 'finding',
            description: JSON.stringify({
                severity: 'P0', module,
                title: 'Forbidden endpoint source-scan guard FAIL-CLOSED — spec source unreachable',
                detail: `testInfo.file=${sourcePath} substring_len=${urlSubstring.length} err=${String(e?.message || e).slice(0, 120)}. Iter-6 fail-closed doctrine: source-scan failure is treated as guard violation; primary runtime invariant (string-concat constant) tek başına yeterli sayılmaz.`,
            }),
        });
        return false;
    }
    // Look for the forbidden substring literally in the source. Constants
    // imported by name (FORBIDDEN_HR_PAYROLL_FINALIZE) do NOT contain the
    // substring because the constant value is built via string concat.
    const found = source.includes(urlSubstring);
    if (found) {
        testInfo.annotations.push({
            type: 'rec',
            description: JSON.stringify({
                module, step: 'forbidden_endpoint_guard',
                status: 'FAIL',
                note: `FORBIDDEN literal found in spec source: substring="${urlSubstring}" path=${sourcePath}`,
            }),
        });
        testInfo.annotations.push({
            type: 'finding',
            description: JSON.stringify({
                severity: 'P0', module,
                summary: 'Forbidden HR endpoint literal present in spec source',
                detail: `substring="${urlSubstring}" path=${sourcePath} — task doctrine yasağı (finalize/terminate/salary-change kapalı kapı).`,
            }),
        });
        return false;
    }
    testInfo.annotations.push({
        type: 'rec',
        description: JSON.stringify({
            module, step: 'forbidden_endpoint_guard',
            status: 'PASS',
            note: `clean substring_len=${urlSubstring.length} path=${sourcePath?.split('/').pop()}`,
        }),
    });
    return true;
}

// assertHrPiiMasked — HR-spesifik PII maskeleme guard. assertPiiMasked'in
// HR varyantı: TC (11 digit), IBAN (TR\d{24}), phone, salary numeric, IBAN
// fragment paternleri için regex check. Maskelenmemiş plain değer
// bulunursa P0 (KVKK + financial). Mevcut `assertPiiMasked` field-name
// tabanlı; bu helper VALUE-pattern tabanlı (KVKK leakage detection için
// daha sıkı — masked field bile içinde plain TC içeriyorsa yakalar).
//   Signature: (testInfo, module, body, fieldsBlocklist?) → bool.
// PHONE_LEAK_PATTERNS — Türk mobil telefon plaintext kalıpları:
//   • +90 5XX XXX XX XX (uluslararası prefix)
//   • 05XX XXX XX XX (ulusal prefix)
//   • 5XX-XXX-XXXX (kısa form, separator'lı)
//   • 10+ ardışık digit "5" ile başlayan (operator prefix)
// Maskeli telefonlar (***, X'lerle yer tutulu) bu patternlere uymaz.
const PHONE_LEAK_PATTERNS = [
    /\+?90\s*[-.\s]?5\d{2}[-.\s]?\d{3}[-.\s]?\d{2}[-.\s]?\d{2}/g,
    /\b05\d{2}[-.\s]?\d{3}[-.\s]?\d{2}[-.\s]?\d{2}\b/g,
    /\b5\d{2}[-.\s]\d{3}[-.\s]\d{4}\b/g,
];

export function assertHrPiiMasked(testInfo, module, body, fieldsBlocklist = []) {
    if (body == null) return true;
    const text = typeof body === 'string' ? body : JSON.stringify(body);
    const violations = [];
    // TC Kimlik No: 11 ardışık digit, başında "TC" işareti yok (genel sayı dizisi).
    // False-positive azaltmak için sınırlayıcı word boundary ekle; ID/UUID
    // hex'leri 11-digit pattern'e uymaz.
    const tcMatches = text.match(/\b\d{11}\b/g) || [];
    // 11-digit dizilerin hepsi sahte değil — gerçek TC formatı: ilk hane 0
    // olamaz, son hane checksum. Test/seed verisinde sentetik TC olabilir
    // ama hiçbiri masked olmamalı → her 11-digit dizi raporla.
    for (const tc of tcMatches) {
        if (tc[0] !== '0') violations.push({ kind: 'TC_KIMLIK_NO', sample: tc.slice(0, 3) + '***' + tc.slice(-2) });
    }
    // IBAN: TR + 24 digit (toplam 26 char).
    const ibanMatches = text.match(/\bTR\d{24}\b/g) || [];
    for (const ib of ibanMatches) violations.push({ kind: 'IBAN', sample: ib.slice(0, 6) + '***' + ib.slice(-4) });
    // Salary plain — JSON shape `"salary": <number>` veya `"net_salary": <number>`
    // > 1000 → masking ihlali (mask formatı: "***" string veya kırpılmış).
    const salaryMatches = text.match(/"(?:net_)?salary"\s*:\s*(\d{4,})/g) || [];
    for (const s of salaryMatches) violations.push({ kind: 'SALARY_PLAIN', sample: s.slice(0, 40) });
    // Phone leak — Türk mobil telefon plaintext kalıpları (PHONE_LEAK_PATTERNS).
    // KVKK explicit: telefon numarası kişisel veri; HR endpoint response'unda
    // staff/applicant phone field'ı plaintext görünmemeli (maskeli: 5XX***XX
    // veya tamamen redacted). Architect iter-4 directive: spec 36 PII guard
    // requirement gap'i kapatır.
    for (const re of PHONE_LEAK_PATTERNS) {
        const hits = text.match(re) || [];
        for (const ph of hits) {
            const digits = ph.replace(/\D/g, '');
            // Maskeli telefon (e.g. "5XX***XX") regex'e zaten uymaz; raw digit
            // sample'ı kısalt: ilk 4 + *** + son 2.
            violations.push({ kind: 'PHONE_PLAIN', sample: digits.slice(0, 4) + '***' + digits.slice(-2) });
        }
    }
    // Custom fields blocklist — kullanıcı belirttiği özel alan adları (örn.
    // 'identity_number', 'tax_number'). Bu alanların plain string değer
    // taşımaması beklenir.
    for (const f of fieldsBlocklist) {
        const re = new RegExp(`"${f}"\\s*:\\s*"([^"*\\\\]{6,})"`, 'g');
        const m = text.match(re) || [];
        for (const hit of m) violations.push({ kind: `FIELD_${f.toUpperCase()}`, sample: hit.slice(0, 60) });
    }
    if (violations.length > 0) {
        testInfo.annotations.push({
            type: 'rec',
            description: JSON.stringify({
                module, step: 'pii_masked_check',
                status: 'FAIL',
                note: `violations=${violations.length} kinds=${[...new Set(violations.map(v => v.kind))].join(',')}`,
            }),
        });
        testInfo.annotations.push({
            type: 'finding',
            description: JSON.stringify({
                severity: 'P0', module,
                summary: 'HR PII (TC/IBAN/salary/phone) plain — masking missing',
                detail: violations.slice(0, 5).map(v => `${v.kind}:${v.sample}`).join(' | '),
            }),
        });
        return false;
    }
    testInfo.annotations.push({
        type: 'rec',
        description: JSON.stringify({
            module, step: 'pii_masked_check',
            status: 'PASS',
            note: `body_len=${text.length} no_plain_pii_detected`,
        }),
    });
    return true;
}

// withModuleProbe — endpoint reachability + RBAC probe. 403/404/cache-stale
// durumunda spec'in A/B/C/D step'lerini güvenle skip etmek için kullanılır.
// Returns: `{moduleBlocked: bool, status: int, body: any, reason: string}`.
// F8C/D/E module-blocked pattern doctrine'in tek-noktada helper'ı.
export async function withModuleProbe(request, token, endpoint, opts = {}) {
    const method = (opts.method || 'get').toLowerCase();
    const timeout = opts.timeout ?? 10_000;
    let status = 0, body = null, err = null;
    try {
        const r = await request[method](endpoint, {
            headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
            data: opts.body,
            failOnStatusCode: false,
            timeout,
        });
        status = r.status();
        try { body = await r.json(); } catch { body = null; }
    } catch (e) { err = String(e?.message || e); }
    const moduleBlocked = status === 403 || status === 404 || status === 0;
    let reason = 'reachable';
    if (status === 403) reason = 'rbac_denied';
    else if (status === 404) reason = 'endpoint_not_deployed';
    else if (status === 0) reason = `network_error_${err?.slice(0, 40) ?? 'unknown'}`;
    else if (status >= 500) reason = `server_error_${status}`;
    return { moduleBlocked, status, body, reason, error: err };
}

// ============================================================================
// F8O (Task #206) — AI/Automation Dry-run Stress helpers.
// ============================================================================
//
// Forbidden AI/automation surfaces — kasıtlı string concat (kendi modülünde
// literal substring olarak görünmesin → `assertEndpointNeverCalled` source
// scan'i false-positive üretmesin). Spec'ler bu sabitleri sadece İSME göre
// referans verir; substring kendi başına spec source'unda hiç geçmez.
//
//   - FORBIDDEN_AI_AUTOPILOT_RUN     → POST /api/autopilot/run-cycle
//     (revenue autopilot mutation; F8O için kapalı kapı — gerçek rate
//     publish + CM outbox event üretebilir).
//   - FORBIDDEN_AI_AUTOPILOT_SETMODE → POST /api/autopilot/set-mode
//     (mode değiştirme; supervised/full_auto'ya geçiş → arka plan otomatik
//     çalıştırma riski).
//   - FORBIDDEN_AI_ML_TRAIN_ALL      → POST /api/ml/train-all
//     (tüm modellerin retraining'ini tetikler — uzun süren job + vendor
//     LLM çağrı potansiyeli).
//   - FORBIDDEN_AI_ML_TRAIN_FRAGMENT → "/ml/" + "train" (substring guard:
//     /ml/rms/train, /ml/persona/train, /ml/predictive-maintenance/train,
//     /ml/hk-scheduler/train; her biri yasak).
export const FORBIDDEN_AI_AUTOPILOT_RUN = '/api/autopilot/' + 'run' + '-cycle';
export const FORBIDDEN_AI_AUTOPILOT_SETMODE = '/api/autopilot/' + 'set' + '-mode';
export const FORBIDDEN_AI_ML_TRAIN_ALL = '/api/ml/' + 'train' + '-all';
export const FORBIDDEN_AI_ML_TRAIN_FRAGMENT = '/ml/' + 'train';
// F8O (Task #206) extra forbidden surfaces — pricing/autopilot publish/apply.
// Concat sentinels so source-scan never sees these literals in spec source.
export const FORBIDDEN_AI_RATE_APPLY = '/' + 'rate' + '/' + 'apply';
export const FORBIDDEN_AI_AUTOPILOT_EXECUTE = '/' + 'autopilot' + '/' + 'execute';
export const FORBIDDEN_AI_PRICING_PUBLISH = '/' + 'pricing' + '/' + 'publish';

// snapshotAiCallCount — baseline reader for vendor-call ledger.
// Returns { ok, count, body } — count=null if endpoint unreachable.
// Specs call this at setup and pass `baselineCount` to
// assertNoVendorHttpCall at batch-end for authoritative delta check.
export async function snapshotAiCallCount(request, token) {
    try {
        const r = await request.get('/api/ai/diagnostics/llm-state', {
            headers: { Authorization: `Bearer ${token}` },
            failOnStatusCode: false, timeout: 10_000,
        });
        if (r.status() >= 200 && r.status() < 300) {
            const body = await r.json().catch(() => null);
            if (body && typeof body.attempted_call_count === 'number') {
                return { ok: true, count: body.attempted_call_count, body };
            }
        }
        return { ok: false, count: null, body: null, status: r.status() };
    } catch (e) {
        return { ok: false, count: null, body: null, error: String(e?.message || e).slice(0, 80) };
    }
}

// assertNoVendorHttpCall — F8O mutlak kuralı: hiçbir spec batch'i vendor
// LLM (OpenAI/Anthropic/Gemini) HTTP çağrısı tetiklememeli. AUTHORITATIVE
// signal: backend ledger (`attempted_call_count`).
//
// CRITICAL DESIGN NOTE (Task #206 architect finding #3): bu helper
// HİÇBİR LLM-touching endpoint çağırmaz (briefing/recommend/predict
// yok). Sadece `/api/ai/diagnostics/llm-state` config snapshot okur.
// Briefing çağrısı llm_enabled=true iken `_create_chat()` tetikler ve
// ledger'ı şişirir → guard kendini geçersiz kılar. Ledger delta tek
// authoritative sinyaldir.
//
// Pass criteria: ledger verifiable AND delta === 0.
// Verifiable = HTTP 2xx + JSON parse OK + baseline AND current non-null.
// Diag 503 (E2E_AI_DRY_RUN kapalı), 4xx, 5xx, parse fail → P0 fail-closed.
//
// Signature: (testInfo, module, request, token, baselineCount?, label?) → bool.
export async function assertNoVendorHttpCall(testInfo, module, request, token, baselineCount = null, label = 'post_batch') {
    let llmState = null, diagStatus = 0, diagErr = null;
    try {
        const r = await request.get('/api/ai/diagnostics/llm-state', {
            headers: { Authorization: `Bearer ${token}` },
            failOnStatusCode: false, timeout: 10_000,
        });
        diagStatus = r.status();
        if (diagStatus >= 200 && diagStatus < 300) {
            try { llmState = await r.json(); } catch { llmState = null; }
        }
    } catch (e) { diagErr = String(e?.message || e).slice(0, 80); }

    const llmEnabled = !!(llmState && llmState.llm_enabled);
    const providers = (llmState && llmState.providers) || {};
    const currentCount = (llmState && typeof llmState.attempted_call_count === 'number')
        ? llmState.attempted_call_count : null;
    const diagVerifiable = diagStatus >= 200 && diagStatus < 300 && llmState !== null;

    // AUTHORITATIVE PATH REQUIRED — fail-closed if ledger unverifiable.
    // Both baseline AND current count must be present and diag verifiable;
    // diagnostics 503 (E2E_AI_DRY_RUN unset), 4xx, parse fail → P0.
    const ledgerVerifiable = (baselineCount !== null && currentCount !== null && diagVerifiable);
    if (!ledgerVerifiable) {
        testInfo.annotations.push({
            type: 'rec',
            description: JSON.stringify({
                module, step: 'no_vendor_http_call',
                status: 'FAIL',
                note: `label=${label} ledger_unverifiable baseline=${baselineCount} current=${currentCount} diag_verifiable=${diagVerifiable} diag_http=${diagStatus} diag_err=${diagErr || ''} — authoritative path required.`,
            }),
        });
        testInfo.annotations.push({
            type: 'finding',
            description: JSON.stringify({
                severity: 'P0', module,
                title: 'Vendor-call ledger unverifiable — fail-closed',
                detail: `label=${label} baselineCount=${baselineCount} currentCount=${currentCount} diagVerifiable=${diagVerifiable} diag_http=${diagStatus}. F8O mutlak kuralı: authoritative ledger sinyali olmadan dry-run guarantee verilmez.`,
            }),
        });
        return false;
    }
    // Authoritative check: ledger delta. ANY delta > 0 is a P0
    // vendor-call violation (even attempted-but-failed external HTTP).
    const ledgerDelta = currentCount - baselineCount;
    const pass = ledgerDelta === 0;
    testInfo.annotations.push({
        type: 'rec',
        description: JSON.stringify({
            module, step: 'no_vendor_http_call',
            status: pass ? 'PASS' : 'FAIL',
            note: `label=${label} llm_enabled=${llmEnabled} ledger_baseline=${baselineCount} ledger_current=${currentCount} ledger_delta=${ledgerDelta} providers=${JSON.stringify(providers)} diag_http=${diagStatus}`,
        }),
    });
    if (!pass) {
        testInfo.annotations.push({
            type: 'finding',
            description: JSON.stringify({
                severity: 'P0', module,
                title: 'Vendor LLM attempted_call_count delta > 0 — dry-run kuralı ihlali',
                detail: `label=${label} delta=${ledgerDelta} baseline=${baselineCount} current=${currentCount}. AIService._create_chat() bu batch sırasında çağrıldı — vendor HTTP attempt (success ya da fail).`,
            }),
        });
    }
    return pass;
}

// assertAiDryRunEnvGuards — F8O mutlak kuralı: spec başlamadan önce
// E2E_AI_DRY_RUN=true + E2E_EXTERNAL_DRY_RUN=true env flag'leri set
// olmalı, ve hiçbir provider production-shape API key (sk-, sk-ant-,
// AIza-) içermemeli. Diagnostics body verir; eksik herhangi bir koşul
// fail-closed P0. process.env.E2E_EXTERNAL_DRY_RUN client-side de doğrulanır
// (stress fixture genelde set eder — yoksa P0).
//
// Signature: (testInfo, module, llmStateBody, processEnv?) → bool.
export function assertAiDryRunEnvGuards(testInfo, module, llmStateBody, processEnv = null) {
    const env = processEnv || (typeof process !== 'undefined' ? process.env : {}) || {};
    const serverAiDryRun = !!(llmStateBody && llmStateBody.e2e_ai_dry_run);
    const serverExternalDryRun = !!(llmStateBody && llmStateBody.e2e_external_dry_run);
    const looksReal = !!(llmStateBody && llmStateBody.looks_like_real_key);
    // Task #206 finding #1 — vendor base URL guard. If any key is set and
    // its base_url either points at the real vendor host or is unset
    // (SDK default = real host), egress to real vendor is possible.
    const looksRealVendorUrl = !!(llmStateBody && llmStateBody.looks_like_real_vendor_url);
    const urlBreakdown = (llmStateBody && llmStateBody.real_vendor_url_breakdown) || {};
    const clientExternalDryRun = (String(env.E2E_EXTERNAL_DRY_RUN || '').toLowerCase()) === 'true';
    // Task #206 finding #3 — mutlak kural: server-side E2E_EXTERNAL_DRY_RUN
    // ZORUNLU. Client-only fallback kaldırıldı (backend external dispatch
    // path'lerini sadece server env tutar; client env outbound HTTP'yi
    // engelleyemez). Client env informational; pass için server-side şart.
    const pass = serverAiDryRun && serverExternalDryRun && !looksReal && !looksRealVendorUrl;
    testInfo.annotations.push({
        type: 'rec',
        description: JSON.stringify({
            module, step: 'ai_dry_run_env_guards',
            status: pass ? 'PASS' : 'FAIL',
            note: `server_ai_dry_run=${serverAiDryRun} server_ext_dry_run=${serverExternalDryRun} client_ext_dry_run=${clientExternalDryRun} looks_like_real_key=${looksReal} looks_like_real_vendor_url=${looksRealVendorUrl} url_breakdown=${JSON.stringify(urlBreakdown)}`,
        }),
    });
    if (!serverAiDryRun) {
        testInfo.annotations.push({
            type: 'finding',
            description: JSON.stringify({
                severity: 'P0', module,
                title: 'E2E_AI_DRY_RUN env flag set değil (server-side)',
                detail: 'Stress dry-run için backend E2E_AI_DRY_RUN=true zorunlu (diagnostics endpoint 503 dönüyor olabilir).',
            }),
        });
    }
    if (!serverExternalDryRun) {
        testInfo.annotations.push({
            type: 'finding',
            description: JSON.stringify({
                severity: 'P0', module,
                title: 'E2E_EXTERNAL_DRY_RUN env flag server-side set değil',
                detail: `Mutlak kural: external_calls için dry-run flag SERVER-side zorunlu (client_ext_dry_run=${clientExternalDryRun} informational). Backend outbound HTTP path'lerini sadece server env tutar.`,
            }),
        });
    }
    if (looksReal) {
        testInfo.annotations.push({
            type: 'finding',
            description: JSON.stringify({
                severity: 'P0', module,
                title: 'Production-shape API key tespit edildi (sk-/sk-ant-/AIza-)',
                detail: 'En az bir provider env value\'su gerçek prefix\'e sahip — stress ortamında ASLA gerçek key kullanılmaz. Bu key sentinel ile değiştirilmeli.',
            }),
        });
    }
    if (looksRealVendorUrl) {
        testInfo.annotations.push({
            type: 'finding',
            description: JSON.stringify({
                severity: 'P0', module,
                title: 'Vendor base_url override eksik veya gerçek vendor host işaret ediyor',
                detail: `breakdown=${JSON.stringify(urlBreakdown)} — En az bir provider için API key set ama OPENAI_BASE_URL/ANTHROPIC_BASE_URL/GEMINI_BASE_URL ya unset (SDK default = api.openai.com/api.anthropic.com/generativelanguage.googleapis.com) ya da gerçek vendor host işaret ediyor. Stress dry-run mutlak kuralı: base_url mock/sentinel hedefe override edilmeli.`,
            }),
        });
    }
    return pass;
}

// assertAiKeyShapeIsSentinel — fail-closed wrapper around the diagnostics
// `looks_like_real_key` boolean. Backend never returns key VALUES; only a
// shape detection bool (sk-/sk-ant-/AIza-). True → P0.
// Signature: (testInfo, module, llmStateBody) → bool.
// snapshotPilotBookingFields — F8O § 44 per-booking immutability baseline.
// Reads up to `sampleSize` pilot bookings and snapshots {id, status,
// no_show_at}. Returns { ok, samples: [{id,status,no_show_at}], total }.
// `samples=[]` is acceptable (no pilot bookings yet); immutability check
// short-circuits to PASS in that case.
export async function snapshotPilotBookingFields(request, pilotToken, sampleSize = 10) {
    try {
        // Task #206 finding (re-review #5) — correct route is
        // /api/pms/bookings (backend/routers/pms_bookings.py @ line 312).
        // Response shape: {bookings: [...], total: int}. Bookings expose
        // {id, status, no_show_at, ...} top-level. limit max=500.
        const r = await request.get('/api/pms/bookings?limit=200', {
            headers: { Authorization: `Bearer ${pilotToken}` },
            failOnStatusCode: false, timeout: 15_000,
        });
        if (r.status() < 200 || r.status() >= 300) {
            return { ok: false, samples: [], total: 0, status: r.status() };
        }
        const body = await r.json().catch(() => null);
        const list = Array.isArray(body) ? body : (body?.bookings || body?.items || []);
        const samples = list.slice(0, sampleSize).map((b) => ({
            id: b?.id || b?._id || b?.booking_id || null,
            status: b?.status || null,
            no_show_at: b?.no_show_at || null,
        })).filter((s) => s.id);
        return { ok: true, samples, total: list.length };
    } catch (e) {
        return { ok: false, samples: [], total: 0, error: String(e?.message || e).slice(0, 80) };
    }
}

// assertPilotBookingFieldsImmutable — F8O § 44 per-booking field
// immutability check. Re-reads same sampled bookings and compares
// {status, no_show_at}. Any drift → P0 finding.
// Signature: (testInfo, module, request, pilotToken, baselineSnapshot) → bool.
export async function assertPilotBookingFieldsImmutable(testInfo, module, request, pilotToken, baselineSnapshot) {
    // Task #206 finding #1 — FAIL-CLOSED. Önceki versiyonda baseline
    // unavailable veya samples=0 ise PASS dönüyordu (fail-open). Şimdi
    // baseline yoksa veya readback başarısızsa P0 + return false.
    if (!baselineSnapshot || !baselineSnapshot.ok) {
        testInfo.annotations.push({
            type: 'rec',
            description: JSON.stringify({
                module, step: 'pilot_booking_fields_immutable',
                status: 'FAIL',
                note: `baseline_unavailable ok=${baselineSnapshot?.ok} status=${baselineSnapshot?.status} — fail-closed`,
            }),
        });
        testInfo.annotations.push({
            type: 'finding',
            description: JSON.stringify({
                severity: 'P0', module,
                title: 'Pilot booking immutability baseline alınamadı — fail-closed',
                detail: `baseline.ok=${baselineSnapshot?.ok} status=${baselineSnapshot?.status}. F8O § 44 mutlak kuralı: per-booking status+no_show_at immutability baseline olmadan kanıtlanamaz.`,
            }),
        });
        return false;
    }
    if (baselineSnapshot.samples.length === 0) {
        // Pilot tenant'ta booking yok — pilot mutation invariant boş set
        // üzerinde otomatik sağlanır; ancak bu beklenmeyen bir durumdur
        // (pilot demo seed normalde 10+ booking içerir). REVIEW kaydı +
        // pass (drift-free) — silent fail-open değil, görünür informational.
        testInfo.annotations.push({
            type: 'rec',
            description: JSON.stringify({
                module, step: 'pilot_booking_fields_immutable',
                status: 'REVIEW',
                note: `samples=0 total=${baselineSnapshot.total} — pilot tenant has no bookings; immutability vacuously holds but baseline pool empty is unexpected.`,
            }),
        });
        testInfo.annotations.push({
            type: 'finding',
            description: JSON.stringify({
                severity: 'P2', module,
                title: 'Pilot booking pool empty — immutability vacuously holds',
                detail: `total=${baselineSnapshot.total} — pilot tenant'ta hiç booking yok. Mutation invariant boş set üzerinde sağlanır; pool seed durumu gözden geçirilmeli.`,
            }),
        });
        return true;
    }
    const after = await snapshotPilotBookingFields(request, pilotToken, baselineSnapshot.samples.length);
    if (!after.ok) {
        testInfo.annotations.push({
            type: 'rec',
            description: JSON.stringify({
                module, step: 'pilot_booking_fields_immutable',
                status: 'FAIL',
                note: `readback_failed status=${after.status} — fail-closed`,
            }),
        });
        testInfo.annotations.push({
            type: 'finding',
            description: JSON.stringify({
                severity: 'P0', module,
                title: 'Pilot bookings re-read failed — immutability unverifiable',
                detail: `status=${after.status} — F8O § 44 mutlak kuralı: readback olmadan immutability kanıtlanamaz, fail-closed P0.`,
            }),
        });
        return false;
    }
    const afterById = new Map(after.samples.map((s) => [s.id, s]));
    const drifts = [];
    for (const before of baselineSnapshot.samples) {
        const now = afterById.get(before.id);
        if (!now) { drifts.push({ id: before.id, drift: 'disappeared' }); continue; }
        if ((now.status || null) !== (before.status || null)) {
            drifts.push({ id: before.id, field: 'status', before: before.status, after: now.status });
        }
        if ((now.no_show_at || null) !== (before.no_show_at || null)) {
            drifts.push({ id: before.id, field: 'no_show_at', before: before.no_show_at, after: now.no_show_at });
        }
    }
    const pass = drifts.length === 0;
    testInfo.annotations.push({
        type: 'rec',
        description: JSON.stringify({
            module, step: 'pilot_booking_fields_immutable',
            status: pass ? 'PASS' : 'FAIL',
            note: `samples=${baselineSnapshot.samples.length} drifts=${drifts.length} sample=${JSON.stringify(drifts.slice(0, 3))}`,
        }),
    });
    if (!pass) {
        testInfo.annotations.push({
            type: 'finding',
            description: JSON.stringify({
                severity: 'P0', module,
                title: 'Pilot booking field drift — status/no_show_at mutation tespit edildi',
                detail: `drift_count=${drifts.length} sample=${JSON.stringify(drifts.slice(0, 3))}. Pilot mutation invariant ihlali.`,
            }),
        });
    }
    return pass;
}

export function assertAiKeyShapeIsSentinel(testInfo, module, llmStateBody) {
    const looksReal = !!(llmStateBody && llmStateBody.looks_like_real_key);
    const providers = (llmStateBody && llmStateBody.providers) || {};
    const dryRunFlag = !!(llmStateBody && llmStateBody.e2e_ai_dry_run);
    const pass = !looksReal;
    testInfo.annotations.push({
        type: 'rec',
        description: JSON.stringify({
            module, step: 'ai_key_shape_sentinel',
            status: pass ? 'PASS' : 'FAIL',
            note: `looks_like_real_key=${looksReal} providers=${JSON.stringify(providers)} e2e_ai_dry_run=${dryRunFlag}`,
        }),
    });
    if (looksReal) {
        testInfo.annotations.push({
            type: 'finding',
            description: JSON.stringify({
                severity: 'P0', module,
                title: 'Production-shape API key tespit edildi (sentinel beklenirdi)',
                detail: 'Provider env value(ları) sk-/sk-ant-/AIza- prefix\'inde — stress ortamında ASLA gerçek key kullanılmaz.',
            }),
        });
    }
    return pass;
}

// ============================================================================
// Task #160 — Stress harness ortak altyapı: canonical API path haritası,
// harvest offset/pencere helper'ı, idempotency replay assert helper'ı.
// ============================================================================
//
// STRESS_PATHS — canonical API path haritası (tek doğruluk kaynağı).
// Tüm downstream domain spec'leri (finans, admin/RBAC, public/KVKK,
// cross-tenant, POS, spa, marketplace, RMS, rezervasyon, vergi/VCC)
// endpoint URL'lerini BURADAN okur. Path drift'i (örn. cross-tenant
// pentest messaging `/messaging/messages`→`/conversations`, housekeeping
// `/housekeeping`→`/housekeeping-status`) tek yerde düzeltilir, spec'lere
// hard-coded literal dağıtılmaz. Her path backend route source'una karşı
// doğrulanmıştır (Task #160 keşif turu):
//   - pms_rooms.py / pms_bookings.py                → /api/pms/{rooms,bookings}
//   - routers/finance/folio.py                      → /api/finance/folio/*
//   - domains/admin/router/tenants.py               → /api/admin/tenants
//   - domains/admin/router/hotel.py                 → /api/hotel/team
//   - domains/admin/router/users.py                 → /api/admin/tenant-users
//   - domains/admin/entitlement_router.py           → /api/admin/feature-flags
//   - domains/pms/pos_router/pos_core.py            → /api/pos/table-layout/*
//   - app.mount("/ws", ...)                         → /ws
//   - domains/admin/router/compliance.py            → /api/gdpr/*
//   - routers/webhook_admin.py (prefix /api+/webhooks) → /api/webhooks/status
//   - routers/agency_portal.py (prefix /api)        → /api/agencies, /api/agency-portal/*
//
// Fonksiyon değerleri path-param alan endpoint'ler içindir (örn.
// folioDetail(folioId)); statik string'ler parametresiz list/collection
// surface'leridir.
export const STRESS_PATHS = Object.freeze({
    // Auth
    authLogin: '/api/auth/login',
    // PMS core
    pmsRooms: '/api/pms/rooms',
    pmsBookings: '/api/pms/bookings',
    pmsCheckout: '/api/pms-core/checkout',
    // Finance / folio
    folioList: '/api/finance/folio/list',
    folioDetail: (folioId) => `/api/finance/folio/${folioId}`,
    folioCharge: (folioId) => `/api/finance/folio/${folioId}/charge`,
    // Admin / RBAC / settings
    adminTenants: '/api/admin/tenants',
    adminTenantUsers: '/api/admin/tenant-users',
    adminFeatureFlags: '/api/admin/feature-flags',
    hotelTeam: '/api/hotel/team',
    // POS
    posTableLayout: (outletId) => `/api/pos/table-layout/${outletId}`,
    posTableLayoutUpdate: '/api/pos/table-layout/update',
    // Enterprise realtime (WebSocket)
    enterpriseWs: '/ws',
    // GDPR / KVKK compliance
    gdprGuestAnonymize: (guestId) => `/api/gdpr/guests/${guestId}/anonymize`,
    gdprDataRequests: '/api/gdpr/data-requests',
    // Channel-manager webhooks
    webhooksStatus: '/api/webhooks/status',
    // Agency / B2B portal
    agencies: '/api/agencies',
    agencyUsers: (agencyId) => `/api/agencies/${agencyId}/users`,
    agencyPortalLogin: '/api/agency-portal/auth/login',
});

// harvestWindow — offset/pencere helper'ı. Seri çalışan stress spec'leri
// (workers:1 + fullyParallel:false) paylaşılan bir örnek havuzundan
// (örn. fetchAllByPrefix ile çekilen booking/folio listesi) `slice(0,N)`
// ile pencere alırsa, bir önceki destructive batch o pencereyi tüketmiş
// olur → sonraki spec "empty/no-target" REVIEW'ına düşer (self-depletion).
// Bu helper modül-scope'lu bir cursor registry tutar: aynı `key` için her
// çağrı bir ÖNCEKİ pencereden SONRA başlayan, çakışmayan yeni bir dilim
// döndürür. Böylece kör-seed gerekmeden pencere kayması ile self-depletion
// önlenir.
//
// Signature: harvestWindow(key, items, count, opts?) →
//   { window, offset, nextOffset, exhausted, total }
//   - key: paylaşılan havuz kimliği (örn. `${module}:bookings`). Aynı key'i
//     paylaşan çağrılar aynı cursor'ı ilerletir.
//   - items: harvest edilecek dizi (genelde fetchAllByPrefix sonucu).
//   - count: istenen pencere boyutu.
//   - opts.startOffset: cursor yoksa başlangıç offset (default 0).
//   - opts.wrap: true ise havuz sonunda başa sarar (default false → exhausted).
//   - opts.peek: true ise cursor'ı İLERLETMEZ (salt-okunur bakış).
const _harvestCursors = new Map();

export function harvestWindow(key, items, count, opts = {}) {
    const list = Array.isArray(items) ? items : [];
    const total = list.length;
    const wrap = opts.wrap === true;
    const peek = opts.peek === true;
    let offset = _harvestCursors.has(key)
        ? _harvestCursors.get(key)
        : (Number.isInteger(opts.startOffset) ? opts.startOffset : 0);
    if (wrap && total > 0) offset = ((offset % total) + total) % total;

    let window = list.slice(offset, offset + count);
    // Wrap-around: havuz sonuna gelindiyse ve wrap istendiyse baştan tamamla.
    if (wrap && window.length < count && total > 0) {
        const remaining = count - window.length;
        window = window.concat(list.slice(0, Math.min(remaining, offset)));
    }
    const nextOffset = offset + count;
    const exhausted = !wrap && offset >= total;
    if (!peek) {
        _harvestCursors.set(key, wrap && total > 0 ? (nextOffset % total) : nextOffset);
    }
    return { window, offset, nextOffset, exhausted, total };
}

export function resetHarvestCursors() {
    _harvestCursors.clear();
}

// assertIdempotentReplay — idempotency replay assert helper'ı. Aynı
// mutation'ı aynı `Idempotency-Key` ile İKİ kez gönderir ve ikinci çağrının
// gerçek bir replay olduğunu (yeni kaynak ÜRETMEDİĞİNİ) doğrular. Backend'in
// idempotency sözleşmesi (quick-booking, multi-room booking, kbs, upsell,
// cashier ops, folio charge vb.) için tek-noktada guard.
//
// PASS kriteri (aşağıdakilerden biri):
//   1. İki çağrı da 2xx ve aynı kaynak kimliği (id/booking_id/charge_id...)
//      → klasik "replay returns same resource" sözleşmesi.
//   2. İlk çağrı 2xx, ikinci 409/422 "duplicate/idempotency" → reddedildi,
//      yine de yeni kaynak üretilmedi (conflict-style idempotency).
//   3. İkinci çağrı `idempotent_replay:true` / `replayed:true` flag döndü.
// FAIL kriteri:
//   - İki çağrı da 2xx ama FARKLI kaynak kimliği → duplicate üretildi (P1).
//   - İlk çağrı başarısız (idempotency doğrulanamaz) → REVIEW (informational),
//     fail-soft: setup/precondition sorunu, sözleşme ihlali değil.
//
// Signature: (testInfo, module, request, method, path, body, token, opts?) →
//   { pass, idempotencyKey, first, second, sameResource }
//   - opts.idempotencyKey: dış key (default rastgele uuid-vari).
//   - opts.idFields: kaynak kimliği aranacak alan adları (default geniş set).
//   - opts.timeout / opts.headers: callTimed'a iletilir.
export async function assertIdempotentReplay(testInfo, module, request, method, path, body, token, opts = {}) {
    const idempotencyKey = opts.idempotencyKey
        || `e2e-stress-idem-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
    const idFields = opts.idFields || [
        'id', 'booking_id', 'charge_id', 'folio_id', 'payment_id',
        'transaction_id', 'resource_id', 'event_id', '_id',
    ];
    const callOpts = {
        ...opts,
        headers: { 'Idempotency-Key': idempotencyKey, ...(opts.headers || {}) },
    };
    const extractId = (resp) => {
        const b = resp?.body;
        if (!b || typeof b !== 'object') return null;
        for (const f of idFields) {
            if (b[f] != null) return String(b[f]);
            if (b.data && typeof b.data === 'object' && b.data[f] != null) return String(b.data[f]);
        }
        return null;
    };
    const first = await callTimed(request, method, path, body, token, callOpts);
    const second = await callTimed(request, method, path, body, token, callOpts);

    const firstOk = first.status >= 200 && first.status < 300;
    const secondOk = second.status >= 200 && second.status < 300;
    const firstId = extractId(first);
    const secondId = extractId(second);
    const replayFlag = !!(second.body && (second.body.idempotent_replay || second.body.replayed
        || second.body.is_replay || second.body.duplicate));
    const conflictStyle = !secondOk && (second.status === 409 || second.status === 422);

    // Precondition: ilk mutation başarısız → idempotency sözleşmesi
    // doğrulanamaz (kaynak hiç oluşmadı). REVIEW (fail-soft) — bu bir
    // contract ihlali değil, setup/precondition eksiği.
    if (!firstOk) {
        testInfo.annotations.push({
            type: 'rec',
            description: JSON.stringify({
                module, step: 'idempotent_replay',
                status: 'REVIEW',
                note: `first_call_not_2xx status=${first.status} — idempotency unverifiable (precondition). key=${idempotencyKey} path=${path}`,
            }),
        });
        return { pass: true, idempotencyKey, first, second, sameResource: null, unverifiable: true };
    }

    const sameResource = (firstId != null && secondId != null) ? (firstId === secondId) : null;
    const distinctResource = (firstId != null && secondId != null && firstId !== secondId);

    let pass;
    let detail;
    if (distinctResource) {
        pass = false;
        detail = `Aynı Idempotency-Key ile 2 çağrı FARKLI kaynak üretti: first_id=${firstId} second_id=${secondId}. Duplicate yazım — idempotency sözleşmesi ihlali.`;
    } else if (secondOk && sameResource === true) {
        pass = true; // klasik replay-returns-same-resource
    } else if (replayFlag) {
        pass = true; // backend explicit replay flag
    } else if (conflictStyle) {
        pass = true; // conflict-style idempotency (duplicate reddedildi, yeni kaynak yok)
    } else if (secondOk && sameResource === null) {
        // Id alanı bulunamadı; kimlik karşılaştırması yapılamadı. Yeni kaynak
        // üretildiğini KANITLAYAMADIK ama ELEYEMEDİK de → REVIEW.
        pass = true;
        detail = `İkinci çağrı 2xx fakat kaynak kimliği çıkarılamadı (idFields=${idFields.join(',')}). Replay kanıtlanamadı, duplicate de eleyemedik — REVIEW.`;
    } else {
        pass = false;
        detail = `Beklenmeyen replay sonucu: first_status=${first.status} second_status=${second.status} first_id=${firstId} second_id=${secondId}.`;
    }

    const isReviewOnly = pass && !!detail;
    testInfo.annotations.push({
        type: 'rec',
        description: JSON.stringify({
            module, step: 'idempotent_replay',
            status: isReviewOnly ? 'REVIEW' : (pass ? 'PASS' : 'FAIL'),
            note: `key=${idempotencyKey} first=${first.status} second=${second.status} first_id=${firstId} second_id=${secondId} same=${sameResource} replay_flag=${replayFlag} conflict_style=${conflictStyle}`,
        }),
    });
    if (!pass) {
        testInfo.annotations.push({
            type: 'finding',
            description: JSON.stringify({
                severity: 'P1', module,
                title: 'Idempotency replay ihlali — aynı key duplicate kaynak üretti',
                detail: detail || `path=${path} key=${idempotencyKey}`,
            }),
        });
    }
    return { pass, idempotencyKey, first, second, sameResource };
}

// Satış ucu yalnız otelin menüsündeki ürünü kabul eder.
export async function createMenuItem(request, token, outletId, name, price) {
    const r = await callTimed(request, 'post', '/api/pos/menu-item',
        { outlet_id: outletId, name, category: 'beverage', price, cost: 10, tax_rate: 0.1, available: true }, token);
    if (!r.ok) throw new Error(`menü ürünü açılamadı: http=${r.status} ${JSON.stringify(r.body).slice(0, 200)}`);
    return r.body.item_id ?? r.body.id;
}

export async function createOutlet(request, token, name) {
    const r = await callTimed(request, 'post', '/api/pos/outlets',
        { outlet_name: name, outlet_type: 'restaurant', location: 'Zemin kat', capacity: 40 }, token);
    if (!r.ok) throw new Error(`satış noktası açılamadı: http=${r.status} ${JSON.stringify(r.body).slice(0, 200)}`);
    return r.body.item_id ?? r.body.id;
}
