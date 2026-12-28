export default function AccountingPendingNotice({ runs = [] }) {
  const run = runs.find(row => !row.dry_run && !row.is_dry_run && row.status === 'completed'
    && ['valuation_required', 'failed', 'not_configured'].includes(row.gl_bridge_status));
  if (!run) return null;
  if (run.gl_bridge_status === 'not_configured') {
    return <div className="mb-4 rounded-lg border border-amber-300 bg-amber-50 p-4 text-amber-950" role="status" data-testid="night-audit-gl-off">
      <p className="font-semibold">{run.business_date} günü kapandı; gelirler muhasebeye aktarılmadı</p>
      <p className="mt-1 text-sm">Otelin hesap planı var ama PMS/POS muhasebe aktarımı kapalı. Genel Muhasebe kurulumundan aktarımı açabilirsiniz.</p>
      <a className="mt-2 inline-block text-sm font-medium underline" href="/app/general-ledger">Genel Muhasebe'ye git</a>
    </div>;
  }
  return <div className="mb-4 rounded-lg border border-amber-300 bg-amber-50 p-4 text-amber-950" role="status" data-testid="night-audit-gl-pending">
    <p className="font-semibold">{run.business_date} günü kapandı; muhasebe aktarımı henüz tamamlanmadı</p>
    <p className="mt-1 text-sm">Kaynak gününe ait döviz değerlemesi ve ikram/indirim hesaplarını Genel Muhasebe bölümünde kontrol edin. Gün kapanışını tekrar çalıştırmayın.</p>
    {run.gl_bridge_error && <p className="mt-1 text-xs">{run.gl_bridge_error}</p>}
    {(run.id || run.audit_id) && <a className="mt-2 inline-block text-sm font-medium underline"
      href={`/app/general-ledger?tab=workspace&night-audit=${encodeURIComponent(run.id || run.audit_id)}`}>
      Muhasebe aktarımını incele
    </a>}
  </div>;
}
