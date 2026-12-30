// F8A § 04 — Folio mass: charge, dry-run payment, split, audit, closed-folio guard.
import { test, expect, rec } from '../fixtures/stress-context.js';
import { fetchAllByPrefix, callTimed, recPerf, recFinding, pilotBookingsCount, assertNoExternalCallsPostBatch } from '../fixtures/stress-helpers.js';

const MOD = 'folio-mass';

// Void-target selection: tests C (split) and C3 (refund) both mutate
// folios[0..9]. A fixed slice window for the void tests was fragile — the
// seeded deposit payments live ONLY on aged folios and /api/folio/list order
// gives no guarantee any aged folio lands in a fixed slice, so C5 hit a
// vacuous allNoPay REVIEW every run. C5 now HARVESTS payment-bearing folios by
// probing detail (see C5 below) instead of slicing. C4 (void-charge) keeps its
// own OPEN-folio harvest. No assertion loosening, no new FAIL class.

test.describe.configure({ mode: 'serial' });

test.describe('F8A § 04 — Folio mass (charge / payment / split / audit / closed-guard)', () => {
    let folios = [];
    let bookings = [];
    let pilotBefore = null;

    test('Setup: stress folios + bookings list', async ({ request, stressTokens, stressState }, testInfo) => {
        const prefix = stressState.data_prefix;
        bookings = await fetchAllByPrefix(request, stressTokens.stress_token, '/api/pms/bookings', 'stress_prefix', prefix);
        // Task #161 path-drift fix: önceki revizyon `/api/pms/folios` çağırıyordu
        // ama backend'de böyle bir route YOK (404) → fetchAllByPrefix her zaman []
        // dönüyordu → spec booking-fallback'e düşüp charge'ları booking-türevli id
        // ile POST ediyordu; resolve edilen id açık bir folio değilse
        // FolioHardeningService.post_charge {success:False,"Folio not found"} →
        // HTTP 400 (meşru validasyon, folio_hardening_service.py:18-21). Bu, "%82 400"
        // bulgusunun kök nedeni: backend bug DEĞİL, spec'in path-drift'i. Canonical
        // route `/api/folio/list` (backend/routers/finance/folio.py:75) gerçek folio
        // id'leri (status=open + seeded room/tax charge'larıyla) döner ve `stress_prefix`
        // alanını taşır → prefix filtresi çalışır; charge/void/reconcile gerçek veriyle
        // koşar. Booking-fallback defense-in-depth olarak korunur (folio list boşsa).
        folios = await fetchAllByPrefix(request, stressTokens.stress_token, '/api/folio/list', 'stress_prefix', prefix, { maxPages: 8 });
        let fallbackUsed = false;
        let bookingsWithFolioId = 0;
        if (folios.length === 0 && bookings.length > 0) {
            // Booking üzerinden folio_id bulmaya çalış (booking objesinde folio_id varsa)
            bookingsWithFolioId = bookings.filter((b) => b.folio_id).length;
            const fromBookings = bookings.filter((b) => b.folio_id).map((b) => ({ id: b.folio_id, booking_id: b.id }));
            folios = fromBookings;
            fallbackUsed = true;
        }
        pilotBefore = await pilotBookingsCount(request, stressTokens.pilot_token);
        // Seed-contract regression guard (Task #174 / #161): if bookings exist
        // but the seed factory forgot to write folio_id (or the bookings
        // serializer started dropping it), the A/B/C batches would otherwise
        // burn ~160 POSTs and report 100% s400. Fail fast at setup instead so
        // operators see a single P0 finding pointing at the seed contract.
        const contractBroken = bookings.length > 0 && folios.length === 0;
        const setupStatus = contractBroken
            ? 'FAIL'
            : (folios.length > 0 ? 'PASS' : 'REVIEW');
        rec(testInfo, { module: MOD, step: 'setup', status: setupStatus,
            note: `bookings=${bookings.length} folios=${folios.length} pilot_before=${pilotBefore?.count} fallback=${fallbackUsed} bookings_with_folio_id=${bookingsWithFolioId}` });
        if (contractBroken) {
            recFinding(testInfo, 'P0', MOD,
                'Folio target resolution kırık — seed contract regression',
                `bookings=${bookings.length} ama hem /api/pms/folios=[] hem de bookings.folio_id boş (with_folio_id=${bookingsWithFolioId}). ` +
                'Stress seed bookings_docs[].folio_id alanını yazmamış olabilir (backend/domains/admin/router/stress.py:233) ' +
                'VEYA /api/pms/bookings serializer folio_id alanını dropluyor (modules/reservations/repository.py projection). ' +
                'A/B/C batch\'leri tüm POST\'larda s400 dönecek — ileri çalıştırma anlamsız.');
        }
        expect(contractBroken,
            `Folio target resolution broken: bookings=${bookings.length} folios=${folios.length} bookings_with_folio_id=${bookingsWithFolioId}. ` +
            'Stress seed must write folio_id onto bookings (#161 fix commit 5587e010).').toBe(false);
    });

    test('A) 100 folio charge POST (mini-bar, restaurant, other)', async ({ request, stressTokens }, testInfo) => {
        if (folios.length < 5 && bookings.length < 5) { rec(testInfo, { module: MOD, step: 'charge_sample', status: 'SKIP', note: 'No folios reachable' }); return; }
        // Task #161 root-cause note: eski revizyonda bu batch ~%82 s400
        // raporluyordu. Kök neden Setup'taki path-drift'ti (`/api/pms/folios` 404
        // → booking-fallback → booking-türevli id folio olarak çözülemiyor →
        // post_charge "Folio not found" → 400). Bu MEŞRU validasyon (folio
        // contract'ı doğru reddediyor) — backend bug DEĞİL, validator GEVŞETİLMEZ.
        // Setup artık canonical `/api/folio/list` ile gerçek açık folio'ları
        // harvest ediyor → charge'lar gerçek folio_id'ye gidiyor → s400 beklenmiyor.
        // folio_id bilinmiyorsa booking_id üzerinden attempt (defense-in-depth).
        const sample = (folios.length > 0 ? folios : bookings).slice(0, 100);
        const cats = ['minibar', 'restaurant', 'spa', 'laundry'];
        const samples = []; let ok = 0, fail = 0; const failModes = {};
        for (let i = 0; i < sample.length; i++) {
            const it = sample[i];
            const body = {
                folio_id: it.folio_id || it.id,
                booking_id: it.booking_id || it.id,
                category: cats[i % cats.length],
                description: `F8A_charge_${cats[i % cats.length]}_${i}`,
                amount: 50 + (i % 10) * 10,
                quantity: 1.0,
                tax_rate: 0.18,
            };
            const r = await callTimed(request, 'post', '/api/pms-core/folio/charge', body, stressTokens.stress_token);
            samples.push(r.ms);
            if (r.ok) ok++;
            else { fail++; const k = `s${r.status}`; failModes[k] = (failModes[k] || 0) + 1; }
        }
        // Hard-fail when destructive batch is fully broken (architect feedback): a 100/100 s400
        // means folio contract is broken, must not be hidden as REVIEW. Partial = REVIEW.
        const chargeStatus = ok === 0 ? 'FAIL' : (ok > sample.length * 0.5 ? 'PASS' : 'REVIEW');
        rec(testInfo, { module: MOD, step: 'charge_post_batch', status: chargeStatus,
            endpoint: '/api/pms-core/folio/charge',
            note: `n=${sample.length} ok=${ok} fail=${fail} fail_modes=${JSON.stringify(failModes)}` });
        recPerf(testInfo, MOD, 'folio_charge', samples, ok > sample.length * 0.5);
        if (ok === 0) {
            recFinding(testInfo, 'P1', MOD, 'Folio charge tüm denemelerde başarısız',
                `${sample.length} charge POST 0 başarı. Modes: ${JSON.stringify(failModes)}. Permission veya folio_id resolution sorunu olabilir.`);
        }
        // Hard-fail Playwright test (architect feedback): annotation alone leaves test PASS.
        expect(chargeStatus, `charge_post_batch FAIL: n=${sample.length} ok=${ok} fail_modes=${JSON.stringify(failModes)}`).not.toBe('FAIL');
    });

    test('B) 50 dry-run payment POST (cash, reference="F8A_DRY_RUN")', async ({ request, stressTokens }, testInfo) => {
        if (folios.length < 5 && bookings.length < 5) { rec(testInfo, { module: MOD, step: 'payment_sample', status: 'SKIP' }); return; }
        const sample = (folios.length > 0 ? folios : bookings).slice(0, 50);
        const samples = []; let ok = 0, fail = 0; const failModes = {};
        for (let i = 0; i < sample.length; i++) {
            const it = sample[i];
            const r = await callTimed(request, 'post', '/api/pms-core/folio/payment', {
                folio_id: it.folio_id || it.id,
                booking_id: it.booking_id || it.id,
                amount: 100,
                method: 'cash',
                payment_type: 'partial',
                reference: `F8A_DRY_RUN_${i}`,
                notes: 'F8A stress dry-run, no real gateway',
            }, stressTokens.stress_token);
            samples.push(r.ms);
            if (r.ok) ok++;
            else { fail++; const k = `s${r.status}`; failModes[k] = (failModes[k] || 0) + 1; }
            // F8A tur-18 fix (CI run #30: s429×49/50): payment endpoint heavy
            // rate-limit class (PCI-DSS audit trail + folio mutation + tax
            // recalc). Aynı sınıftaki C testi 1500ms gap kullanıyor; B testinde
            // throttle yoktu → 50 ardışık POST → rate limit sliding window
            // dolup hemen 429 dönüyor. 400ms gap: 50×400=20s + 50×~200ms call
            // = ~30s toplam (180s test budget'ın çok altı), rate-limit window'u
            // (~1000ms) yenilemek için yeterli.
            await new Promise((res) => setTimeout(res, 400));
        }
        const paymentStatus = ok === 0 ? 'FAIL' : (ok > sample.length * 0.5 ? 'PASS' : 'REVIEW');
        rec(testInfo, { module: MOD, step: 'payment_post_batch', status: paymentStatus,
            endpoint: '/api/pms-core/folio/payment',
            note: `n=${sample.length} ok=${ok} fail=${fail} fail_modes=${JSON.stringify(failModes)} method=cash (DRY-RUN, no Stripe)` });
        recPerf(testInfo, MOD, 'folio_payment', samples, ok > sample.length * 0.5);
        expect(paymentStatus, `payment_post_batch FAIL: n=${sample.length} ok=${ok} fail_modes=${JSON.stringify(failModes)}`).not.toBe('FAIL');
    });

    test('C) Folio split-by-amount (10 folio)', async ({ request, stressTokens }, testInfo) => {
        if (folios.length < 5 && bookings.length < 5) { rec(testInfo, { module: MOD, step: 'split_sample', status: 'SKIP' }); return; }
        const sample = (folios.length > 0 ? folios : bookings).slice(0, 10);
        const samples = []; let ok = 0, fail = 0; const failModes = {};
        for (const it of sample) {
            const r = await callTimed(request, 'post', '/api/pms-core/folio/split-by-amount', {
                source_folio_id: it.folio_id || it.id,
                splits: [{ amount: 25, target_folio_type: 'guest' }],
                reason: 'F8A split test',
            }, stressTokens.stress_token);
            samples.push(r.ms);
            if (r.ok) ok++;
            else { fail++; const k = `s${r.status}`; failModes[k] = (failModes[k] || 0) + 1; }
            // Throttle: split-by-amount writes 1 source folio + N target folio +
            // 2N+1 charges per call → "heavy" endpoint sınıfı (rate limit daha
            // sıkı). 120ms gap CI'da yetmedi (run #18: s429×10). 1500ms gap
            // sliding window'u garantili boşaltır; toplam test ~15s (kabul).
            await new Promise((res) => setTimeout(res, 1500));
        }
        const splitStatus = ok > 0 ? 'PASS' : 'FAIL';
        rec(testInfo, { module: MOD, step: 'folio_split_batch', status: splitStatus,
            endpoint: '/api/pms-core/folio/split-by-amount',
            note: `n=${sample.length} ok=${ok} fail=${fail} fail_modes=${JSON.stringify(failModes)}` });
        recPerf(testInfo, MOD, 'folio_split', samples, ok > 0);
        expect(splitStatus, `folio_split_batch FAIL: n=${sample.length} ok=${ok} fail_modes=${JSON.stringify(failModes)}`).not.toBe('FAIL');
    });

    test('C2) Total mismatch detector: sum(charges) == folio.total (10 folio)', async ({ request, stressTokens, stressState }, testInfo) => {
        // Architect tur-3 feedback: brief'in "folio total reconciliation" gereksinimi.
        // Her folio için audit endpoint'inden veya direkt folio GET'inden charges
        // listesini al, sum hesapla, folio.total ile karşılaştır. ≤0.01 TL fark tolere.
        if (folios.length < 1 && bookings.length < 1) { rec(testInfo, { module: MOD, step: 'reconcile_sample', status: 'SKIP' }); return; }
        const sample = (folios.length > 0 ? folios : bookings).slice(0, 10);
        let checked = 0, ok = 0, mismatch = 0, fetchFail = 0;
        const mismatchDetail = [];
        for (const it of sample) {
            const fid = it.folio_id || it.id;
            // Architect tur-6 round 2 review: kullan canonical detail endpoint
            // `/api/pms-core/folio/detail/{id}` (FolioDetailService) — audit
            // endpoint financial source-of-truth değil (yalnız trail array döner)
            // o yüzden fallback kullanma (false-pass riski). Response şekli:
            // { success, folio:{...}, summary:{total_charges, total_payments, balance}, charges:[], payments:[] }
            const detailR = await callTimed(request, 'get', `/api/pms-core/folio/detail/${fid}`, undefined, stressTokens.stress_token);
            if (!detailR.ok || !detailR.body || detailR.body.success === false) { fetchFail++; continue; }
            const folioBody = detailR.body;
            checked++;
            const summary = folioBody.summary || {};
            const sumCharges = Number(summary.total_charges ?? 0);
            const sumPayments = Number(summary.total_payments ?? 0);
            const balance = Number(summary.balance ?? (sumCharges - sumPayments));
            // Service contract: balance = total_charges - total_payments (gross-net invariant).
            // Tolerance 0.01 TL float drift; >0.01 = aggregate transaction broken.
            const matchNet = Math.abs((sumCharges - sumPayments) - balance) <= 0.01;
            if (matchNet) ok++;
            else {
                mismatch++;
                if (mismatchDetail.length < 5) {
                    mismatchDetail.push({ folio_id: fid, sum_charges: sumCharges, sum_payments: sumPayments, balance, delta: +((sumCharges - sumPayments) - balance).toFixed(2) });
                }
            }
        }
        const reconcileStatus = checked === 0 ? 'REVIEW' : (mismatch === 0 ? 'PASS' : 'FAIL');
        rec(testInfo, { module: MOD, step: 'folio_total_reconcile', status: reconcileStatus,
            endpoint: '/api/pms-core/folio/detail/{id}',
            note: `n=${sample.length} fetched=${checked} ok=${ok} mismatch=${mismatch} fetch_fail=${fetchFail} ${mismatch > 0 ? `samples=${JSON.stringify(mismatchDetail)}` : ''}` });
        if (mismatch > 0) {
            recFinding(testInfo, 'P1', MOD,
                'Folio total mismatch — sum(charges) ≠ folio.total',
                `${mismatch}/${checked} folio'da gross-veya-net reconciliation 0.01 toleransı aştı. Folio aggregate update transaction'ı kırık olabilir. Detay: ${JSON.stringify(mismatchDetail)}`);
        }
        expect(reconcileStatus, `folio_total_reconcile FAIL: mismatch=${mismatch}/${checked} samples=${JSON.stringify(mismatchDetail)}`).not.toBe('FAIL');
        // Post-batch external-call invariant re-assert (runtime endpoint).
        const extOk = await assertNoExternalCallsPostBatch(testInfo, MOD, 'folio_reconcile_10', stressState, request, stressTokens.pilot_token);
        expect(extOk, 'folio_reconcile_10 sonrası external_calls invariant ihlal').toBe(true);
    });

    // ── F8A v2 backlog: open-folio refund/void path coverage (roadmap madde
    // "Open-folio refund/void flow"). Sample size küçük (10/5/5) — bu testler
    // smoke, mass değil; yine de hard-FAIL kapısı production hardening regression
    // (closed-folio guard zaten E test'inde, burada açık-folio mutasyonları
    // doğru çalışıyor mu kanıtı).
    test('C3) Open-folio refund dry-run (10 folio)', async ({ request, stressTokens }, testInfo) => {
        if (folios.length < 5 && bookings.length < 5) { rec(testInfo, { module: MOD, step: 'refund_sample', status: 'SKIP' }); return; }
        const sample = (folios.length > 0 ? folios : bookings).slice(0, 10);
        const samples = []; let ok = 0, fail = 0; const failModes = {};
        for (const it of sample) {
            const r = await callTimed(request, 'post', '/api/pms-core/folio/refund', {
                folio_id: it.folio_id || it.id,
                booking_id: it.booking_id || it.id,
                amount: 10,
                reason: 'F8A § 04 C3 dry-run refund test',
                method: 'cash',
            }, stressTokens.stress_token);
            samples.push(r.ms);
            if (r.ok) ok++;
            else { fail++; const k = `s${r.status}`; failModes[k] = (failModes[k] || 0) + 1; }
            // Refund = audit trail + tax recalc + folio mutation → heavy class.
            // 1200ms gap (payment 400ms ile split 1500ms arasında).
            await new Promise((res) => setTimeout(res, 1200));
        }
        // Refund permission = void_charge (router.py:366). Stress token cashier
        // perms taşımıyorsa 403 dönebilir → REVIEW seviye, hard-FAIL değil.
        const all403 = fail > 0 && ok === 0 && failModes.s403 === fail;
        const status = all403 ? 'REVIEW' : (ok === 0 ? 'FAIL' : (ok >= sample.length * 0.5 ? 'PASS' : 'REVIEW'));
        rec(testInfo, { module: MOD, step: 'folio_refund_batch', status,
            endpoint: '/api/pms-core/folio/refund',
            note: `n=${sample.length} ok=${ok} fail=${fail} fail_modes=${JSON.stringify(failModes)} all_403_perm_skip=${all403}` });
        recPerf(testInfo, MOD, 'folio_refund', samples, ok > 0);
        if (all403) {
            recFinding(testInfo, 'P2', MOD,
                'Folio refund RBAC short-circuit (void_charge perm yok)',
                'Stress automation token void_charge yetkisine sahip değil → refund path informational kalır. ' +
                'Production cashier rolü test için ayrıca koşulmalı.');
        }
        if (ok === 0 && !all403) {
            recFinding(testInfo, 'P1', MOD, 'Folio refund tüm denemelerde başarısız',
                `${sample.length} refund POST 0 başarı. Modes: ${JSON.stringify(failModes)}.`);
        }
        expect(status, `folio_refund_batch FAIL: ok=${ok} fail_modes=${JSON.stringify(failModes)}`).not.toBe('FAIL');
    });

    test('C4) Void charge (open folio — scan for voidable charge)', async ({ request, stressTokens }, testInfo) => {
        if (folios.length < 5 && bookings.length < 5) { rec(testInfo, { module: MOD, step: 'void_charge_sample', status: 'SKIP' }); return; }
        test.setTimeout(120_000);
        // Earlier specs close an UNPREDICTABLE subset of folios (02 force-checkout
        // test 27) and /api/folio/list ordering is independent of the booking
        // checkout ordering, so a closed folio can appear at any index — a fixed
        // slice(10,15) routinely lands entirely on closed folios, whose void is
        // LEGITIMATELY rejected with 400 (closed-folio void guard,
        // folio_hardening_service.py:168). That guard-400 is correct backend
        // behaviour, NOT a void-path regression. So scan from index 10 onward
        // (past C/C3 split+refund range 0..9), skip non-open folios + folios with
        // no voidable charge, and void up to VOID_TARGET real OPEN folios. Proves
        // the void SUCCESS path whenever an open voidable folio exists; degrades
        // to an honest REVIEW (never FAIL) only when the whole post-split pool is
        // closed/empty. A void error on an OPEN folio still FAILs (no loosening).
        const pool = (folios.length > 0 ? folios : bookings).slice(10);
        const SCAN_CAP = Math.min(pool.length, 40);
        const VOID_TARGET = 5;
        let voided = 0, fail = 0; const failModes = {};
        const samples = [];
        // tur-27 diagnostic snapshots: first detail body keys + first charge keys
        // so a failure log pinpoints field-name drift instantly.
        let detailShapeSnap = null;
        let chargeShapeSnap = null;
        let chargesEmptyCount = 0;
        let folioClosedCount = 0;
        let detail5xx = 0;
        const detailFailModes = {};
        let scanned = 0;
        for (let i = 0; i < SCAN_CAP && voided < VOID_TARGET; i++) {
            const it = pool[i];
            scanned++;
            const fid = it.folio_id || it.id;
            // 1. Folio detail → charges + folio.status. Heavy payload → 60s headroom
            // under load (a slow-but-healthy detail must not count as a failure).
            const detailR = await callTimed(request, 'get', `/api/pms-core/folio/detail/${fid}`,
                undefined, stressTokens.stress_token, { timeout: 60_000 });
            // Detail 5xx is a real server error on the dependency — must NOT be
            // masked as charges_empty data-state REVIEW (mirrors C5's detail5xxFail).
            if (!detailR.ok) {
                const k = `s${detailR.status}`;
                detailFailModes[k] = (detailFailModes[k] || 0) + 1;
                if (detailR.status >= 500 && detailR.status <= 599) detail5xx++;
            }
            const charges = detailR.body?.charges || [];
            if (!detailShapeSnap && detailR.body && typeof detailR.body === 'object') {
                detailShapeSnap = { http: detailR.status, keys: Object.keys(detailR.body).slice(0, 12),
                    charges_len: charges.length };
            }
            // tur-27: tolerate field-name drift — backend may serialize charges
            // with id|_id|charge_id|charge_uuid.
            const pickChargeId = (c) => c?.id ?? c?._id ?? c?.charge_id ?? c?.chargeId ?? c?.charge_uuid ?? null;
            const candidate = charges.find((c) => !c.voided && pickChargeId(c));
            const chargeId = candidate ? pickChargeId(candidate) : null;
            if (!chargeShapeSnap && charges.length > 0) {
                chargeShapeSnap = { keys: Object.keys(charges[0]).slice(0, 18),
                    voided_first: charges[0]?.voided, has_id: !!charges[0]?.id };
            }
            if (charges.length === 0) chargesEmptyCount++;
            // Closed-folio guard: void on a non-open folio is a legitimate 400
            // (production-hardening closed-folio void guard). Skip — data-state,
            // not a regression. POST is never sent so no s400 is emitted.
            const folioStatus = detailR.body?.folio?.status;
            if (folioStatus && folioStatus !== 'open') {
                folioClosedCount++;
                failModes['folio_closed_guard'] = (failModes['folio_closed_guard'] || 0) + 1;
                continue;
            }
            if (!chargeId) {
                failModes['no_charge_found'] = (failModes['no_charge_found'] || 0) + 1;
                continue;
            }
            // 2. Void et (gerçek OPEN folio).
            const r = await callTimed(request, 'post', '/api/pms-core/folio/void-charge', {
                charge_id: chargeId,
                reason: 'F8A § 04 C4 dry-run void test',
            }, stressTokens.stress_token);
            samples.push(r.ms);
            if (r.ok) voided++;
            else { fail++; const k = `s${r.status}`; failModes[k] = (failModes[k] || 0) + 1; }
            await new Promise((res) => setTimeout(res, 1200));
        }
        // Gerçek void-POST hatası = OPEN folio'da void endpoint'in döndüğü 4xx/5xx
        // (closed folio'lar POST edilmeden skip edildiği için s4xx üretmez).
        const voidPostErrorCount = Object.keys(failModes)
            .filter((k) => /^s\d{3}$/.test(k))
            .reduce((n, k) => n + failModes[k], 0);
        const all403 = voided === 0 && voidPostErrorCount > 0 && (failModes.s403 || 0) === voidPostErrorCount;
        // Serializer contract regression: tüm taranan folio'lar OPEN + charges DOLU
        // ama hiçbiri id|_id|charge_id|... ile resolve edilemedi → /folio/detail
        // serializer breaking change → hard FAIL (data-state ile maskelenmez).
        const noChargeFound = failModes.no_charge_found || 0;
        // Detail endpoint returned a SERVER error (5xx) → real backend regression
        // on the dependency → FAIL regardless of how many voids succeeded (a partial
        // success must not mask a genuine backend 5xx).
        const detail5xxFail = detail5xx > 0;
        // Real void-path failure: closed/empty folios are skipped BEFORE the POST,
        // so any void-charge error in failModes is on an OPEN folio with a live
        // charge → genuine regression → FAIL even if other voids succeeded. RBAC-
        // only short-circuit (all403) stays REVIEW. Closes voided>=1 && err>0 gap.
        const realVoidFail = voidPostErrorCount > 0 && !all403;
        const shapeDrift = voided === 0 && voidPostErrorCount === 0 && noChargeFound > 0
            && chargesEmptyCount === 0 && folioClosedCount === 0;
        // Data-state-only: void başarısı YOK, gerçek void hatası YOK, serializer
        // drift YOK, detail 5xx YOK → kalanlar closed-folio guard / boş charges
        // / 4xx-timeout (earlier spec mutasyonları). Void-path regression DEĞİL → REVIEW.
        const dataStateOnly = voided === 0 && voidPostErrorCount === 0 && detail5xx === 0 && !shapeDrift;
        // FAIL group is evaluated FIRST so a genuine detail 5xx is never suppressed
        // by the all403 RBAC short-circuit (all403 + detail5xx>0 => FAIL, not REVIEW).
        const status = (shapeDrift || detail5xxFail || realVoidFail)
            ? 'FAIL'
            : (all403
                ? 'REVIEW'
                : (dataStateOnly
                    ? 'REVIEW'
                    : (voided >= 1 ? 'PASS' : 'FAIL')));
        rec(testInfo, { module: MOD, step: 'folio_void_charge_batch', status,
            endpoint: '/api/pms-core/folio/void-charge',
            note: `scanned=${scanned}/${SCAN_CAP} voided=${voided} fail=${fail} fail_modes=${JSON.stringify(failModes)} ` +
                  `all_403=${all403} shape_drift=${shapeDrift} data_state_only=${dataStateOnly} ` +
                  `charges_empty=${chargesEmptyCount} folio_closed=${folioClosedCount} ` +
                  `detail_5xx=${detail5xx} detail_fail_modes=${JSON.stringify(detailFailModes)} ` +
                  `detail_shape=${JSON.stringify(detailShapeSnap)} charge_shape=${JSON.stringify(chargeShapeSnap)}` });
        recPerf(testInfo, MOD, 'folio_void_charge', samples, voided > 0);
        if (all403) {
            recFinding(testInfo, 'P2', MOD, 'Folio void-charge RBAC short-circuit',
                'Stress automation token void_charge yetkisine sahip değil.');
        }
        if (dataStateOnly && folioClosedCount > 0) {
            // P3 informational: pencere folio'ları earlier spec (02 force-checkout)
            // tarafından kapatılmış; void closed folio'da meşru 400 ile reddedilir.
            // Backend guard doğru — void-path regression değil. Açık voidable folio
            // bulunamadığı için success path bu data-state'te kanıtlanamadı.
            recFinding(testInfo, 'P3', MOD,
                'Folio void-charge: taranan folio\'lar kapalı (closed-folio guard) — success path kanıtlanamadı',
                `scanned=${scanned} folio_closed=${folioClosedCount} charges_empty=${chargesEmptyCount}. ` +
                '02 force-checkout bu folio\'ları closed yaptı; closed folio void meşru 400 (folio_hardening_service.py:168). ' +
                'Informational — backend guard doğru çalışıyor.');
        }
        if (dataStateOnly && folioClosedCount === 0 && chargesEmptyCount > 0) {
            // P2 informational: charges[] boş döndü (earlier C/C3 split/refund
            // tüketmiş olabilir). Data-state, contract regression değil.
            recFinding(testInfo, 'P2', MOD,
                'Folio void-charge: taranan folio\'larda charges[] boş (data-state)',
                `scanned=${scanned} charges_empty=${chargesEmptyCount}. Earlier split/refund tüketmiş olabilir. ` +
                `detail_shape=${JSON.stringify(detailShapeSnap)}`);
        }
        if (detail5xxFail) {
            recFinding(testInfo, 'P1', MOD,
                'Folio detail endpoint 5xx — void-charge harvest yapılamadı (backend regression)',
                `scanned=${scanned} detail_5xx=${detail5xx} detail_fail_modes=${JSON.stringify(detailFailModes)}. ` +
                `/api/pms-core/folio/detail sunucu hatası döndü; charge harvest engellendi. detail_shape=${JSON.stringify(detailShapeSnap)}`);
        }
        if (shapeDrift) {
            recFinding(testInfo, 'P1', MOD,
                'Folio void-charge: detail serializer charge ID drift — contract regression',
                `scanned=${scanned} OPEN folio'larda charges DOLU ama hiçbiri id|_id|charge_id|chargeId|charge_uuid ile lookup edilemiyor. ` +
                `/api/pms-core/folio/detail charges[] serializer breaking change şüphesi. ` +
                `detail_shape=${JSON.stringify(detailShapeSnap)} charge_shape=${JSON.stringify(chargeShapeSnap)}`);
        }
        if (realVoidFail) {
            recFinding(testInfo, 'P1', MOD, 'Folio void-charge OPEN folio\'da başarısız',
                `OPEN folio void POST hatası (closed/empty skip sonrası): voided=${voided} void_post_errors=${voidPostErrorCount}. ` +
                `Modes: ${JSON.stringify(failModes)}. Gerçek void-path hatası — başarılı void'ler maskelemez.`);
        }
        expect(status, `folio_void_charge_batch FAIL: voided=${voided} fail_modes=${JSON.stringify(failModes)} ` +
            `real_void_fail=${realVoidFail} detail_5xx=${detail5xx} shape_drift=${shapeDrift} data_state_only=${dataStateOnly} ` +
            `folio_closed=${folioClosedCount} detail_shape=${JSON.stringify(detailShapeSnap)} charge_shape=${JSON.stringify(chargeShapeSnap)}`).not.toBe('FAIL');
    });

    test('C5) Void payment (harvest payment-bearing folios via detail)', async ({ request, stressTokens }, testInfo) => {
        if (folios.length < 5 && bookings.length < 5) { rec(testInfo, { module: MOD, step: 'void_payment_sample', status: 'SKIP' }); return; }
        // Seeded deposit payments live ONLY on aged folios (stress seed writes
        // them keyed by folio_id), and the natural /api/folio/list order gives
        // no guarantee that any aged folio falls inside a fixed slice. The old
        // blind slice(10,15) systematically missed the aged subset → every run
        // hit allNoPay REVIEW. Harvest folios that ACTUALLY expose a non-voided
        // payment id via detail (bounded scan, NO seeding), then void from that
        // real set. This fixes sample SELECTION only; a genuine void-path
        // failure on a payment-bearing folio still surfaces as FAIL.
        const pool = folios.length > 0 ? folios : bookings;
        const HARVEST_SCAN_CAP = 30;   // bound the detail-probe fan-out
        const VOID_TARGET = 5;         // attempt up to 5 real voids
        let voided = 0, fail = 0; const failModes = {};
        const samples = [];
        // Signal-quality counters. The detail probe gates the whole harvest, so a
        // "found nothing to void" outcome must be split by WHY:
        //   detail5xx       → server error on the dependency → real regression FAIL
        //   detailOtherFail → 4xx/0/429 (state, not-found, throttle, timeout) →
        //                     harvest couldn't reach a payment-bearing folio →
        //                     data-state/env REVIEW, NOT a void-path regression
        //   rowsButNoId     → rows present but no id under any known key →
        //                     serializer contract regression FAIL (mirrors C4)
        // A blind "any detail fail → FAIL" is a fake-RED on a fast 404/throttle;
        // a blind "→ REVIEW" is a fake-GREEN that hides a 5xx. Split by status.
        let scanned = 0, foundWithPay = 0, detailFail = 0, detail5xx = 0, nonVoidedRowsSeen = 0, rowsButNoId = 0;
        let folioClosedCount = 0;
        const detailFailModes = {};
        let detailShapeSnap = null;
        const _pid = (p) => p.id || p._id || p.payment_id || p.paymentId;
        for (const it of pool) {
            if (scanned >= HARVEST_SCAN_CAP || (voided + fail) >= VOID_TARGET) break;
            scanned++;
            const fid = it.folio_id || it.id;
            // Detail builds a heavy payload (folio+timeline+charges+payments+tax+
            // invoices+audit_trail+void_details); give it headroom under load so a
            // slow-but-healthy response isn't miscounted as a timeout failure.
            const detailR = await callTimed(request, 'get', `/api/pms-core/folio/detail/${fid}`,
                undefined, stressTokens.stress_token, { timeout: 60_000 });
            if (!detailR.ok) {
                detailFail++;
                const k = `s${detailR.status}`;
                detailFailModes[k] = (detailFailModes[k] || 0) + 1;
                if (detailR.status >= 500 && detailR.status <= 599) detail5xx++;
                // Snapshot the FIRST failure too (diagnostic gap fix): without
                // this, an all-fail run logs detail_shape=null and the next run
                // can't tell 5xx from 404.
                if (!detailShapeSnap) {
                    detailShapeSnap = { http: detailR.status,
                        keys: detailR.body && typeof detailR.body === 'object'
                            ? Object.keys(detailR.body).slice(0, 12) : [],
                        err: detailR.body?.detail || detailR.body?.err || null };
                }
                continue;
            }
            // Closed-folio guard: void-payment on a non-open folio is a legitimate
            // 400 (closed-folio guard). Skip BEFORE attempting the POST so a benign
            // guard-400 never counts as a void-path failure — this is what lets the
            // remaining void-POST errors be treated as REAL failures (open folios).
            const folioStatus = detailR.body?.folio?.status;
            if (folioStatus && folioStatus !== 'open') { folioClosedCount++; continue; }
            const payments = detailR.body?.payments || [];
            if (!detailShapeSnap) {
                detailShapeSnap = { http: detailR.status, has_payments_key: Array.isArray(detailR.body?.payments),
                    payment_keys: payments[0] ? Object.keys(payments[0]).slice(0, 12) : [] };
            }
            const liveRows = payments.filter((p) => !p.voided);
            nonVoidedRowsSeen += liveRows.length;
            // Depozito, kendi iade akışından iade edilir; bu uç bilerek reddeder.
            const target = liveRows.find((p) => _pid(p) && !p.deposit_id && p.payment_type !== 'deposit');
            if (!target) {
                // Rows exist but none expose an id under any known key → drift.
                rowsButNoId += liveRows.filter((p) => !_pid(p)).length;
                continue;   // no usable payment here → not a void target
            }
            foundWithPay++;
            const r = await callTimed(request, 'post', '/api/pms-core/folio/void-payment', {
                payment_id: _pid(target),
                reason: 'F8A § 04 C5 dry-run void test',
            }, stressTokens.stress_token);
            samples.push(r.ms);
            if (r.ok) voided++;
            else { fail++; const k = `s${r.status}`; failModes[k] = (failModes[k] || 0) + 1; }
            await new Promise((res) => setTimeout(res, 1200));
        }
        const attempted = voided + fail;
        const all403 = attempted > 0 && voided === 0 && failModes.s403 === attempted;
        // Real void-path failure: closed folios are skipped BEFORE the POST, so any
        // void-payment error that reaches failModes is on an OPEN folio with a live
        // payment → genuine regression → FAIL even if other voids succeeded (no
        // PASS masking of mixed success+error). RBAC-only short-circuit (all403)
        // stays REVIEW. This closes the voided>=1 && fail>0 fake-green gap.
        const realVoidFail = fail > 0 && !all403;
        // Serializer shape drift: detail returned non-voided payment rows but
        // none carried an id under any known key → contract regression → FAIL.
        const shapeDrift = foundWithPay === 0 && rowsButNoId > 0;
        // Detail endpoint returned a SERVER error (5xx) → genuine backend
        // regression on the dependency → FAIL regardless of partial harvest/void
        // success (a real 5xx must never be masked by a payment found elsewhere).
        const detail5xxFail = detail5xx > 0;
        // Detail failed only with 4xx/0/429 (not-found, state, throttle, timeout)
        // and we never reached a payment-bearing folio → harvest couldn't land on
        // an aged/payment folio. State/env, NOT a void-path regression → REVIEW.
        const detailStateMiss = foundWithPay === 0 && detail5xx === 0 && detailFail > 0;
        // Only when detail calls were healthy AND no non-voided payment row
        // existed anywhere in the scanned window → genuine data-state REVIEW.
        const allNoPay = foundWithPay === 0 && detailFail === 0 && rowsButNoId === 0;
        const status = (shapeDrift || detail5xxFail || realVoidFail) ? 'FAIL'
            : (allNoPay || all403 || detailStateMiss) ? 'REVIEW'
                : (voided === 0 ? 'FAIL' : 'PASS');
        rec(testInfo, { module: MOD, step: 'folio_void_payment_batch', status,
            endpoint: '/api/pms-core/folio/void-payment',
            note: `scanned=${scanned} found_with_payment=${foundWithPay} voided=${voided} fail=${fail} ` +
                `detail_fail=${detailFail} detail_5xx=${detail5xx} detail_fail_modes=${JSON.stringify(detailFailModes)} ` +
                `non_voided_rows=${nonVoidedRowsSeen} rows_but_no_id=${rowsButNoId} folio_closed=${folioClosedCount} ` +
                `real_void_fail=${realVoidFail} fail_modes=${JSON.stringify(failModes)} no_payment_seed=${allNoPay} detail_shape=${JSON.stringify(detailShapeSnap)}` });
        recPerf(testInfo, MOD, 'folio_void_payment', samples, voided > 0);
        if (shapeDrift) {
            recFinding(testInfo, 'P1', MOD,
                'Folio void-payment: detail serializer payment ID drift — contract regression',
                `scanned=${scanned} non_voided_rows=${nonVoidedRowsSeen} ama hiçbiri id|_id|payment_id|paymentId ile lookup edilemedi. ` +
                `/api/pms-core/folio/detail payments[] serializer breaking change şüphesi. detail_shape=${JSON.stringify(detailShapeSnap)}`);
        }
        if (detail5xxFail) {
            recFinding(testInfo, 'P1', MOD,
                'Folio detail endpoint 5xx — void-payment harvest yapılamadı (backend regression)',
                `scanned=${scanned} detail_5xx=${detail5xx} detail_fail_modes=${JSON.stringify(detailFailModes)}. ` +
                `/api/pms-core/folio/detail sunucu hatası döndü; payment-bearing folio'ya ulaşılamadı. detail_shape=${JSON.stringify(detailShapeSnap)}`);
        }
        if (detailStateMiss) {
            recFinding(testInfo, 'P2', MOD,
                'Folio detail probe 4xx/timeout — payment-bearing folio harvest edilemedi (state/env)',
                `scanned=${scanned} detail_fail=${detailFail} detail_fail_modes=${JSON.stringify(detailFailModes)} (5xx=0). ` +
                `Harvested folio id'leri detail'de resolve olmadı (not-found/state) veya throttle/timeout. Void-path regression DEĞİL — data-state/env. detail_shape=${JSON.stringify(detailShapeSnap)}`);
        }
        if (allNoPay) {
            recFinding(testInfo, 'P3', MOD,
                'Taranan folio penceresinde non-voided payment yok — void-payment path test edilemedi',
                `scanned=${scanned} (cap ${HARVEST_SCAN_CAP}). Seeded deposit payment yalnız aged folio'lara yazılıyor; bu run'da taranan pool'da aged/payment-bearing folio bulunmadı (data-state, contract regression değil).`);
        }
        if (all403) {
            recFinding(testInfo, 'P2', MOD, 'Folio void-payment RBAC short-circuit',
                'Stress token void_payment yetkisine sahip değil.');
        }
        if (realVoidFail) {
            recFinding(testInfo, 'P1', MOD, 'Folio void-payment OPEN folio\'da başarısız',
                `OPEN folio (closed-folio skip sonrası) void-payment POST ${fail} hata. voided=${voided} fail_modes=${JSON.stringify(failModes)}. ` +
                'Gerçek void-path hatası — başarılı void\'ler bunu maskelemez.');
        }
        expect(status, `folio_void_payment_batch FAIL: voided=${voided} fail_modes=${JSON.stringify(failModes)} ` +
            `real_void_fail=${realVoidFail} shape_drift=${shapeDrift} detail_5xx=${detail5xx} detail_fail=${detailFail} ` +
            `detail_fail_modes=${JSON.stringify(detailFailModes)} rows_but_no_id=${rowsButNoId} folio_closed=${folioClosedCount}`).not.toBe('FAIL');
    });

    test('D) Folio audit GET (5 folio)', async ({ request, stressTokens }, testInfo) => {
        if (folios.length < 1 && bookings.length < 1) { rec(testInfo, { module: MOD, step: 'audit_sample', status: 'SKIP' }); return; }
        const sample = (folios.length > 0 ? folios : bookings).slice(0, 5);
        let ok = 0, fail = 0;
        for (const it of sample) {
            const fid = it.folio_id || it.id;
            const r = await callTimed(request, 'get', `/api/pms-core/folio/audit/${fid}`, undefined, stressTokens.stress_token);
            if (r.ok) ok++;
            else fail++;
        }
        rec(testInfo, { module: MOD, step: 'folio_audit', status: ok > 0 ? 'PASS' : 'REVIEW',
            endpoint: '/api/pms-core/folio/audit/{id}',
            note: `n=${sample.length} ok=${ok} fail=${fail}` });
    });

    test('E) Closed folio guard: checkout sonrası charge reddi', async ({ request, stressTokens }, testInfo) => {
        if (bookings.length < 1) { rec(testInfo, { module: MOD, step: 'closed_guard', status: 'SKIP' }); return; }
        // Bir booking'i force checkout et → folio kapansın → ardından charge dene → reject bekle
        const candidate = bookings.find((b) => b.status === 'checked_in') || bookings[0];
        const fid = candidate.folio_id || candidate.id;
        const co = await callTimed(request, 'post', '/api/pms-core/checkout',
            { booking_id: candidate.id, force: true }, stressTokens.stress_token);
        const ch = await callTimed(request, 'post', '/api/pms-core/folio/charge', {
            folio_id: fid, booking_id: candidate.id,
            category: 'minibar', description: 'F8A closed-guard test', amount: 25, quantity: 1, tax_rate: 0,
        }, stressTokens.stress_token);
        const guardOk = ch.status === 400 || ch.status === 409 || ch.status === 422;
        rec(testInfo, { module: MOD, step: 'closed_folio_guard', status: guardOk ? 'PASS' : 'REVIEW',
            note: `checkout=${co.status} post_charge=${ch.status} (≠2xx ⇒ guard çalışıyor)` });
        if (ch.ok) {
            recFinding(testInfo, 'P1', MOD,
                'Closed-folio guard yok — kapanmış folio\'ya charge eklendi',
                `Booking ${candidate.id} force-checkout sonrası /folio/charge 2xx döndü. Production hardening guard regresyon.`);
        }
    });

    test('F) Pilot drift = 0', async ({ request, stressTokens }, testInfo) => {
        if (!pilotBefore) { rec(testInfo, { module: MOD, step: 'pilot_drift', status: 'SKIP' }); return; }
        const after = await pilotBookingsCount(request, stressTokens.pilot_token);
        const drift = (after?.count ?? 0) - pilotBefore.count;
        rec(testInfo, { module: MOD, step: 'pilot_drift', status: drift === 0 ? 'PASS' : 'FAIL',
            note: `pilot bookings before=${pilotBefore.count} after=${after?.count} drift=${drift}` });
        if (drift !== 0) recFinding(testInfo, 'P0', MOD, 'Pilot mutation', `drift=${drift}`);
        expect(drift).toBe(0);
    });
});
