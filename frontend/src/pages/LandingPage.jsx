import { t } from "i18next";
import React, { useEffect, useLayoutEffect, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { motion, useReducedMotion, useScroll, useTransform } from 'framer-motion';
import { ArrowRight, Check, Calendar, Users, Handshake, BarChart3, LayoutGrid, Headphones, ShieldCheck, Plane, Sparkles, ChevronDown, Phone, Mail, MapPin, Hotel, Building2, Coffee, Truck, Compass, Send, LogIn, Boxes, Layers, Zap, Globe, Lock, RefreshCw, ArrowUpRight, Star } from 'lucide-react';
import { mergeLandingContent } from '@/config/landingContentDefaults';
import MarketingContactForm from '@/components/marketing/MarketingContactForm';
import MarketingConsent from '@/components/marketing/MarketingConsent';
import './LandingPage.css';
const HERO_IMG = '/landing/hero-hotel.png';

function usesTouchWebKit() {
  const { userAgent, platform, maxTouchPoints } = navigator;
  return /AppleWebKit/.test(userAgent)
    && (/iPhone|iPad|iPod/.test(userAgent) || (platform === 'MacIntel' && maxTouchPoints > 1));
}

// Marketing lead form is shared with the hotel-focused ads landing page.
const navLinks = [{
  label: 'Ana Sayfa',
  href: '#top'
}, {
  label: 'Çözümler',
  href: '#cozumler'
}, {
  label: 'Modüller',
  href: '#moduller'
}, {
  label: 'Misafir Deneyimi',
  href: '#deneyim'
}, {
  label: 'Tedarikçi Ağı',
  href: '#tedarikci'
}, {
  label: 'Canlı Demoda',
  href: '#hakkimizda'
}, {
  label: 'İletişim',
  href: '#iletisim'
}];
const heroBadges = [{
  icon: Check,
  label: 'Kolay Kullanım'
}, {
  icon: Calendar,
  label: 'Rezervasyon Takvimi'
}, {
  icon: ShieldCheck,
  label: 'Güvenli Altyapı'
}, {
  icon: Plane,
  label: 'Sürekli Gelişim'
}];
const kpis = [{
  icon: Calendar,
  value: 'Takvim',
  label: 'Rezervasyon ve oda görünümü'
}, {
  icon: Users,
  value: 'Ön Büro',
  label: 'Giriş ve çıkış işlemleri'
}, {
  icon: BarChart3,
  value: 'Folyo',
  label: 'Tahsilat ve bakiye takibi'
}, {
  icon: Hotel,
  value: 'Odalar',
  label: 'Oda operasyonu'
}, {
  icon: BarChart3,
  value: 'Raporlar',
  label: 'İşletme görünümü'
}];
const modules = [{
  n: '01',
  icon: Calendar,
  href: '/otel-programi/on-buro/',
  title: 'Rezervasyon ve ön büro',
  desc: 'Tüm satış kanallarınızı tek yerden yönetin, doluluğu anlık takip edin.'
}, {
  n: '02',
  icon: Users,
  href: '/otel-programi/misafir-crm/',
  title: 'Misafir deneyimi',
  desc: 'Misafir kartlarını, tercihlerini ve konaklama sırasındaki talepleri takip edin.'
}, {
  n: '03',
  icon: Handshake,
  href: '/otel-programi/stok-satin-alma/',
  title: 'Stok ve satın alma',
  desc: 'Teklif, sipariş ve ödemeyi tek panelde toplayın, tedarik süreçlerinizi kolayca yönetin.'
}, {
  n: '04',
  icon: BarChart3,
  href: '/otel-programi/gelir-yonetimi/',
  title: 'Gelir ve performans',
  desc: 'Doluluk, ortalama oda fiyatı ve oda gelirini dönem bazında izleyin.'
}, {
  n: '05',
  icon: Headphones,
  href: '/otel-programi/yardim/',
  title: 'Yardım merkezi',
  desc: 'Kurulum, kanal yönetimi ve günlük otel operasyonu rehberlerini inceleyin.'
}];

// Çözüm kartı ikonları — içerik super_admin panelinden düzenlenebildiği için
// metinler /api/site-content'ten gelir; ikonlar burada pozisyonel kalır.
const solutionIcons = [Hotel, Sparkles, Boxes, BarChart3, Zap, Layers];
const steps = [{
  n: '01',
  title: 'Kayıt olun veya giriş yapın',
  desc: 'Tesisinize uygun kurulum ve tanıtım adımlarını ekibimizle planlayın.'
}, {
  n: '02',
  title: 'İşletmenizi sisteme ekleyin',
  desc: 'Odalarınızı, ekibinizi ve tedarikçilerinizi kolayca tanımlayın.'
}, {
  n: '03',
  title: 'Operasyonu yönetmeye başlayın',
  desc: 'Rezervasyon, misafir, oda ve tedarik akışlarınızı tek panelde takip edin.'
}, {
  n: '04',
  title: 'Daha hızlı çalışın, daha iyi hizmet verin',
  desc: 'Anlık raporlarla kararlarınızı güçlendirin, büyümenizi hızlandırın.'
}];
const reasons = [{
  icon: LayoutGrid,
  title: 'Kolay arayüz',
  desc: 'Ön büro akışları için tasarlandı.'
}, {
  icon: Globe,
  title: 'Tek merkez kontrol',
  desc: 'Tüm modüller tek panelde.'
}, {
  icon: Zap,
  title: 'Zaman tasarrufu',
  desc: 'Manuel işleri otomatiğe alın.'
}, {
  icon: RefreshCw,
  title: 'Düzenli operasyon',
  desc: 'Standart akışları tek yerden izleyin.'
}, {
  icon: Sparkles,
  title: 'Mutlu misafir',
  desc: 'Daha hızlı, daha kişisel.'
}, {
  icon: BarChart3,
  title: 'Güçlü takip',
  desc: 'Her veri elinizin altında.'
}, {
  icon: Compass,
  title: 'Büyümeye hazır',
  desc: 'Tek tesisten zincire ölçek.'
}, {
  icon: Handshake,
  title: 'Bütünleşik ekosistem',
  desc: 'Otel ve tedarikçi tek çatıda.'
}];
const sectors = [{
  icon: Hotel,
  title: 'Oteller'
}, {
  icon: Building2,
  title: 'Apart / Residence'
}, {
  icon: Sparkles,
  title: 'Butik Oteller'
}, {
  icon: Coffee,
  title: 'Restoran ve Kafe'
}, {
  icon: Plane,
  title: 'Tatil Tesisleri'
}, {
  icon: Truck,
  title: 'Tedarikçiler'
}, {
  icon: Compass,
  title: 'Turizm Firmaları'
}, {
  icon: Layers,
  title: 'Zincir İşletmeler'
}];
const supplierBenefits = ['Yeni işletmelere kolayca ulaşın', 'Tek panelden sipariş takibi yapın', 'Teklif sürecini hızla yönetin', 'Hızlı iletişim ve net süreçler', 'Daha görünür, daha tercih edilir olun'];
const demoWorkflows = [
  { icon: Calendar, title: 'Rezervasyon takvimi', text: 'Oda ve tarih görünümünü, oda değiştirme akışını birlikte inceleyelim.' },
  { icon: Users, title: 'Ön büro', text: 'Giriş, çıkış ve misafir işlemlerinin ekibinize nasıl uyacağını gösterelim.' },
  { icon: BarChart3, title: 'Folyo ve raporlar', text: 'Günlük fiyat, tahsilat ve bakiye takibini örnek senaryoda görelim.' },
];
const dashboardTabs = [{
  key: 'rez',
  label: 'Rezervasyon',
  desc: 'Tüm odaları ve kanalları tek takvimde görün.'
}, {
  key: 'occ',
  label: 'Doluluk',
  desc: 'Anlık doluluk, geliş-gidiş ve müsaitlik haritası.'
}, {
  key: 'req',
  label: 'Talepler',
  desc: 'Misafir talepleri ve operasyonel görevler.'
}, {
  key: 'rev',
  label: 'Gelir',
  desc: 'Gelir, ortalama oda fiyatı ve performans raporu.'
}, {
  key: 'sup',
  label: 'Tedarik',
  desc: 'Sipariş, teklif ve tedarikçi ekranı.'
}];

/* ---------- Reusable atoms ---------- */
const GlassCard = ({
  className = '',
  children,
  ...rest
}) => <div className={'rounded-2xl border border-white/10 bg-white/[0.04] landing-glass backdrop-blur-xl ' + 'shadow-[0_10px_40px_-15px_rgba(8,18,46,0.6)] ' + className} {...rest}>
    {children}
  </div>;
const NeonBlob = ({
  className = ''
}) => <div aria-hidden className={'pointer-events-none absolute rounded-full landing-glow blur-3xl opacity-60 ' + className} />;
const SectionTitle = ({
  eyebrow,
  title,
  sub,
  center = true
}) => <div className={center ? 'mx-auto max-w-3xl text-center' : 'max-w-3xl'}>
    {eyebrow && <div className={(center ? 'mx-auto ' : '') + 'mb-4 inline-flex items-center gap-2 rounded-full border border-cyan-400/30 bg-cyan-400/10 px-3 py-1 text-xs font-medium tracking-wide text-cyan-300'}>
        <span className="h-1.5 w-1.5 rounded-full bg-cyan-300 shadow-[0_0_10px_2px_rgba(34,211,238,0.7)]" />
        {eyebrow}
      </div>}
    <h2 className="text-3xl font-semibold leading-tight text-white sm:text-4xl md:text-5xl">
      {title}
    </h2>
    {sub && <p className="mt-4 text-base leading-relaxed text-slate-300/90 sm:text-lg">{sub}</p>}
  </div>;

/* ---------- Page ---------- */
const LandingPage = ({ staticPreview = false }) => {
  const { search } = useLocation();
  const ios = staticPreview || usesTouchWebKit();
  const [hasPreview] = useState(() => typeof document !== 'undefined' && Boolean(document.getElementById('public-home-preview')));
  const skipEntrance = ios || hasPreview;
  const prefersReducedMotion = useReducedMotion();
  const reduce = ios || prefersReducedMotion;
  const [scrolled, setScrolled] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [openFaq, setOpenFaq] = useState(0);
  const [activeTab, setActiveTab] = useState('rez');
  const [content, setContent] = useState(() => mergeLandingContent(null));
  const {
    scrollY
  } = useScroll();
  const heroParallax = useTransform(scrollY, [0, 600], [0, reduce ? 0 : -60]);
  useLayoutEffect(() => {
    document.getElementById('public-home-preview')?.remove();
  }, []);

  useEffect(() => {
    const onScroll = () => setScrolled(window.scrollY > 30);
    onScroll();
    window.addEventListener('scroll', onScroll, {
      passive: true
    });
    return () => window.removeEventListener('scroll', onScroll);
  }, []);

  // Public landing content overrides (super_admin tarafından düzenlenebilir).
  // Herhangi bir hatada yerleşik varsayılanlara döner, sayfa asla boş kalmaz.
  useEffect(() => {
    let active = true;
    fetch('/api/site-content', {
      credentials: "include"
    }).then(r => r.ok ? r.json() : null).then(data => {
      if (active && data) setContent(mergeLandingContent(data));
    }).catch(e => {
      console.warn('[LandingPage] site-content fetch failed (non-critical):', e?.message);
    });
    return () => {
      active = false;
    };
  }, []);
  useEffect(() => {
    const fragment = window.location.hash;
    if (fragment.length <= 1) return undefined;
    // The lazily mounted homepage can appear after WebKit's native fragment scroll.
    const frame = requestAnimationFrame(() => {
      document.getElementById(fragment.slice(1))?.scrollIntoView();
    });
    return () => cancelAnimationFrame(frame);
  }, []);

  useEffect(() => {
    const closeMenu = () => setMobileOpen(false);
    window.addEventListener('hashchange', closeMenu);
    window.addEventListener('pageshow', closeMenu);
    return () => {
      window.removeEventListener('hashchange', closeMenu);
      window.removeEventListener('pageshow', closeMenu);
    };
  }, []);

  const demoHref = `/otel-programi${search}#demo`;
  return <div id="top" className={`relative min-h-screen bg-[#05070f] text-slate-100 antialiased ${ios ? 'landing-ios' : 'overflow-x-hidden'}`}>
      <MarketingConsent />
      {/* Global ambient background */}
      <div aria-hidden className="landing-ambient-viewport pointer-events-none fixed inset-0 -z-10">
        <div className="absolute inset-0 bg-[radial-gradient(ellipse_at_top,_rgba(34,211,238,0.10),_transparent_60%),radial-gradient(ellipse_at_bottom,_rgba(99,102,241,0.10),_transparent_60%)]" />
        <div className="absolute inset-0 opacity-[0.07]" style={{
        backgroundImage: 'linear-gradient(rgba(255,255,255,0.6) 1px, transparent 1px), linear-gradient(90deg, rgba(255,255,255,0.6) 1px, transparent 1px)',
        backgroundSize: '64px 64px',
        maskImage: 'radial-gradient(ellipse at center, black 40%, transparent 75%)',
        WebkitMaskImage: 'radial-gradient(ellipse at center, black 40%, transparent 75%)'
      }} />
      </div>

      {/* ---------- NAV ---------- */}
      <header className={'fixed inset-x-0 top-0 z-50 transition-all duration-300 ' + (scrolled || staticPreview ? 'border-b border-white/10 bg-[#05070f]/80 landing-glass backdrop-blur-xl' : 'bg-transparent')}>
        <div className="mx-auto flex max-w-7xl items-center justify-between px-4 py-4 sm:px-6 lg:px-10">
          <a href="#top" className="group flex items-center gap-2.5">
            <img src="/syroce-circle-256.webp" srcSet="/syroce-circle-256.webp 1x, /syroce-circle-512.webp 2x" alt="Syroce" width={40} height={40} loading="eager" decoding="async" className="h-10 w-10 rounded-full shadow-[0_0_32px_rgba(34,211,238,0.45)] ring-1 ring-white/15 transition group-hover:shadow-[0_0_44px_rgba(34,211,238,0.7)]" />
            <span className="text-lg font-bold tracking-tight text-white">{content.brandName}</span>
          </a>

          <nav className="hidden items-center gap-1 lg:flex">
            {navLinks.map(l => <a key={l.href} href={l.href} className="group relative rounded-full px-3 py-1.5 text-[13px] text-slate-300 transition hover:text-white">
                {l.label}
                <span aria-hidden className="pointer-events-none absolute inset-x-3 -bottom-0.5 h-px scale-x-0 bg-gradient-to-r from-transparent via-cyan-300/80 to-transparent transition-transform duration-300 group-hover:scale-x-100" />
              </a>)}
          </nav>

          <div className="hidden items-center gap-2.5 md:flex">
            <a href={demoHref} className="inline-flex items-center gap-2 rounded-full bg-cyan-400 px-3.5 py-1.5 text-[13px] font-semibold text-[#05070f] hover:bg-cyan-300">Demo Talep Et <ArrowRight className="h-3.5 w-3.5" /></a>
            <Link to="/auth" onClick={() => setMobileOpen(false)} className="inline-flex items-center gap-2 rounded-full border border-white/12 bg-white/[0.03] px-3.5 py-1.5 text-[13px] font-medium text-slate-200 transition hover:border-white/20 hover:bg-white/[0.06] hover:text-white">
              <LogIn className="h-3.5 w-3.5" />{t("cm.pages_LandingPage.giri\u015F_yap")}</Link>
            <Link to="/acente-girisi" onClick={() => setMobileOpen(false)} className="inline-flex items-center gap-2 rounded-full border border-white/12 bg-white/[0.03] px-3.5 py-1.5 text-[13px] font-medium text-slate-200 transition hover:border-white/20 hover:bg-white/[0.06] hover:text-white">
              <Users className="h-3.5 w-3.5" />Acente</Link>
            <Link to="/tedarikci/giris" onClick={() => setMobileOpen(false)} className="group relative inline-flex items-center gap-2 overflow-hidden rounded-full border border-cyan-300/40 bg-gradient-to-r from-cyan-400/15 via-teal-300/10 to-indigo-400/15 px-3.5 py-1.5 text-[13px] font-semibold text-cyan-100 shadow-[0_0_22px_-6px_rgba(34,211,238,0.55),inset_0_1px_0_rgba(255,255,255,0.08)] transition hover:border-cyan-200/70 hover:text-white hover:shadow-[0_0_30px_-4px_rgba(34,211,238,0.85),inset_0_1px_0_rgba(255,255,255,0.12)]">
              <span aria-hidden className="absolute inset-0 -translate-x-full bg-gradient-to-r from-transparent via-white/15 to-transparent transition-transform duration-700 group-hover:translate-x-full" />
              <Users className="relative h-3.5 w-3.5" />
              <span className="relative">{t("cm.pages_LandingPage.tedarik\xE7i_giri\u015Fi")}</span>
            </Link>
          </div>

          {staticPreview ? (
            <details className="relative lg:hidden">
              <summary className="cursor-pointer rounded-lg border border-white/10 bg-[#05070f] p-2 text-sm text-white">Menü</summary>
              <nav aria-label="Mobil menü" className="absolute right-0 top-full mt-2 w-48 rounded-lg border border-white/10 bg-[#05070f] p-2 text-sm text-white">
                {navLinks.map(link => <a key={link.href} href={link.href} className="block rounded-md px-3 py-2">{link.label}</a>)}
                <a href={demoHref} className="block rounded-md px-3 py-2">Demo Talep Et</a>
              </nav>
            </details>
          ) : (
            <button type="button" className="lg:hidden" onClick={() => setMobileOpen(v => !v)} aria-label="Menü" aria-expanded={mobileOpen} aria-controls="landing-mobile-menu">
              <div className="rounded-lg border border-white/10 bg-white/[0.04] p-2">
                <LayoutGrid className="h-5 w-5 text-white" />
              </div>
            </button>
          )}
        </div>

        {mobileOpen && <div id="landing-mobile-menu" className="border-t border-white/10 bg-[#05070f]/95 landing-glass backdrop-blur-xl lg:hidden">
            <div className="mx-auto flex max-w-7xl flex-col gap-2 px-4 py-4 sm:px-6">
              {navLinks.map(l => <a key={l.href} href={l.href} className="rounded-lg px-3 py-2 text-sm text-slate-200 hover:bg-white/[0.06]" onClick={() => setMobileOpen(false)}>
                  {l.label}
                </a>)}
              <div className="mt-2 flex flex-col gap-2 sm:flex-row">
                <a href={demoHref} onClick={() => setMobileOpen(false)} className="flex-1 rounded-full bg-cyan-400 px-4 py-2 text-center text-sm font-semibold text-[#05070f]">Demo Talep Et</a>
                <Link to="/auth" onClick={() => setMobileOpen(false)} className="flex-1 rounded-full border border-white/15 px-4 py-2 text-sm text-white">{t("cm.pages_LandingPage.giri\u015F_yap")}</Link>
                <Link to="/acente-girisi" onClick={() => setMobileOpen(false)} className="flex-1 rounded-full border border-white/15 px-4 py-2 text-sm text-white">Acente Girişi</Link>
                <Link to="/tedarikci/giris" onClick={() => setMobileOpen(false)} className="flex-1 rounded-full border border-white/15 px-4 py-2 text-sm text-white">{t("cm.pages_LandingPage.tedarik\xE7i_giri\u015Fi")}</Link>
              </div>
            </div>
          </div>}
      </header>

      {/* ---------- HERO ---------- */}
      <section className="relative flex flex-col justify-center pt-28 sm:pt-32 lg:min-h-[90vh] lg:pt-36">
        {/* Breathing ambient blobs — sürekli scale/opacity döngüsü ile hero canlı hisset */}
        <motion.div aria-hidden className="pointer-events-none absolute left-[-10%] top-[5%] h-[420px] w-[420px] rounded-full bg-cyan-500/30 landing-glow landing-glow-cyan blur-3xl" animate={reduce ? undefined : {
        scale: [1, 1.08, 1],
        opacity: [0.7, 1, 0.7]
      }} transition={{
        duration: 9,
        repeat: Infinity,
        ease: 'easeInOut'
      }} />
        <motion.div aria-hidden className="pointer-events-none absolute right-[-8%] top-[20%] h-[520px] w-[520px] rounded-full bg-indigo-500/35 landing-glow landing-glow-indigo blur-3xl" animate={reduce ? undefined : {
        scale: [1, 1.06, 1],
        opacity: [0.75, 1, 0.75]
      }} transition={{
        duration: 11,
        repeat: Infinity,
        ease: 'easeInOut',
        delay: 1
      }} />
        <motion.div aria-hidden className="pointer-events-none absolute right-[15%] bottom-[5%] h-[380px] w-[380px] rounded-full bg-teal-400/25 landing-glow landing-glow-teal blur-3xl" animate={reduce ? undefined : {
        scale: [1, 1.1, 1],
        opacity: [0.65, 0.95, 0.65]
      }} transition={{
        duration: 10,
        repeat: Infinity,
        ease: 'easeInOut',
        delay: 2
      }} />

        <div className="mx-auto grid w-full max-w-7xl items-center gap-12 px-4 sm:px-6 lg:grid-cols-[0.78fr_1.22fr] lg:gap-8 lg:px-10">
          {/* Left copy */}
          <motion.div initial={skipEntrance ? false : {
          opacity: 0,
          y: reduce ? 0 : 18
        }} animate={{
          opacity: 1,
          y: 0
        }} transition={{
          duration: 0.7
        }} className="min-w-0">
            <span className="inline-flex max-w-full items-center gap-2 rounded-full border border-cyan-400/30 bg-cyan-400/10 px-2.5 py-1 text-[10px] font-medium tracking-wider text-cyan-300 sm:px-3 sm:text-xs">
              <Sparkles className="h-3 w-3 shrink-0 sm:h-3.5 sm:w-3.5" />
              <span className="truncate">{content.hero.badge}</span>
            </span>

            <h1 className="mt-4 break-words text-[1.75rem] font-semibold leading-[1.1] tracking-tight text-white sm:mt-6 sm:text-5xl sm:leading-[1.08] lg:text-[2.85rem] xl:text-[3.15rem]">
              {content.hero.titlePre}{' '}
              <span className="inline-block bg-gradient-to-r from-cyan-300 via-sky-300 to-indigo-300 bg-clip-text text-transparent">
                {content.hero.titleAccent}
              </span>
              <br className="hidden sm:block" />
              {' '}{content.hero.titlePost}
            </h1>

            <p className="mt-3.5 max-w-xl text-[13.5px] leading-relaxed text-slate-300/90 sm:mt-5 sm:text-lg">
              {content.hero.description}
              {content.hero.descriptionAccent ? <span className="text-cyan-200/90">{content.hero.descriptionAccent}</span> : null}
            </p>

            <div className="mt-5 grid grid-cols-2 gap-2.5 sm:mt-7 sm:flex sm:flex-wrap sm:items-center sm:gap-3">
              <a href={demoHref} className="group col-span-2 inline-flex min-h-[44px] items-center justify-center gap-2 rounded-full bg-gradient-to-r from-cyan-400 to-teal-300 px-5 py-3 text-[13px] font-semibold text-[#05070f] shadow-[0_12px_40px_-10px_rgba(34,211,238,0.7)] transition hover:translate-y-[-1px] sm:col-span-1 sm:px-6 sm:text-sm">Demo Talep Et<ArrowRight className="h-4 w-4 transition group-hover:translate-x-0.5" /></a>
              <Link to="/auth" onClick={() => setMobileOpen(false)} className="inline-flex min-h-[44px] items-center justify-center gap-2 rounded-full border border-white/15 bg-white/[0.04] px-4 py-3 text-[13px] font-semibold text-white transition hover:bg-white/[0.08] sm:px-6 sm:text-sm"><LogIn className="h-4 w-4" />{t("cm.pages_LandingPage.giri\u015F_yap")}</Link>
              <Link to="/tedarikci/giris" onClick={() => setMobileOpen(false)} className="inline-flex min-h-[44px] items-center justify-center gap-2 rounded-full border border-white/15 bg-white/[0.04] px-4 py-3 text-[13px] font-semibold text-white transition hover:bg-white/[0.08] sm:px-6 sm:text-sm"><Users className="h-4 w-4" />{t("cm.pages_LandingPage.tedarik\xE7i_giri\u015Fi")}</Link>
            </div>

            <a href="/otel-programi/fiyatlar/" className="mt-4 inline-flex min-h-[44px] items-center gap-2 text-sm font-medium text-cyan-200 underline underline-offset-4">Paketleri inceleyin<ArrowRight className="h-4 w-4" /></a>

            <div className="mt-5 grid grid-cols-2 gap-2.5 sm:mt-7 sm:flex sm:flex-wrap sm:gap-5">
              {heroBadges.map(b => <div key={b.label} className="inline-flex items-center gap-2 text-[12px] text-slate-300 sm:text-sm">
                  <span className="grid h-5 w-5 shrink-0 place-items-center rounded-full bg-cyan-400/15 text-cyan-300 sm:h-6 sm:w-6">
                    <b.icon className="h-3 w-3 sm:h-3.5 sm:w-3.5" />
                  </span>
                  <span className="truncate">{b.label}</span>
                </div>)}
            </div>

            {/* Mobile-only pill — moved out of hero image area to prevent clipping */}
            <div className="mt-5 inline-flex max-w-full items-center gap-2 rounded-2xl border border-cyan-400/40 bg-[#0a1424]/80 px-3.5 py-2 text-[11px] leading-snug text-cyan-100 shadow-[0_8px_30px_-8px_rgba(34,211,238,0.55)] landing-glass backdrop-blur-xl lg:hidden">
              <Sparkles className="h-3.5 w-3.5 shrink-0 text-cyan-300" />
              <span>{t("cm.pages_LandingPage.oteliniz_i\xE7in_ak\u0131ll\u0131_g\xFCvenli_v")}</span>
            </div>
          </motion.div>

          {/* Right hero visual */}
          <motion.div style={{
          y: ios ? 0 : heroParallax
        }} initial={skipEntrance ? false : {
          opacity: 0,
          scale: reduce ? 1 : 0.96
        }} animate={{
          opacity: 1,
          scale: 1
        }} transition={{
          duration: 0.9,
          ease: 'easeOut'
        }} className="relative">
            {/*
              HERO VISUAL (redesign 2026-05-16):
              - Hotel görseli artık çerçeve/border/inset-shadow içinde DEĞİL.
              - object-contain + drop-shadow ile hero içinde bağımsız 3D asset gibi durur.
              - Hiçbir frame "screenshot/mockup" izlenimi vermez.
              - Floating glass kartlar görselin etrafında dengeli pozisyonda.
             */}
            <div className="relative mx-auto flex min-h-[300px] w-full max-w-[860px] items-center justify-center sm:min-h-[420px] lg:min-h-[680px] lg:-translate-y-4 lg:translate-x-3">
              {/* Arka katman 1 — geniş cyan/teal ambient halo (otelin arka aydınlatması) */}
              <div aria-hidden className="pointer-events-none absolute inset-x-8 top-4 bottom-6 rounded-[2rem] bg-[radial-gradient(ellipse_at_center,_rgba(45,232,222,0.32),_rgba(34,211,238,0.12)_38%,_transparent_70%)] landing-glow blur-2xl sm:inset-x-4 sm:top-6 sm:bottom-10 sm:rounded-[3rem] sm:bg-[radial-gradient(ellipse_at_center,_rgba(45,232,222,0.42),_rgba(34,211,238,0.18)_38%,_transparent_70%)] sm:blur-3xl" />
              {/* Arka katman 2 — derin mavi/mor atmosfer (üst kısım) */}
              <div aria-hidden className="pointer-events-none absolute inset-x-16 top-0 h-[55%] rounded-full bg-[radial-gradient(ellipse_at_top,_rgba(99,102,241,0.22),_transparent_70%)] landing-glow blur-2xl sm:inset-x-12 sm:bg-[radial-gradient(ellipse_at_top,_rgba(99,102,241,0.32),_transparent_70%)] sm:blur-3xl" />
              {/* Arka katman 3 — alt neon zemin parıltısı (otelin altı) */}
              <div aria-hidden className="pointer-events-none absolute inset-x-24 bottom-2 h-16 rounded-[100%] bg-[radial-gradient(ellipse_at_center,_rgba(56,242,232,0.4),_transparent_75%)] landing-glow blur-xl sm:inset-x-20 sm:h-24 sm:bg-[radial-gradient(ellipse_at_center,_rgba(56,242,232,0.55),_transparent_75%)] sm:blur-2xl" />

              {/* 3D otel görseli — bağımsız asset (frame YOK), büyütüldü.
                  Responsive: mobil/tablet/desktop için ayrı WebP variant'ları,
                  PNG orijinal fallback olarak. */}
              <picture>
                <source type="image/webp" srcSet={`/landing/hero-hotel-640.webp 640w, /landing/hero-hotel-960.webp 960w, /landing/hero-hotel-1280.webp 1280w`} sizes="(max-width: 639px) 100vw, (max-width: 1023px) 80vw, 860px" />
                <img src={HERO_IMG} alt="Syroce 3D Otel Görünümü" className="landing-hotel-image relative z-[1] block h-auto w-full max-h-[300px] object-contain sm:max-h-[420px] lg:max-h-[680px]" style={ios ? undefined : {
                filter: 'drop-shadow(0 25px 50px rgba(0, 220, 220, 0.28)) drop-shadow(0 8px 18px rgba(99, 102, 241, 0.18))'
              }} loading="eager" decoding="async" width="1280" height="896" />
              </picture>

              {/* Connection lines — otel merkezinden floating kartlara doğru ince
                  neon yollar + akan data dot'ları. SVG viewBox 100×100; pos %
                  ile kartların yaklaşık merkez koordinatlarına denk gelir. */}
              <svg aria-hidden viewBox="0 0 100 100" preserveAspectRatio="none" className="pointer-events-none absolute inset-0 z-[2] hidden h-full w-full lg:block">
                <defs>
                  <linearGradient id="syroceLine" x1="0" y1="0" x2="1" y2="0">
                    <stop offset="0%" stopColor="rgba(94,234,212,0.0)" />
                    <stop offset="40%" stopColor="rgba(94,234,212,0.55)" />
                    <stop offset="100%" stopColor="rgba(99,102,241,0.0)" />
                  </linearGradient>
                </defs>
                {/* Hotel merkez ~ (50, 55). Kart merkezleri yaklaşık. */}
                {[{
                x: 18,
                y: 16
              }, {
                x: 14,
                y: 42
              }, {
                x: 19,
                y: 80
              }, {
                x: 82,
                y: 18
              }, {
                x: 84,
                y: 48
              }, {
                x: 80,
                y: 78
              }].map((p, i) => <g key={p.id || i}>
                    <line x1="50" y1="55" x2={p.x} y2={p.y} stroke="url(#syroceLine)" strokeWidth="0.18" strokeLinecap="round" />
                    {!reduce && <motion.circle r="0.5" fill="rgba(125,255,240,0.95)" initial={{
                  cx: 50,
                  cy: 55,
                  opacity: 0
                }} animate={{
                  cx: [50, p.x],
                  cy: [55, p.y],
                  opacity: [0, 1, 0]
                }} transition={{
                  duration: 3.2 + i * 0.4,
                  repeat: Infinity,
                  delay: i * 0.55,
                  ease: 'easeInOut'
                }} />}
                  </g>)}
              </svg>

              {/* Alt orta neon pill — sadece lg+ görselin altında; mobilde sol kolona taşındı */}
              <div className="absolute bottom-1 left-1/2 z-[2] hidden -translate-x-1/2 whitespace-nowrap rounded-full border border-cyan-400/45 bg-[#0a1424]/90 px-4 py-2 text-xs text-cyan-100 shadow-[0_12px_40px_-6px_rgba(34,211,238,0.65)] landing-glass backdrop-blur-xl lg:block">
                <Sparkles className="mr-1.5 inline h-3.5 w-3.5 text-cyan-300" />{t("cm.pages_LandingPage.oteliniz_i\xE7in_ak\u0131ll\u0131_g\xFCvenli_v")}</div>

              {/*
                Floating cards — referans premium görsele göre kalibre:
                - Sol: top 8% / top 34% / bottom 18%
                - Sağ: top 10% / top 40% / bottom 16%
                - Genişlik 230px (başlıklar artık kırpılmaz: "Rezervasyonlar",
                  "Gelir ve Raporlama" tek satırda sığar).
                - Glassmorphism + cyan border + hover glow güçlendirildi.
               */}
              {[{
              pos: {
                top: '8%',
                left: '7%'
              },
              icon: Calendar,
              title: 'Rezervasyonlar',
              desc: 'Tüm kanalları tek yerden yönetin',
              side: 'L',
              i: 0
            }, {
              pos: {
                top: '34%',
                left: '3%'
              },
              icon: Users,
              title: 'Misafir Deneyimi',
              desc: 'Daha mutlu misafirler, daha güçlü sadakat',
              side: 'L',
              i: 1
            }, {
              pos: {
                bottom: '18%',
                left: '8%'
              },
              icon: Handshake,
              title: 'Tedarikçi Ağı',
              desc: 'Güvenilir tedarikçilerle hızlı iş birliği',
              side: 'L',
              i: 2
            }, {
              pos: {
                top: '10%',
                right: '4%'
              },
              icon: BarChart3,
              title: 'Gelir ve Raporlama',
              desc: 'Performansınızı anlık görün',
              side: 'R',
              i: 0
            }, {
              pos: {
                top: '40%',
                right: '2%'
              },
              icon: Boxes,
              title: 'Tek Platform',
              desc: 'Tüm modüller tek ekranda',
              side: 'R',
              i: 1
            }, {
              pos: {
                bottom: '16%',
                right: '6%'
              },
              icon: Headphones,
              title: 'Destek Talepleri',
              desc: 'Taleplerinizi uygulamadan takip edin',
              side: 'R',
              i: 2
            }].map(c => <motion.div key={`${c.side}${c.i}`} animate={reduce ? undefined : {
              y: [0, c.i % 2 ? 6 : -6, 0]
            }} transition={{
              duration: 5 + c.i,
              repeat: Infinity,
              ease: 'easeInOut'
            }} style={c.pos} className="group/card absolute z-[3] hidden w-[230px] lg:block">
                  <div className="rounded-[20px] border border-[rgba(75,235,230,0.4)] bg-[rgba(8,26,42,0.58)] p-[18px] text-white shadow-[0_24px_70px_rgba(0,220,220,0.18),inset_0_1px_0_rgba(255,255,255,0.08)] landing-glass backdrop-blur-[22px] transition duration-300 group-hover/card:border-[rgba(94,234,212,0.7)] group-hover/card:shadow-[0_30px_90px_rgba(45,232,222,0.32),inset_0_1px_0_rgba(255,255,255,0.12)]">
                    <div className="flex items-start gap-2.5">
                      <span className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-cyan-400/20 text-cyan-200 ring-1 ring-cyan-400/35 shadow-[inset_0_0_12px_rgba(34,211,238,0.25)]">
                        <c.icon className="h-4 w-4" />
                      </span>
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center justify-between gap-1.5">
                          <div className="text-[13px] font-semibold leading-tight text-white">{c.title}</div>
                        </div>
                        <p className="mt-1 text-[11px] leading-snug text-slate-300/85">{c.desc}</p>
                      </div>
                    </div>
                  </div>
                </motion.div>)}
            </div>

            {/*
              Mobile/tablet fallback: lg altında floating kartlar görünmez,
              görsel altında düzenli 2 kolon grid olarak listelenir.
              Üst üste binme riski yok; tek liste, okunaklı.
             */}
            <div className="mt-5 grid grid-cols-2 gap-2.5 lg:hidden">
              {[{
              icon: Calendar,
              title: 'Rezervasyon',
              desc: 'Tüm kanallar tek yerde'
            }, {
              icon: Users,
              title: 'Misafir',
              desc: 'Mutlu misafir, güçlü sadakat'
            }, {
              icon: Handshake,
              title: 'Tedarikçi',
              desc: 'Hızlı iş birliği'
            }, {
              icon: BarChart3,
              title: 'Gelir & Rapor',
              desc: 'Anlık performans'
            }, {
              icon: Boxes,
              title: 'Tek Platform',
              desc: 'Modüller tek ekranda'
            }, {
              icon: Headphones,
              title: 'Destek Talepleri',
              desc: 'Talepleri takip edin'
            }].map(c => <div key={c.title} className="flex h-full flex-col rounded-2xl border border-[rgba(75,235,230,0.22)] bg-[rgba(8,26,42,0.55)] p-3 landing-glass backdrop-blur-lg shadow-[0_8px_24px_-12px_rgba(34,211,238,0.35)]">
                  <div className="flex items-center gap-2">
                    <span className="grid h-7 w-7 shrink-0 place-items-center rounded-lg bg-cyan-400/15 text-cyan-300 ring-1 ring-cyan-400/25">
                      <c.icon className="h-3.5 w-3.5" />
                    </span>
                    <div className="truncate text-[12.5px] font-semibold text-white">{c.title}</div>
                  </div>
                  <p className="mt-1.5 line-clamp-2 text-[11px] leading-snug text-slate-300/85">{c.desc}</p>
                </div>)}
            </div>
          </motion.div>
        </div>

        {/* KPI strip */}
        <div className="mx-auto mt-14 max-w-7xl px-4 sm:px-6 lg:mt-20 lg:px-10">
          <GlassCard className="grid grid-cols-2 gap-4 p-5 sm:grid-cols-3 sm:p-6 lg:grid-cols-5">
            {kpis.map(k => <div key={k.label} className="flex items-center gap-3">
                <span className="grid h-11 w-11 place-items-center rounded-xl bg-white/[0.05] text-cyan-300 ring-1 ring-white/10">
                  <k.icon className="h-5 w-5" />
                </span>
                <div>
                  <div className="text-xl font-semibold text-white sm:text-2xl">{k.value}</div>
                  <div className="text-xs text-slate-400 sm:text-sm">{k.label}</div>
                </div>
              </div>)}
          </GlassCard>

          {/* Trust strip — enterprise/SaaS güven sinyalleri (uptime / multi-property /
              KVKK / API / channel integrations). Hero altı boşluğu kapatır ve
              hospitality OS hissi verir. */}
          <div className="mt-5 flex flex-wrap items-center justify-center gap-x-6 gap-y-3 rounded-2xl border border-white/10 bg-white/[0.025] px-5 py-4 text-[12px] text-slate-300 landing-glass backdrop-blur-xl sm:gap-x-8 sm:text-[13px]">
            <div className="inline-flex items-center gap-2">
              <Calendar className="h-4 w-4 text-cyan-300" />
              <span>Rezervasyon takvimi</span>
            </div>
            <div className="hidden h-4 w-px bg-white/10 sm:block" />
            <div className="inline-flex items-center gap-2">
              <Layers className="h-4 w-4 text-cyan-300" />
              <span>{t("cm.pages_LandingPage.\xE7oklu_tesis_y\xF6netimi")}</span>
            </div>
            <div className="hidden h-4 w-px bg-white/10 sm:block" />
            <div className="inline-flex items-center gap-2">
              <Globe className="h-4 w-4 text-cyan-300" />
              <span>{t("cm.pages_LandingPage.kanal_ota_entegrasyonlar\u0131")}</span>
            </div>
            <div className="hidden h-4 w-px bg-white/10 sm:block" />
            <div className="inline-flex items-center gap-2">
              <Zap className="h-4 w-4 text-cyan-300" />
              <span>{t("cm.pages_LandingPage.api_webhook")}</span>
            </div>
            <div className="hidden h-4 w-px bg-white/10 sm:block" />
            <div className="inline-flex items-center gap-2">
              <Lock className="h-4 w-4 text-cyan-300" />
              <span>Gizlilik politikası</span>
            </div>
            <div className="hidden h-4 w-px bg-white/10 sm:block" />
            <div className="inline-flex items-center gap-2">
              <ShieldCheck className="h-4 w-4 text-cyan-300" />
              <span>{t("cm.pages_LandingPage.audit_2fa")}</span>
            </div>
          </div>
        </div>
      </section>

      {/* ---------- MODÜLLER + SİZ HANGİSİSİNİZ ---------- */}
      <section id="moduller" className="relative py-24 sm:py-28">
        <NeonBlob className="left-[10%] top-[20%] h-[300px] w-[300px] bg-cyan-500/20 landing-glow-cyan" />
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-10">
          <div className="grid gap-10 lg:grid-cols-12">
            {/* Modules grid */}
            <div className="lg:col-span-8">
              <div className="mb-8 flex items-end justify-between gap-4">
                <h2 className="text-2xl font-semibold text-white sm:text-3xl">{t("cm.pages_LandingPage.t\xFCm_i_htiya\xE7lar\u0131n\u0131z_i_\xE7in_ak\u0131l")}</h2>
                <a href="/otel-programi/moduller/" className="inline-flex shrink-0 items-center gap-1 text-sm text-cyan-300 hover:text-cyan-200">{t("cm.pages_LandingPage.t\xFCm_mod\xFClleri_g\xF6r")}<ArrowRight className="h-4 w-4" />
                </a>
              </div>

              <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {modules.map((m, i) => <motion.div key={m.n} initial={skipEntrance ? false : {
                opacity: 0,
                y: reduce ? 0 : 16
              }} whileInView={ios ? undefined : {
                opacity: 1,
                y: 0
              }} viewport={{
                once: true,
                amount: 0.3
              }} transition={{
                duration: 0.45,
                delay: i * 0.05
              }}>
                    <GlassCard className="group relative h-full p-5 transition hover:bg-white/[0.06] hover:border-cyan-400/30">
                      <div className="mb-4 flex items-center justify-between">
                        <span className="grid h-10 w-10 place-items-center rounded-xl bg-cyan-400/10 text-cyan-300 ring-1 ring-cyan-400/20">
                          <m.icon className="h-5 w-5" />
                        </span>
                        <span className="text-2xl font-semibold text-white/30 transition group-hover:text-cyan-300/70">{m.n}</span>
                      </div>
                      <h3 className="text-base font-semibold leading-tight text-white">{m.title}</h3>
                      <p className="mt-2 text-sm leading-relaxed text-slate-400">{m.desc}</p>
                      <a href={m.href} aria-label={m.title} className="mt-5 inline-flex items-center gap-1.5 text-xs font-medium text-cyan-300 hover:text-cyan-200">{t("cm.pages_LandingPage.detaylar")}<ArrowRight className="h-3.5 w-3.5" />
                      </a>
                    </GlassCard>
                  </motion.div>)}
              </div>
            </div>

            {/* "Siz hangisisiniz?" */}
            <div className="lg:col-span-4">
              <h2 className="text-2xl font-semibold text-white sm:text-3xl">{t("cm.pages_LandingPage.siz_hangisisiniz")}</h2>
              <p className="mt-2 text-sm text-slate-400">{t("cm.pages_LandingPage.size_\xF6zel_deneyime_hemen_ba\u015Fla")}</p>

              <div className="mt-6 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-1">
                <Link to="/auth" onClick={() => setMobileOpen(false)} className="group relative overflow-hidden rounded-2xl border border-white/10 bg-gradient-to-br from-cyan-500/15 via-sky-500/10 to-indigo-500/15 p-5 text-left transition hover:border-cyan-400/40">
                  <div className="flex items-start gap-4">
                    <span className="grid h-12 w-12 place-items-center rounded-xl bg-cyan-400/15 text-cyan-300 ring-1 ring-cyan-400/30">
                      <Hotel className="h-6 w-6" />
                    </span>
                    <div className="flex-1">
                      <div className="text-base font-semibold text-white">{t("cm.pages_LandingPage.otel_giri\u015Fi")}</div>
                      <p className="mt-1 text-sm text-slate-400">{t("cm.pages_LandingPage.otel_y\xF6netim_platformumuza_eri")}</p>
                      <span className="mt-3 inline-flex h-8 w-8 items-center justify-center rounded-full bg-cyan-400 text-[#05070f] transition group-hover:translate-x-1">
                        <ArrowRight className="h-4 w-4" />
                      </span>
                    </div>
                  </div>
                </Link>

                <Link to="/tedarikci/giris" onClick={() => setMobileOpen(false)} className="group relative overflow-hidden rounded-2xl border border-white/10 bg-gradient-to-br from-indigo-500/15 via-indigo-400/10 to-cyan-500/15 p-5 text-left transition hover:border-indigo-400/40">
                  <div className="flex items-start gap-4">
                    <span className="grid h-12 w-12 place-items-center rounded-xl bg-indigo-400/15 text-indigo-300 ring-1 ring-indigo-400/30">
                      <Truck className="h-6 w-6" />
                    </span>
                    <div className="flex-1">
                      <div className="text-base font-semibold text-white">{t("cm.pages_LandingPage.tedarik\xE7i_giri\u015Fi")}</div>
                      <p className="mt-1 text-sm text-slate-400">{t("cm.pages_LandingPage.tedarik\xE7i_a\u011F\u0131m\u0131za_kat\u0131l\u0131n_i\u015F_f")}</p>
                      <span className="mt-3 inline-flex h-8 w-8 items-center justify-center rounded-full bg-indigo-400 text-[#05070f] transition group-hover:translate-x-1">
                        <ArrowRight className="h-4 w-4" />
                      </span>
                    </div>
                  </div>
                </Link>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* ---------- ÇÖZÜMLER ---------- */}
      <section id="cozumler" className="relative py-24 sm:py-28">
        <NeonBlob className="right-[5%] top-[10%] h-[360px] w-[360px] bg-indigo-500/20 landing-glow-indigo" />
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-10">
          <SectionTitle eyebrow="ÇÖZÜMLER" title={t("cm.pages_LandingPage.operasyonun_her_ad\u0131m\u0131_i\xE7in_ak\u0131")} sub="İşletmenize değer katan, kullanımı kolay ve büyümenize hazır modüllerle tanışın." />

          <div className="mt-12 grid grid-cols-1 gap-5 sm:grid-cols-2 lg:grid-cols-3">
            {content.solutions.map((s, i) => {
            const Icon = solutionIcons[i] || Layers;
            return <motion.div key={s.title || i} initial={skipEntrance ? false : {
              opacity: 0,
              y: reduce ? 0 : 16
            }} whileInView={ios ? undefined : {
              opacity: 1,
              y: 0
            }} viewport={{
              once: true,
              amount: 0.3
            }} transition={{
              duration: 0.45,
              delay: i * 0.05
            }}>
                <GlassCard className="group h-full p-6 transition hover:-translate-y-1 hover:border-cyan-400/30 hover:bg-white/[0.06]">
                  <span className="grid h-12 w-12 place-items-center rounded-xl bg-gradient-to-br from-cyan-400/20 to-indigo-500/20 text-cyan-300 ring-1 ring-white/10">
                    <Icon className="h-6 w-6" />
                  </span>
                  <h3 className="mt-5 text-lg font-semibold text-white">{s.title}</h3>
                  <p className="mt-2 text-sm leading-relaxed text-slate-400">{s.desc}</p>
                  <a href="#iletisim" className="mt-5 inline-flex items-center gap-1.5 text-sm font-medium text-cyan-300 hover:text-cyan-200">{t("cm.pages_LandingPage.detaylar\u0131_g\xF6r")}<ArrowUpRight className="h-4 w-4" />
                  </a>
                </GlassCard>
              </motion.div>;
          })}
          </div>
        </div>
      </section>

      {/* ---------- NASIL ÇALIŞIR ---------- */}
      <section id="nasil" className="relative py-24 sm:py-28">
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-10">
          <SectionTitle eyebrow="NASIL ÇALIŞIR" title={t("cm.pages_LandingPage.birka\xE7_ad\u0131mda_syroce_ile_ba\u015Fla")} sub="Kurulum kapsamını tesisinizin ihtiyaçlarına göre birlikte planlarız." />
          <div className="relative mt-14">
            <div aria-hidden className="absolute left-0 right-0 top-9 hidden h-px bg-gradient-to-r from-transparent via-cyan-400/40 to-transparent lg:block" />
            <div className="grid gap-5 lg:grid-cols-4">
              {steps.map((s, i) => <motion.div key={s.n} initial={skipEntrance ? false : {
              opacity: 0,
              y: reduce ? 0 : 16
            }} whileInView={ios ? undefined : {
              opacity: 1,
              y: 0
            }} viewport={{
              once: true,
              amount: 0.3
            }} transition={{
              duration: 0.45,
              delay: i * 0.07
            }} className="relative">
                  <div className="mb-5 grid h-[72px] w-[72px] place-items-center">
                    <div className="absolute inset-x-0 top-0 grid h-[72px] w-[72px] place-items-center rounded-2xl bg-gradient-to-br from-cyan-400 to-indigo-500 text-lg font-bold text-[#05070f] shadow-[0_10px_30px_-10px_rgba(34,211,238,0.7)]">
                      {s.n}
                    </div>
                  </div>
                  <GlassCard className="p-5 pt-12 -mt-12">
                    <h3 className="text-base font-semibold text-white">{s.title}</h3>
                    <p className="mt-2 text-sm leading-relaxed text-slate-400">{s.desc}</p>
                  </GlassCard>
                </motion.div>)}
            </div>
          </div>
        </div>
      </section>

      {/* ---------- NEDEN SYROCE ---------- */}
      <section id="neden" className="relative py-24 sm:py-28">
        <NeonBlob className="left-[20%] top-[10%] h-[340px] w-[340px] bg-cyan-500/20 landing-glow-cyan" />
        <NeonBlob className="right-[5%] bottom-[10%] h-[340px] w-[340px] bg-indigo-500/20 landing-glow-indigo" />
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-10">
          <SectionTitle eyebrow="NEDEN SYROCE" title={t("cm.pages_LandingPage.\xE7\xFCnk\xFC_karma\u015F\u0131k_i\u015Fleri_basitle\u015F")} sub="Premium görünüm değil, premium hissiyat. Operasyonun her parçası ekibinizi güçlendirsin." />

          <div className="mt-14 grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4">
            {reasons.map((r, i) => <motion.div key={r.title} initial={skipEntrance ? false : {
            opacity: 0,
            y: reduce ? 0 : 16
          }} whileInView={ios ? undefined : {
            opacity: 1,
            y: 0
          }} viewport={{
            once: true,
            amount: 0.3
          }} transition={{
            duration: 0.4,
            delay: i * 0.04
          }}>
                <GlassCard className="h-full p-5 transition hover:border-cyan-400/30 hover:bg-white/[0.06]">
                  <span className="grid h-10 w-10 place-items-center rounded-xl bg-cyan-400/10 text-cyan-300 ring-1 ring-cyan-400/20">
                    <r.icon className="h-5 w-5" />
                  </span>
                  <h3 className="mt-4 text-sm font-semibold text-white">{r.title}</h3>
                  <p className="mt-1.5 text-xs leading-relaxed text-slate-400">{r.desc}</p>
                </GlassCard>
              </motion.div>)}
          </div>
        </div>
      </section>

      {/* ---------- KİMLER İÇİN ---------- */}
      <section id="kimler" className="relative py-24 sm:py-28">
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-10">
          <SectionTitle eyebrow="KİMLER İÇİN" title={t("cm.pages_LandingPage.konaklama_hizmet_ve_tedarikte")} sub="Bir butik otelden zincire, küçük bir restorandan büyük tedarikçiye kadar Syroce ile büyüyün." />
          <div className="mt-12 grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4">
            {sectors.map(s => <GlassCard key={s.title} className="flex flex-col items-center gap-3 p-6 text-center transition hover:border-cyan-400/30 hover:bg-white/[0.06]">
                <span className="grid h-12 w-12 place-items-center rounded-xl bg-gradient-to-br from-cyan-400/20 to-indigo-500/20 text-cyan-300 ring-1 ring-white/10">
                  <s.icon className="h-6 w-6" />
                </span>
                <div className="text-sm font-medium text-white">{s.title}</div>
              </GlassCard>)}
          </div>
        </div>
      </section>

      {/* ---------- DASHBOARD ÖNİZLEME ---------- */}
      <section id="deneyim" className="relative py-24 sm:py-28">
        <NeonBlob className="left-[5%] top-[20%] h-[360px] w-[360px] bg-indigo-500/25 landing-glow-indigo" />
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-10">
          <SectionTitle eyebrow="MİSAFİR DENEYİMİ & PANEL" title={t("cm.pages_LandingPage.t\xFCm_operasyon_tek_bir_ak\u0131ll\u0131_e")} sub="Aşağıdaki temsili arayüz, gerçek tesis verisi veya performans sonucu göstermez. Ürünü canlı demoda inceleyebilirsiniz." />

          {!staticPreview && <div className="mt-12 flex flex-wrap items-center justify-center gap-2">
            {dashboardTabs.map(t => <button key={t.key} onClick={() => setActiveTab(t.key)} className={'rounded-full px-4 py-2 text-sm transition ' + (activeTab === t.key ? 'bg-gradient-to-r from-cyan-400 to-teal-300 text-[#05070f] shadow-[0_8px_30px_-10px_rgba(34,211,238,0.7)]' : 'border border-white/10 bg-white/[0.04] text-slate-300 hover:bg-white/[0.08]')}>
                {t.label}
              </button>)}
          </div>}

          {/*
            Panel önizleme (redesign 2026-05-16):
            Önceden HERO_IMG buraya "Panel önizleme" olarak basılıyordu —
            sayfanın kendi 3D otel hero görselini bir mockup gibi tekrar
            göstermek istenmiyor. Bunun yerine DOM-render mock dashboard
            (sticky topbar + KPI cards + bar chart + son aktiviteler)
            kullanılıyor. Sekme değiştikçe KPI değerleri/etiketler değişir.
           */}
          <motion.div key={activeTab} initial={skipEntrance ? false : {
          opacity: 0,
          y: reduce ? 0 : 14
        }} animate={{
          opacity: 1,
          y: 0
        }} transition={{
          duration: 0.5
        }} className="mt-8">
            <GlassCard className="overflow-hidden p-2 sm:p-3">
              <div className="overflow-hidden rounded-[1.4rem] border border-white/10 bg-gradient-to-b from-[#0a1828] via-[#0b1a2e] to-[#070f1c]">
                {/* Mock topbar */}
                <div className="flex items-center justify-between border-b border-white/10 bg-white/[0.03] px-4 py-2.5">
                  <div className="flex items-center gap-2">
                    <span className="grid h-7 w-7 place-items-center rounded-md bg-gradient-to-br from-cyan-400 to-teal-300 text-[11px] font-bold text-[#05070f]">S</span>
                    <span className="text-sm font-semibold text-white">{content.brandName} · {dashboardTabs.find(t => t.key === activeTab)?.label}</span>
                  </div>
                  <span className="rounded-full border border-cyan-400/30 bg-cyan-400/10 px-2 py-0.5 text-[10px] text-cyan-300">Temsili ekran</span>
                </div>

                {/* Mock KPI row — sekme bazlı */}
                <div className="grid grid-cols-2 gap-2 p-3 sm:grid-cols-4 sm:gap-3 sm:p-4">
                  {(() => {
                  const kpiByTab = {
                    rez: [{
                      label: 'Bugün Giriş',
                      value: '24',
                      trend: '',
                      icon: Calendar
                    }, {
                      label: 'Bugün Çıkış',
                      value: '18',
                      trend: '',
                      icon: ArrowUpRight
                    }, {
                      label: 'Açık Rezervasyon',
                      value: '142',
                      trend: '',
                      icon: Layers
                    }, {
                      label: 'Doluluk',
                      value: '%83',
                      trend: '',
                      icon: BarChart3
                    }],
                    occ: [{
                      label: 'Doluluk',
                      value: '%83',
                      trend: '',
                      icon: BarChart3
                    }, {
                      label: 'Müsait Oda',
                      value: '17',
                      trend: '',
                      icon: LayoutGrid
                    }, {
                      label: 'Geç Çıkış',
                      value: '4',
                      trend: '',
                      icon: RefreshCw
                    }, {
                      label: 'No-Show Risk',
                      value: '%6',
                      trend: '',
                      icon: ShieldCheck
                    }],
                    req: [{
                      label: 'Açık Talep',
                      value: '11',
                      trend: '',
                      icon: Headphones
                    }, {
                      label: 'Takip Edilen',
                      value: 'Talep',
                      trend: '',
                      icon: ShieldCheck
                    }, {
                      label: 'Ortalama Süre',
                      value: '12 dk',
                      trend: '',
                      icon: Zap
                    }, {
                      label: 'VIP',
                      value: '3',
                      trend: '',
                      icon: Star
                    }],
                    rev: [{
                      label: 'Günlük Gelir',
                      value: '₺184k',
                      trend: '',
                      icon: BarChart3
                    }, {
                      label: 'ADR',
                      value: '₺3.2k',
                      trend: '',
                      icon: ArrowUpRight
                    }, {
                      label: 'RevPAR',
                      value: '₺2.6k',
                      trend: '',
                      icon: Sparkles
                    }, {
                      label: 'Upsell',
                      value: '%18',
                      trend: '',
                      icon: Layers
                    }],
                    sup: [{
                      label: 'Açık Sipariş',
                      value: '37',
                      trend: '',
                      icon: Boxes
                    }, {
                      label: 'Bekleyen Teklif',
                      value: '12',
                      trend: '',
                      icon: Handshake
                    }, {
                      label: 'Tedarikçi',
                      value: '128',
                      trend: '',
                      icon: Truck
                    }, {
                      label: 'Bu Ay Tasarruf',
                      value: '%11',
                      trend: '',
                      icon: BarChart3
                    }]
                  };
                  const k = kpiByTab[activeTab] || kpiByTab.rez;
                  return k.map(kpi => <div key={kpi.label} className="rounded-xl border border-white/10 bg-white/[0.03] p-3">
                        <div className="flex items-center justify-between">
                          <span className="grid h-7 w-7 place-items-center rounded-md bg-cyan-400/15 text-cyan-300">
                            <kpi.icon className="h-3.5 w-3.5" />
                          </span>
                          <span className="text-[9px] text-slate-500">Örnek</span>
                        </div>
                        <div className="mt-2 text-lg font-semibold text-white">{kpi.value}</div>
                        <div className="text-[10px] text-slate-400">{kpi.label}</div>
                      </div>);
                })()}
                </div>

                {/* Mock chart strip */}
                <div className="border-t border-white/10 bg-white/[0.02] px-4 py-4">
                  <div className="mb-2 flex items-center justify-between">
                    <span className="text-[11px] font-medium uppercase tracking-wider text-slate-400">{t("cm.pages_LandingPage.son_7_g\xFCn")}</span>
                    <span className="text-[11px] text-cyan-300">{t("cm.pages_LandingPage.detay")}</span>
                  </div>
                  <div className="flex items-end gap-1.5 sm:gap-2">
                    {[{
                    day: 'Pzt',
                    h: 42
                  }, {
                    day: 'Sal',
                    h: 58
                  }, {
                    day: 'Çar',
                    h: 71
                  }, {
                    day: 'Per',
                    h: 55
                  }, {
                    day: 'Cum',
                    h: 83
                  }, {
                    day: 'Cmt',
                    h: 68
                  }, {
                    day: 'Paz',
                    h: 91
                  }].map(b => <div key={b.day} className="flex flex-1 flex-col items-center gap-1">
                        <div className="w-full rounded-t-md bg-gradient-to-t from-cyan-500/80 to-teal-300" style={{
                      height: `${b.h * 0.7}px`
                    }} />
                        <span className="text-[9px] text-slate-500">{b.day}</span>
                      </div>)}
                  </div>
                </div>
              </div>

              <div className="mt-3 flex items-center justify-between gap-3 px-3 pb-3">
                <p className="text-sm text-slate-300">
                  {dashboardTabs.find(t => t.key === activeTab)?.desc}
                </p>
                <Link to="/auth" onClick={() => setMobileOpen(false)} className="hidden items-center gap-1 text-sm font-medium text-cyan-300 hover:text-cyan-200 sm:inline-flex">{t("cm.pages_LandingPage.paneli_a\xE7")}<ArrowRight className="h-4 w-4" />
                </Link>
              </div>
            </GlassCard>
          </motion.div>
        </div>
      </section>

      {/* ---------- TEDARİKÇİ ---------- */}
      <section id="tedarikci" className="relative py-24 sm:py-28">
        <NeonBlob className="right-[10%] top-[10%] h-[360px] w-[360px] bg-indigo-500/15 landing-glow-indigo" />
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-10">
          <div className="grid items-center gap-12 lg:grid-cols-12">
            <div className="lg:col-span-6">
              <SectionTitle eyebrow="TEDARİKÇİ AĞI" title={t("cm.pages_LandingPage.tedarik\xE7iler_i\xE7in_yeni_nesil_i")} sub="İşletmelere ürün ve hizmet sunan tedarikçiler, kendi panellerinden siparişleri, teklifleri ve talepleri tek yerden yönetir." center={false} />

              <ul className="mt-8 space-y-3">
                {supplierBenefits.map(b => <li key={b} className="flex items-start gap-3 text-slate-200">
                    <span className="mt-0.5 grid h-6 w-6 shrink-0 place-items-center rounded-full bg-cyan-400/15 text-cyan-300">
                      <Check className="h-3.5 w-3.5" />
                    </span>
                    {b}
                  </li>)}
              </ul>

              <div className="mt-8 flex flex-wrap gap-3">
                <Link to="/tedarikci/giris" onClick={() => setMobileOpen(false)} className="inline-flex items-center gap-2 rounded-full bg-gradient-to-r from-indigo-400 to-cyan-400 px-5 py-3 text-sm font-semibold text-[#05070f] shadow-[0_10px_30px_-10px_rgba(99,102,241,0.7)] transition hover:translate-y-[-1px]">{t("cm.pages_LandingPage.tedarik\xE7i_giri\u015Fi")}<ArrowRight className="h-4 w-4" />
                </Link>
                <a href="#iletisim" className="inline-flex items-center gap-2 rounded-full border border-white/15 bg-white/[0.04] px-5 py-3 text-sm font-semibold text-white transition hover:bg-white/[0.08]">{t("cm.pages_LandingPage.tedarik\xE7i_olarak_ba\u015Fvur")}</a>
              </div>
            </div>

            <div className="lg:col-span-6">
              <div className="relative">
                <div className="absolute -inset-4 rounded-[2rem] bg-gradient-to-br from-indigo-500/30 via-fuchsia-500/15 to-cyan-500/20 landing-glow blur-2xl" aria-hidden />
                <GlassCard className="relative grid grid-cols-2 gap-3 p-5">
                  {[{
                  icon: Send,
                  label: 'Sipariş takibi',
                  value: 'Tek panel'
                }, {
                  icon: Handshake,
                  label: 'Teklif yönetimi',
                  value: 'Tek panel'
                }, {
                  icon: Hotel,
                  label: 'İşletme ağı',
                  value: 'B2B'
                }, {
                  icon: BarChart3,
                  label: 'Raporlama',
                  value: 'Görünüm'
                }].map(c => <div key={c.label} className="rounded-xl border border-white/10 bg-white/[0.03] p-4">
                      <span className="grid h-9 w-9 place-items-center rounded-lg bg-indigo-400/15 text-indigo-300 ring-1 ring-indigo-400/20">
                        <c.icon className="h-4 w-4" />
                      </span>
                      <div className="mt-3 text-xs text-slate-400">{c.label}</div>
                      <div className="text-xl font-semibold text-white">{c.value}</div>
                    </div>)}
                  <div className="col-span-2 rounded-xl border border-white/10 bg-gradient-to-br from-cyan-500/10 to-indigo-500/10 p-4">
                    <div className="flex items-center justify-between">
                      <div>
                        <div className="text-xs text-slate-400">{t("cm.pages_LandingPage.bu_hafta")}</div>
                        <div className="text-base font-semibold text-white">Tedarik akışını tek yerden takip edin</div>
                      </div>
                      <span className="grid h-10 w-10 place-items-center rounded-lg bg-emerald-400/15 text-emerald-300">
                        <BarChart3 className="h-5 w-5" />
                      </span>
                    </div>
                  </div>
                </GlassCard>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* ---------- DEMODA GÖRÜLECEK AKIŞLAR ---------- */}
      <section id="hakkimizda" className="relative py-24 sm:py-28">
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-10">
          <SectionTitle eyebrow="CANLI DEMODA" title="Kendi otelinizin akışını birlikte değerlendirelim" sub="Aşağıdaki senaryoları gerçek ürün üzerinde gösterebiliriz. Bu alanlar müşteri yorumu veya sonuç garantisi değildir." />
          <div className="mt-12 grid gap-5 lg:grid-cols-3">
            {demoWorkflows.map(item => <GlassCard key={item.title} className="h-full p-6">
              <item.icon className="h-7 w-7 text-cyan-300" />
              <h3 className="mt-4 text-lg font-semibold text-white">{item.title}</h3>
              <p className="mt-2 text-sm leading-relaxed text-slate-300">{item.text}</p>
            </GlassCard>)}
          </div>
          <div className="mt-8 text-center"><a href={demoHref} className="inline-flex rounded-full bg-cyan-400 px-6 py-3 text-sm font-semibold text-[#05070f]">Demo Talep Et</a></div>
        </div>
      </section>

      {/* ---------- SSS ---------- */}
      <section id="sss" className="relative py-24 sm:py-28">
        <div className="mx-auto max-w-4xl px-4 sm:px-6 lg:px-10">
          <SectionTitle eyebrow="SIK SORULAN SORULAR" title={t("cm.pages_LandingPage.akl\u0131n\u0131zdaki_ilk_sorulara_h\u0131zl\u0131")} />
          <div className="mt-10 space-y-3">
            {content.faqs.map((f, i) => {
            if (staticPreview) {
              return <GlassCard key={f.q} className="overflow-hidden">
                <details open={i === 0}>
                  <summary className="cursor-pointer px-5 py-4 text-sm font-medium text-white sm:text-base">{f.q}</summary>
                  <p className="px-5 pb-5 text-sm leading-relaxed text-slate-300">{f.a}</p>
                </details>
              </GlassCard>;
            }
            const open = openFaq === i;
            return <GlassCard key={f.q} className="overflow-hidden">
                  <button onClick={() => setOpenFaq(open ? -1 : i)} className="flex w-full items-center justify-between gap-4 px-5 py-4 text-left">
                    <span className="text-sm font-medium text-white sm:text-base">{f.q}</span>
                    <span className={'grid h-8 w-8 shrink-0 place-items-center rounded-full bg-white/[0.04] text-cyan-300 ring-1 ring-white/10 transition ' + (open ? 'rotate-180' : '')}>
                      <ChevronDown className="h-4 w-4" />
                    </span>
                  </button>
                  <motion.div initial={false} animate={{
                height: open ? 'auto' : 0,
                opacity: open ? 1 : 0
              }} transition={{
                duration: 0.3
              }} className="overflow-hidden">
                    <div className="px-5 pb-5 text-sm leading-relaxed text-slate-300">{f.a}</div>
                  </motion.div>
                </GlassCard>;
          })}
          </div>
        </div>
      </section>

      {/* ---------- İLETİŞİM ---------- */}
      <section id="iletisim" className="relative py-24 sm:py-28">
        <NeonBlob className="left-[10%] top-[10%] h-[360px] w-[360px] bg-cyan-500/20 landing-glow-cyan" />
        <NeonBlob className="right-[10%] bottom-[10%] h-[360px] w-[360px] bg-indigo-500/20 landing-glow-indigo" />

        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-10">
          <div className="grid gap-10 lg:grid-cols-12">
            <div className="lg:col-span-5">
              <SectionTitle eyebrow="İLETİŞİM" title={t("cm.pages_LandingPage.i_\u015Fletmenizi_daha_kolay_y\xF6netm")} sub="Tesisinizin ihtiyaçlarını konuşmak için demo talebi bırakın. Kurulum ve entegrasyon kapsamını birlikte değerlendirelim." center={false} />
              <div className="mt-8 space-y-3">
                <div className="flex items-center gap-3 text-slate-300">
                  <span className="grid h-10 w-10 place-items-center rounded-xl bg-cyan-400/10 text-cyan-300 ring-1 ring-cyan-400/20">
                    <Phone className="h-4 w-4" />
                  </span>
                  {content.contact.phone}
                </div>
                <div className="flex items-center gap-3 text-slate-300">
                  <span className="grid h-10 w-10 place-items-center rounded-xl bg-cyan-400/10 text-cyan-300 ring-1 ring-cyan-400/20">
                    <Mail className="h-4 w-4" />
                  </span>
                  {content.contact.email}
                </div>
                <div className="flex items-center gap-3 text-slate-300">
                  <span className="grid h-10 w-10 place-items-center rounded-xl bg-cyan-400/10 text-cyan-300 ring-1 ring-cyan-400/20">
                    <MapPin className="h-4 w-4" />
                  </span>
                  {content.contact.address}
                </div>
              </div>
              <div className="mt-8 flex flex-wrap gap-3">
                <Link to="/auth" onClick={() => setMobileOpen(false)} className="inline-flex items-center gap-2 rounded-full bg-gradient-to-r from-cyan-400 to-teal-300 px-5 py-3 text-sm font-semibold text-[#05070f]">
                  <LogIn className="h-4 w-4" />{t("cm.pages_LandingPage.m\xFC\u015Fteri_giri\u015Fi")}</Link>
                <Link to="/tedarikci/giris" onClick={() => setMobileOpen(false)} className="inline-flex items-center gap-2 rounded-full border border-white/15 bg-white/[0.04] px-5 py-3 text-sm font-semibold text-white">
                  <Users className="h-4 w-4" />{t("cm.pages_LandingPage.tedarik\xE7i_giri\u015Fi")}</Link>
              </div>
            </div>

            <div className="lg:col-span-7">
              <GlassCard className="p-6 sm:p-8">
                {staticPreview
                  ? <a href={demoHref} className="font-semibold text-cyan-200 underline underline-offset-4">Demo Talep Et</a>
                  : <MarketingContactForm />}
              </GlassCard>
            </div>
          </div>
        </div>
      </section>

      {/* ---------- FOOTER ---------- */}
      <footer className="relative border-t border-white/10 bg-[#04060c]/80 pt-16">
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-10">
          <div className="grid gap-10 lg:grid-cols-12">
            <div className="lg:col-span-4">
              <a href="#top" className="flex items-center gap-2.5">
                <img src="/syroce-circle-256.webp" srcSet="/syroce-circle-256.webp 1x, /syroce-circle-512.webp 2x" alt="Syroce" width={40} height={40} loading="lazy" decoding="async" className="h-10 w-10 rounded-full shadow-[0_0_28px_rgba(34,211,238,0.35)] ring-1 ring-white/15" />
                <div>
                  <div className="text-lg font-bold tracking-tight text-white">{content.brandName}</div>
                  <div className="text-[10px] uppercase tracking-[0.18em] text-cyan-300/70">{t("cm.pages_LandingPage.hospitality_os")}</div>
                </div>
              </a>
              <p className="mt-4 max-w-sm text-sm leading-relaxed text-slate-400">{t("cm.pages_LandingPage.otelinizi_operasyonlar\u0131n\u0131z\u0131_ve")}</p>
              <div className="mt-5 flex flex-wrap items-center gap-x-4 gap-y-2 text-xs text-slate-500">
                <a href="/privacy-policy" className="inline-flex items-center gap-1.5 hover:text-slate-300"><Lock className="h-3.5 w-3.5" />Gizlilik politikası</a>
                <a href="/otel-programi" className="inline-flex items-center gap-1.5 hover:text-slate-300"><Calendar className="h-3.5 w-3.5" />Otel yönetim programı</a>
              </div>
            </div>

            <FooterCol title={t("cm.pages_LandingPage.\xFCr\xFCn")} items={[{
            label: 'Modüller',
            href: '#moduller'
          }, {
            label: 'Çözümler',
            href: '#cozumler'
          }, {
            label: 'Misafir Deneyimi',
            href: '#deneyim'
          }, {
            label: 'Tedarik ve Satın Alma',
            href: '#tedarikci'
          }, {
            label: 'Çoklu Tesis',
            href: '#cozumler'
          }]} />
            <FooterCol title={t("cm.pages_LandingPage.geli\u015Ftiriciler")} items={[{
            label: 'API & Webhook',
            href: '#iletisim'
          }, {
            label: 'Entegrasyonlar',
            href: '#cozumler'
          }, {
            label: 'Channel Manager',
            href: '#cozumler'
          }, {
            label: 'OTA Bağlantıları',
            href: '#cozumler'
          }]} />
            <FooterCol title={t("cm.pages_LandingPage.g\xFCven")} items={[{
            label: 'Gizlilik Politikası',
            href: '/privacy-policy'
          }]} />
            <FooterCol title={t("cm.pages_LandingPage.\u015Firket")} items={[{
            label: 'Canlı Demoda',
            href: '#hakkimizda'
          }, {
            label: 'İletişim',
            href: '#iletisim'
          }, {
            label: 'SSS',
            href: '#sss'
          }, {
            label: 'Demo Talep',
            href: demoHref
          }, {
            label: 'Müşteri Girişi',
            href: '/auth'
          }, {
            label: 'Acente Girişi',
            href: '/acente-girisi'
          }, {
            label: 'Tedarikçi Girişi',
            href: '/tedarikci/giris'
          }]} />
          </div>

          <div className="mt-12 flex flex-col items-center justify-between gap-4 border-t border-white/10 py-6 text-xs text-slate-500 sm:flex-row">
            <div>© {new Date().getFullYear()} {content.brandName}{t("cm.pages_LandingPage._t\xFCm_haklar\u0131_sakl\u0131d\u0131r")}</div>
            <div className="flex items-center gap-4">
              <a href="/privacy-policy" className="hover:text-slate-300">{t("cm.pages_LandingPage.gizlilik")}</a>
              {!staticPreview && <button type="button" onClick={() => window.dispatchEvent(new Event('syroce:marketing-preferences'))} className="hover:text-slate-300">Analitik Tercihi</button>}
              <a href="#iletisim" className="hover:text-slate-300">{t("cm.pages_LandingPage.i_leti\u015Fim")}</a>
            </div>
          </div>
        </div>
      </footer>
    </div>;
};
const FooterCol = ({
  title,
  items
}) => <div className="lg:col-span-2">
    <div className="text-sm font-semibold text-white">{title}</div>
    <ul className="mt-4 space-y-2.5">
      {items.map(it => <li key={it.label}>
          <a href={it.href} className="text-sm text-slate-400 transition hover:text-cyan-300">
            {it.label}
          </a>
        </li>)}
    </ul>
  </div>;
export default LandingPage;
