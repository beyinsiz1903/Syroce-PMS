import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { useCallback, useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { readQueue, recoverPendingOrders, removeQueuedOrder, sendQueuedOrder } from '../lib/posOfflineQueue';
import { confirmDialog } from '../lib/dialogs';

export default function POSRecoveryQueue({ scope, version, onReplayed, suspended = false }) {
  const [rows, setRows] = useState([]);
  const [busy, setBusy] = useState(false);
  const [attention, setAttention] = useState('');
  const activeReplay = useRef(false);
  const refresh = useCallback(() => {
    try { setRows(scope ? readQueue(scope) : []); }
    catch (error) { setAttention(displayErrorMessage(error.message)); }
  }, [scope]);
  useEffect(() => { refresh(); }, [refresh, version]);
  const replay = useCallback(async (onlyId, interactive = false) => {
    if (!scope || suspended || activeReplay.current || navigator.onLine === false) return;
    activeReplay.current = true;
    setBusy(true);
    setAttention('');
    try {
      if (onlyId) {
        const row = readQueue(scope).find(item => item.id === onlyId);
        if (row && await sendQueuedOrder(scope, row.id, axios)) onReplayed?.(row);
      } else {
        const restored = await recoverPendingOrders(scope, axios, { onRecovered: onReplayed });
        if (restored) toast.success(`${restored} bekleyen sipariş sunucuda onaylandı.`);
      }
    } catch (error) {
      const message = displayErrorMessage(error.message || 'Bekleyen sipariş gönderilemedi.');
      setAttention(message);
      if (interactive) toast.error(message);
    } finally {
      activeReplay.current = false;
      setBusy(false);
      refresh();
    }
  }, [scope, suspended, refresh, onReplayed]);
  const hasPending = rows.some(row => row.state === 'pending');
  useEffect(() => {
    if (!hasPending || suspended) return;
    const recover = () => { if (document.visibilityState !== 'hidden') void replay(); };
    recover();
    const interval = window.setInterval(recover, 15000);
    window.addEventListener('online', recover);
    document.addEventListener('visibilitychange', recover);
    return () => {
      window.clearInterval(interval);
      window.removeEventListener('online', recover);
      document.removeEventListener('visibilitychange', recover);
    };
  }, [hasPending, replay, suspended]);
  useEffect(() => {
    window.addEventListener('storage', refresh);
    return () => window.removeEventListener('storage', refresh);
  }, [refresh]);
  if (!rows.length) return attention ? <p role="alert" className="mb-3 text-sm text-destructive">{attention}</p> : null;
  return <section className="border border-amber-400 bg-amber-50 rounded p-3 mb-3" aria-label="Bekleyen siparişler">
    <h2 className="font-semibold">Cihazda bekleyen siparişler ({rows.length})</h2>
    <p>Sunucu onayı alınmadan mutfağa iletilmiş sayılmaz. Tahsilatlar otomatik tekrarlanmaz. Sipariş gönderildiğinde güncel menü fiyatı uygulanır.</p>
    {attention && <p role="status" className="text-sm">{attention}</p>}
    {rows.map(row => <div key={row.id} className="border-t py-2 text-sm">
      <strong>{row.body.table_number ? `Masa ${row.body.table_number}` : 'Adisyona ek sipariş'}</strong>
      <span> · {row.body.items.length} kalem · {row.state === 'conflict' ? 'Operatör müdahalesi gerekli' : 'Gönderim bekliyor'}</span>
      <p role={row.error ? 'alert' : undefined}>{row.error}</p>
      <button className="underline mr-4" disabled={busy || suspended} onClick={() => replay(row.id, true)}>Aynı isteği yeniden gönder</button>
      {row.state === 'conflict' && <button className="underline" disabled={busy || suspended} onClick={async () => {
        if (!await confirmDialog({ message: 'Sunucuda adisyonu kontrol ettiniz mi? Bu reddedilmiş isteği cihaz kuyruğundan kaldırıp masa ve ürünleri yeniden seçmeniz gerekir.' })) return;
        removeQueuedOrder(scope, row.id); refresh(); onReplayed?.(row);
      }}>Çakışmayı temizle ve yeniden düzenle</button>}
    </div>)}
  </section>;
}
