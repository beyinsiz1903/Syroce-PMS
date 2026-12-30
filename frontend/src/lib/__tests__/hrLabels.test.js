import { describe, expect, it } from 'vitest';
import { deptLabel, formatLeaveDays, leaveDayNote } from '@/lib/hrLabels';

describe('hrLabels', () => {
  it('translates stored department codes and keeps custom names', () => {
    expect(deptLabel('front_desk')).toBe('Resepsiyon');
    expect(deptLabel('unknown')).toBe('Departman belirtilmemiş');
    expect(deptLabel('Animasyon')).toBe('Animasyon');
    expect(deptLabel('')).toBe('—');
  });

  it('formats half days and notes calendar days only when they differ', () => {
    expect(formatLeaveDays(1.5)).toBe('1,5');
    expect(leaveDayNote({ total_days: 7, chargeable_days: 1.5 })).toBe('7 takvim günü');
    expect(leaveDayNote({ total_days: 2, chargeable_days: 2 })).toBe('');
    expect(leaveDayNote({ total_days: 2 })).toBe('');
  });
});
