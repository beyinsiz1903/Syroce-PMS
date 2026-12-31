import React from 'react';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import PmsBuyingGuide from './PmsBuyingGuide';

const setCounts = (rooms, users) => {
  fireEvent.change(screen.getByRole('spinbutton', { name: 'Oda sayısı', exact: true }), { target: { value: rooms } });
  fireEvent.change(screen.getByRole('spinbutton', { name: 'Kullanıcı hesabı sayısı' }), { target: { value: users } });
};

describe('Otel PMS paket seçimi', () => {
  afterEach(cleanup);

  it.each([
    ['8', '2', 'Mini'],
    ['15', '3', 'Mini'],
    ['16', '2', 'Basic'],
    ['8', '4', 'Basic'],
    ['30', '6', 'Basic'],
    ['30', '7', 'Profesyonel'],
    ['31', '4', 'Profesyonel'],
    ['80', '15', 'Profesyonel'],
    ['80', '16', 'Profesyonel'],
    ['81', '15', 'Kurumsal'],
    ['500', '60', 'Kurumsal'],
  ])('seçilen %s oda ve %s kullanıcı için %s önerir', (rooms, users, plan) => {
    render(<PmsBuyingGuide />);
    setCounts(rooms, users);
    const link = within(screen.getByRole('status')).getByRole('link', { name: plan });
    expect(document.querySelector(link.getAttribute('href'))).toHaveTextContent(plan);
  });

  it('birden fazla tesise geçildiğinde Kurumsal paketi önerir', () => {
    render(<PmsBuyingGuide />);
    setCounts('8', '2');
    fireEvent.click(screen.getByRole('checkbox', { name: 'Birden fazla tesisi yönetiyorum' }));
    expect(within(screen.getByRole('status')).getByRole('link', { name: 'Kurumsal' })).toHaveAttribute('href', '#paket-kurumsal');
  });

  it('eksik, kesirli veya sıfır oda sayısıyla bir paket önermez', () => {
    render(<PmsBuyingGuide />);
    const result = within(screen.getByRole('status'));
    for (const rooms of ['', '0', '8.5']) {
      setCounts(rooms, '2');
      expect(result.queryByRole('link')).toBeNull();
    }
  });
});
