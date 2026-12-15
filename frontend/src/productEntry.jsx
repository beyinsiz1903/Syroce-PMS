import React from 'react';
import { createRoot, hydrateRoot } from 'react-dom/client';
import HotelPmsLandingPage from '@/pages/HotelPmsLandingPage';
import '@/index.css';

const root = document.getElementById('root');
const page = <HotelPmsLandingPage />;

if (root.firstElementChild) {
  hydrateRoot(root, page);
} else {
  createRoot(root).render(page);
}
