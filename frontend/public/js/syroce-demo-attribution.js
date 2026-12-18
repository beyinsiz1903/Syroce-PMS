// Runs on prerendered product pages; the anchor works unmodified without JS.
(() => {
  const links = document.querySelectorAll('a[data-demo-attribution]');
  const pricingLinks = document.querySelectorAll('a[href="/otel-programi/fiyatlar/"]');
  if (!links.length && !pricingLinks.length) return;
  const incoming = new URLSearchParams(window.location.search);
  const outgoing = new URLSearchParams();
  // Share only existing lead fields, not arbitrary query strings or referrers.
  for (const key of ['utm_source', 'utm_medium', 'utm_campaign']) {
    const value = incoming.get(key);
    if (value) outgoing.set(key, value.slice(0, 120));
  }
  const isResource = path => path && path.length <= 200
    && /^\/otel-programi(?:(?:\/[a-z0-9-]+)+\/?)?$/.test(path);
  const firstPath = incoming.get('landing_path');
  const landingPath = isResource(firstPath) ? firstPath : window.location.pathname;
  if (isResource(landingPath)) outgoing.set('landing_path', landingPath);

  for (const link of pricingLinks) {
    link.setAttribute('href', '/otel-programi/fiyatlar/?' + outgoing.toString());
  }
  for (const link of links) {
    link.setAttribute('href', '/otel-programi?' + outgoing.toString() + '#demo');
  }
})();
