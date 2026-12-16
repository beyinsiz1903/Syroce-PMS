// Runs on prerendered product pages; the anchor works unmodified without JS.
(() => {
  const links = document.querySelectorAll('a[data-demo-attribution]');
  if (!links.length) return;
  const incoming = new URLSearchParams(window.location.search);
  const outgoing = new URLSearchParams();
  // Share only existing lead fields, not arbitrary query strings or referrers.
  for (const key of ['utm_source', 'utm_medium', 'utm_campaign']) {
    const value = incoming.get(key);
    if (value) outgoing.set(key, value.slice(0, 120));
  }
  outgoing.set('landing_path', window.location.pathname);
  for (const link of links) {
    link.setAttribute('href', '/otel-programi?' + outgoing.toString() + '#demo');
  }
})();
