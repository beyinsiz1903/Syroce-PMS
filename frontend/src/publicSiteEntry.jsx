import React from 'react';
import { createRoot } from 'react-dom/client';
import { createPath, Router } from 'react-router-dom';
import LandingPage from '@/pages/LandingPage';
import '@/index.css';

// The public site has no client-side routes. Links are ordinary page loads, so
// sign-in addresses reach the redirects in public-site/_redirects.
const href = to => (typeof to === 'string' ? to : createPath(to));
const navigator = {
  createHref: href,
  push: to => window.location.assign(href(to)),
  replace: to => window.location.replace(href(to)),
  go: delta => window.history.go(delta),
};

createRoot(document.getElementById('root')).render(
  <Router location={window.location} navigator={navigator}>
    <LandingPage />
  </Router>,
);
