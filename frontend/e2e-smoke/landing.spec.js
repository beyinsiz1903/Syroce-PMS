// ─────────────────────────────────────────────────────────────────────────
// Landing page layout smoke — catches mobile horizontal overflow regressions.
// ─────────────────────────────────────────────────────────────────────────
// Task #122. The public landing route (`/landing`) previously shipped a
// hero block that overflowed horizontally on common phone widths and was
// only noticed visually. This spec runs the page at a representative mobile
// width (~375px) and a desktop width (~1280px) and asserts:
//   1) `document.documentElement.scrollWidth <= window.innerWidth` (no
//      horizontal scroll / overflow).
//   2) The hero `<h1>` is visible inside the viewport.
//   3) The primary CTA links ("Giriş Yap", "Tedarikçi Girişi",
//      "Demo Talep Et") are visible inside the viewport.
//
// No login required — `/landing` is a public route. Spec is intentionally
// tiny (one navigate per viewport) and runs in both `desktop` and `mobile`
// playwright projects without touching auth/state.
// ─────────────────────────────────────────────────────────────────────────

import { devices, test, expect } from '@playwright/test';

const LANDING_PATH = '/landing';

// Allowed slack (px) for scrollWidth vs innerWidth. Sub-pixel rounding and
// scrollbar gutter on some engines can produce a 1–2 px diff that is NOT a
// real overflow bug. Anything larger is a regression.
const OVERFLOW_TOLERANCE_PX = 2;

const VIEWPORTS = [
    { name: 'mobile',  width: 375,  height: 812 },
    { name: 'desktop', width: 1280, height: 800 },
];

// CTA buttons / links rendered in the landing hero. Matched by accessible
// name so a copy tweak in the JSX surfaces here loudly instead of silently
// skipping the assertion.
const HERO_CTA_NAMES = [
    /giriş yap/i,
    /tedarikçi girişi/i,
    /demo talep et/i,
];

for (const vp of VIEWPORTS) {
    test(`Landing page renders without horizontal overflow @ ${vp.name} (${vp.width}px)`, async ({ page }) => {
        await page.setViewportSize({ width: vp.width, height: vp.height });

        const resp = await page.goto(LANDING_PATH, { waitUntil: 'domcontentloaded', timeout: 30_000 });
        expect(resp, `${LANDING_PATH} did not return a response`).not.toBeNull();
        // SPA — usually 200/304. Anything ≥400 means the route is broken upstream.
        expect(resp.status(), `Unexpected HTTP status for ${LANDING_PATH}`).toBeLessThan(400);

        await page.waitForLoadState('networkidle', { timeout: 15_000 }).catch(() => {});

        // 1) No horizontal overflow.
        const { scrollWidth, innerWidth } = await page.evaluate(() => ({
            scrollWidth: document.documentElement.scrollWidth,
            innerWidth: window.innerWidth,
        }));
        test.info().annotations.push({
            type: 'landing-overflow',
            description: `viewport=${vp.width} scrollWidth=${scrollWidth} innerWidth=${innerWidth}`,
        });
        expect(
            scrollWidth,
            `Landing page horizontal overflow at ${vp.width}px: scrollWidth=${scrollWidth} > innerWidth=${innerWidth}`,
        ).toBeLessThanOrEqual(innerWidth + OVERFLOW_TOLERANCE_PX);

        // 2) Hero <h1> visible inside the viewport.
        const h1 = page.locator('h1').first();
        await expect(h1, 'Hero <h1> not visible on landing page').toBeVisible({ timeout: 15_000 });
        const h1Box = await h1.boundingBox();
        expect(h1Box, 'Hero <h1> has no bounding box').not.toBeNull();
        expect(h1Box.x, `Hero <h1> overflows left edge (x=${h1Box?.x})`).toBeGreaterThanOrEqual(-OVERFLOW_TOLERANCE_PX);
        expect(
            h1Box.x + h1Box.width,
            `Hero <h1> overflows right edge at ${vp.width}px (right=${h1Box.x + h1Box.width})`,
        ).toBeLessThanOrEqual(vp.width + OVERFLOW_TOLERANCE_PX);

        // 3) Hero CTAs visible inside the viewport.
        for (const ctaName of HERO_CTA_NAMES) {
            const cta = page.getByRole('button', { name: ctaName }).or(page.getByRole('link', { name: ctaName })).first();
            await expect(cta, `CTA ${ctaName} not visible on landing page`).toBeVisible({ timeout: 10_000 });
            const box = await cta.boundingBox();
            expect(box, `CTA ${ctaName} has no bounding box`).not.toBeNull();
            expect(
                box.x,
                `CTA ${ctaName} overflows left edge at ${vp.width}px (x=${box?.x})`,
            ).toBeGreaterThanOrEqual(-OVERFLOW_TOLERANCE_PX);
            expect(
                box.x + box.width,
                `CTA ${ctaName} overflows right edge at ${vp.width}px (right=${box.x + box.width})`,
            ).toBeLessThanOrEqual(vp.width + OVERFLOW_TOLERANCE_PX);
        }
    });
}


test('iPhone menu can revisit modules after navigating to sign-in', async ({ browser }, testInfo) => {
    test.skip(testInfo.project.name !== 'mobile', 'Uses the mobile menu');
    const { defaultBrowserType: _browserType, ...iphone } = devices['iPhone 13'];
    const context = await browser.newContext({ ...iphone, baseURL: testInfo.project.use.baseURL });
    try {
        const page = await context.newPage();
        await page.goto('/#moduller');
        const heading = page.locator('#moduller h2').first();
        const menu = page.getByRole('button', { name: 'Menü', exact: true });
        const navigation = page.locator('#landing-mobile-menu');
        await expect(heading).toBeInViewport();
        await expect(page.locator('#moduller .landing-glass').first()).toHaveCSS('backdrop-filter', 'none');

        for (const section of ['Çözümler', 'Modüller']) {
            await menu.click();
            await expect(menu).toHaveAttribute('aria-expanded', 'true');
            await navigation.getByRole('link', { name: section, exact: true }).click();
            await expect(menu).toHaveAttribute('aria-expanded', 'false');
        }

        await menu.click();
        await navigation.getByRole('link', { name: /giriş yap/i }).click();
        await expect(page.getByTestId('hotel-login-email')).toBeVisible();
        await page.goBack();
        await expect(page).toHaveURL(/#moduller$/);
        await expect(heading).toBeInViewport();
        await expect(menu).toHaveAttribute('aria-expanded', 'false');
    } finally {
        await context.close();
    }
});

test('the rendered homepage remains readable without JavaScript', async ({ browser }, testInfo) => {
    const context = await browser.newContext({ baseURL: testInfo.project.use.baseURL, javaScriptEnabled: false });
    try {
        const page = await context.newPage();
        // Vite preview serves the rendered file directly. The live server
        // redirects this alias to the canonical homepage.
        const response = await page.goto('/home.html');
        expect(response.status()).toBe(200);
        const preview = page.locator('#public-home-preview');
        await expect(preview.getByRole('heading', { level: 1 })).toContainText('otel yönetimi');
        await expect(preview.locator('img.landing-hotel-image')).toHaveAttribute('fetchpriority', 'high');
        await expect(preview.getByRole('link', { name: 'Paketleri inceleyin' })).toHaveAttribute('href', '/otel-programi/fiyatlar/');
        await expect(preview.locator('footer').getByRole('link', { name: 'Channel Manager' })).toHaveAttribute('href', '/otel-programi/kanal-yonetimi/');
        await expect(preview.locator('footer').getByRole('link', { name: 'Entegrasyonlar' })).toHaveAttribute('href', '/otel-programi/entegrasyonlar/');
        await expect(preview.locator('footer').getByRole('link', { name: 'Çoklu Tesis', exact: true })).toHaveAttribute('href', '/otel-programi/coklu-tesis/');
        await expect(page.locator('link[rel=canonical]')).toHaveAttribute('href', 'https://pms.syroce.com/');
        await expect(preview.getByRole('link', { name: 'Detayları Gör' })).toHaveCount(6);
        const detailsPaths = await preview.getByRole('link', { name: 'Detayları Gör' }).evaluateAll(links => links.map(link => link.getAttribute('href')));
        expect(new Set(detailsPaths).size).toBe(6);
        expect(detailsPaths.every(path => path.startsWith('/otel-programi/'))).toBe(true);
        await preview.locator('footer').getByRole('link', { name: 'Hakkımızda', exact: true }).click();
        await expect(page.getByRole('heading', { level: 1 })).toHaveText('Syroce PMS hakkında');
        await expect(page.getByText('Murat Sutay', { exact: true })).toBeVisible();
    } finally {
        await context.close();
    }
});

test('the bungalow solution and package matrix are readable without JavaScript', async ({ browser }, testInfo) => {
    const context = await browser.newContext({ baseURL: testInfo.project.use.baseURL, javaScriptEnabled: false });
    try {
        const page = await context.newPage();
        const response = await page.goto('/otel-programi/tesis-turleri/');
        expect(response.status()).toBe(200);
        await page.getByRole('link', { name: 'Bungalov rezervasyon ve yönetim programı' }).click();
        await expect(page.getByRole('heading', { level: 1 })).toHaveText('Bungalov rezervasyon ve yönetim programı');
        await expect(page.getByRole('heading', { name: 'Sık sorulan sorular' })).toBeVisible();
        await page.getByRole('link', { name: 'Paket fiyatları ve özellikleri' }).click();
        const apiRow = page.getByRole('row', { name: /API erişimi/ });
        await expect(apiRow.getByRole('cell')).toHaveText(['Paket dışında', 'Paket dışında', 'Paket dışında', 'Dahil']);
    } finally {
        await context.close();
    }
});

test('the Turkish landing page keeps its language while the PMS uses the selected language', async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem('language', 'ar'));
    await page.goto('/landing');
    const html = page.locator('html');
    await expect(page.locator('#root h1')).toContainText('otel yönetimi');
    await expect(html).toHaveAttribute('lang', 'tr');
    await expect(html).toHaveAttribute('dir', 'ltr');
    const signIn = page.getByRole('link', { name: 'Giriş Yap', exact: true }).filter({ visible: true }).first();
    await signIn.click();
    await expect(page).toHaveURL(/\/auth$/);
    await expect(html).toHaveAttribute('lang', 'ar');
    await expect(html).toHaveAttribute('dir', 'rtl');
    await page.goBack();
    await expect(html).toHaveAttribute('lang', 'tr');
});
