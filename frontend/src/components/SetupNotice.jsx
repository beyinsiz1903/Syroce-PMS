import { Settings } from 'lucide-react';

/**
 * Kurulumu tamamlanmamış modüllerde "ne eksik, nereden ayarlanır, şimdi ne
 * çalışıyor" bilgisini aynı biçimde gösterir.
 */
export default function SetupNotice({ title, missing = [], where, now, children, testId = 'setup-notice' }) {
  return (
    <div
      role="status"
      data-testid={testId}
      className="rounded-lg border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900"
    >
      <p className="flex items-center gap-2 font-semibold">
        <Settings className="h-4 w-4 shrink-0" aria-hidden="true" /> {title}
      </p>
      <dl className="mt-2 space-y-1">
        {missing.length > 0 && (
          <div>
            <dt className="inline font-medium">Eksik olan: </dt>
            <dd className="inline">{missing.join(', ')}</dd>
          </div>
        )}
        {where && (
          <div>
            <dt className="inline font-medium">Nereden ayarlanır: </dt>
            <dd className="inline">{where}</dd>
          </div>
        )}
        {now && (
          <div>
            <dt className="inline font-medium">Şimdilik: </dt>
            <dd className="inline">{now}</dd>
          </div>
        )}
      </dl>
      {children && <div className="mt-3">{children}</div>}
    </div>
  );
}
