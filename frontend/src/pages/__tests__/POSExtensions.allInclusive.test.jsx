import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AllInclusiveTab } from '../POSExtensions';

const jsonResponse = body => ({ ok: true, status: 200, json: async () => body });

describe('All-inclusive rule categories', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('offers menu categories as checkboxes and saves the ticked ones', async () => {
    const fetchMock = vi.fn(async (path, opts = {}) => {
      if (path.endsWith('/categories')) return jsonResponse({ categories: ['drinks', 'snacks'] });
      if (path.endsWith('/rules') && opts.method === 'POST') return jsonResponse({ id: 'r1' });
      return jsonResponse({ rules: [] });
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<AllInclusiveTab />);
    const drinks = await screen.findByTestId('all-inclusive-category-drinks');
    expect(screen.getByTestId('all-inclusive-category-snacks')).toBeInTheDocument();
    expect(screen.queryByPlaceholderText('drinks, snacks')).not.toBeInTheDocument();

    fireEvent.click(drinks);
    fireEvent.click(screen.getAllByRole('button', { name: 'Kaydet' })[0]);

    await waitFor(() => {
      const post = fetchMock.mock.calls.find(([path, opts]) => path.endsWith('/rules') && opts?.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(post[1].body).categories).toEqual(['drinks']);
    });
  });

  it('explains what to do when the menu has no categories', async () => {
    vi.stubGlobal('fetch', vi.fn(async path => jsonResponse(path.endsWith('/categories') ? { categories: [] } : { rules: [] })));
    render(<AllInclusiveTab />);
    expect(await screen.findByTestId('all-inclusive-categories-empty')).toBeInTheDocument();
  });
});
