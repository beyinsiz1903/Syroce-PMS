import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import axios from 'axios';
import NotificationBell from '../NotificationBell';

vi.mock('axios', () => ({ default: { get: vi.fn(), put: vi.fn(), post: vi.fn() } }));
const Location = () => { const location = useLocation(); return <output data-testid="location">{location.pathname}{location.search}</output>; };
const user = { id: 'root', role: 'super_admin' };
const quote = { id: 'module-quote:q', request_id: 'q', type: 'module_quote_request', title: 'Modül teklif talebi', message: 'Kartepe · POS', read: false, action_url: '/admin/module-requests?request=q' };

describe('Platform sales notifications', () => {
  beforeEach(() => {
    vi.resetAllMocks(); sessionStorage.clear(); localStorage.clear();
    axios.get.mockImplementation(async url => url.includes('quote-requests/inbox')
      ? { data: { notifications: [quote], unread_count: 1, open_count: 2, new_count: 1 } }
      : { data: { notifications: [], unread_count: 0 } });
    axios.put.mockResolvedValue({ data: {} }); axios.post.mockResolvedValue({ data: {} });
  });
  afterEach(() => { sessionStorage.clear(); localStorage.clear(); });

  it('shows a badge, acknowledges the quote separately, and deep-links to its queue record', async () => {
    render(<MemoryRouter><NotificationBell user={user} /><Location /></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: 'Bildirimler: 1 okunmamış' }));
    expect(await screen.findByText('Kartepe · POS')).toBeInTheDocument();
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/module-store/admin/quote-requests/acknowledge', { request_ids: ['q'] }));
    expect(screen.getByRole('button', { name: /Satış ve modül taleplerini aç \(2 açık\)/ })).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('notification-item-module-quote:q'));
    expect(screen.getByTestId('location')).toHaveTextContent('/admin/module-requests?request=q');
  });

  it('opens a staff recipient’s saved order and rereads the receipt after explicit acknowledgement', async () => {
    const notification = { id: 'mice-document:d', type: 'mice_document', title: 'Banket BEO v2', action_url: '/app/mice?event_id=e' };
    const order = { name: 'QA banket', pax: 10, resources: [], spaces: [] };
    axios.get.mockImplementation(async url => url.startsWith('/notifications/list')
      ? { data: { notifications: [notification], unread_count: 0 } }
      : { data: { order, changes: [], current: true, number: 2, event_id: 'e', document_id: 'v2',
        acknowledged_at: axios.post.mock.calls.length ? '2026-12-03T16:00:00Z' : null } });
    render(<MemoryRouter><NotificationBell user={{ role: 'staff' }} /><Location /></MemoryRouter>);
    fireEvent.click(screen.getByRole('button', { name: 'Bildirimleri aç' }));
    fireEvent.click(await screen.findByTestId('notification-item-mice-document:d'));
    expect(await screen.findByText('Banket emri v2 · QA banket')).toBeInTheDocument();
    expect(axios.get).toHaveBeenCalledWith('/mice/document-deliveries/mice-document%3Ad');
    expect(axios.post).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Belgeyi inceledim / teslim aldım' }));
    expect(await screen.findByText(/Teslim alındı ·/)).toBeInTheDocument();
    expect(axios.post).toHaveBeenCalledWith('/mice/events/e/documents/v2/acknowledge');
  });

  it('never requests platform sales data for hotel users', async () => {
    render(<MemoryRouter><NotificationBell user={{ id: 'hotel', role: 'admin' }} /></MemoryRouter>);
    await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/notifications/list?limit=20', expect.anything()));
    expect(axios.get.mock.calls.some(([url]) => url.includes('quote-requests'))).toBe(false);
  });

  it('keeps the queue link and an explicit failure when the sales inbox cannot be read', async () => {
    axios.get.mockImplementation(async url => {
      if (url.includes('quote-requests')) throw new Error('offline');
      return { data: { notifications: [], unread_count: 0 } };
    });
    render(<MemoryRouter><NotificationBell user={user} /></MemoryRouter>);
    fireEvent.click(screen.getByRole('button', { name: 'Bildirimleri aç' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Satış talepleri alınamadı');
    expect(screen.getByRole('button', { name: 'Satış ve modül taleplerini aç' })).toBeInTheDocument();
  });
});
