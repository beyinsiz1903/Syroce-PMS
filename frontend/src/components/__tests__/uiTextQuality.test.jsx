import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import tr from '@/locales/tr.json';
import MaintenanceDialog from '@/components/pms/MaintenanceDialog';
import { matchPreferenceOption } from '@/components/pms/GuestPreferences';

const lookup = (key) => key.split('.').reduce((node, part) => node?.[part], tr);

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }));
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key, fallback) => lookup(key) ?? fallback ?? key }),
  initReactI18next: { type: '3rdParty', init: () => {} },
}));
vi.mock('@/utils/interfaceLabel', () => ({
  interfaceLabel: (key, fallback) => lookup(key) ?? fallback,
}));

afterEach(cleanup);

const localesDir = join(process.cwd(), 'src', 'locales');
const locales = readdirSync(localesDir).filter((name) => name.endsWith('.json'));

describe('çeviri dosyaları', () => {
  it.each(locales)('%s çeviri yerine sunucu hata sayfası metni içermez', (name) => {
    expect(readFileSync(join(localesDir, name), 'utf8')).not.toMatch(/Error 500 \(Server/);
  });

  it('oda oluşturma ve personel başlıklarının Türkçesi var', () => {
    expect(tr.pms.createRoom).toBe('Oda oluştur');
    expect(tr.cm.pages_ShiftPlannerPage.personel_baslik).toBe('Personel');
  });
});

describe('sayaçlı başlıklar', () => {
  it('çeviri "(" ile bitiyorsa ekran ikinci bir parantez açmaz', () => {
    const files = ['components/FeedbackSystem.jsx', 'components/pms/LaundryTab.jsx', 'components/pms/CashierTab.jsx', 'pages/SalesCRM.jsx'];
    const doubled = files.flatMap((file) => {
      const source = readFileSync(join(process.cwd(), 'src', file), 'utf8');
      return [...source.matchAll(/t\(['"](cm\.[^'"]+)['"]\)\} \(/g)]
        .filter((match) => String(lookup(match[1]) ?? '').trimEnd().endsWith('('))
        .map((match) => `${file}: ${match[1]}`);
    });
    expect(doubled).toEqual([]);
  });
});

describe('arıza kaydı penceresi', () => {
  it('Türkçe arayüzde İngilizce metin göstermez', () => {
    render(<MaintenanceDialog open onClose={() => {}} maintenanceForm={{}} setMaintenanceForm={() => {}} />);
    expect(screen.getByText('Sorun türü')).toBeInTheDocument();
    expect(screen.getByText('Sorun türünü seçin')).toBeInTheDocument();
    expect(screen.getByPlaceholderText('Sorunu kısaca yazın')).toBeInTheDocument();
    expect(screen.queryByText(/issue|select/i)).not.toBeInTheDocument();
  });
});

describe('misafir tercihleri', () => {
  it('eski, Türkçe harfsiz kaydedilmiş tercihi doğru yazılmış seçenekle eşler', () => {
    expect(matchPreferenceOption(['Yumuşak', 'Sert'], 'Yumusak')).toBe('Yumuşak');
    expect(matchPreferenceOption(['İçmez', 'İçer (Dış Alan)'], 'Icer (Dis Alan)')).toBe('İçer (Dış Alan)');
    expect(matchPreferenceOption(['Asansörden Uzak'], 'Asansordan Uzak')).toBe('Asansörden Uzak');
  });

  it('listede olmayan kaydı değiştirmez, boş kaydı boş bırakır', () => {
    expect(matchPreferenceOption(['Sert'], 'Kaz tüyü')).toBe('Kaz tüyü');
    expect(matchPreferenceOption(['Sert'], undefined)).toBe('');
  });
});
