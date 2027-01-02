import { errorMessage as displayErrorMessage } from '@/utils/errorMessage';
import { PageHeader } from '@/components/ui/page-header';
import POSRecoveryQueue from '../components/POSRecoveryQueue';
import POSReceipt from '../components/POSReceipt';
import POSCashShiftDialog from '../components/POSCashShiftDialog';
import { checkoutReference, enqueueOrder, forgetCheckout, isUncertainCheckout, readQueue, rememberCheckout, sendQueuedOrder } from '../lib/posOfflineQueue';
import { useTranslation } from "react-i18next";
import { toast } from 'sonner';
import React, { useState, useEffect, useRef, useCallback } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import axios from 'axios';
import { Card, CardContent, CardHeader, CardTitle } from '../components/ui/card';
import { Button } from '../components/ui/button';
import { Badge, badgeVariants } from '../components/ui/badge';
import { Input } from '../components/ui/input';
import { UtensilsCrossed, ArrowLeft, Store, LayoutGrid, ShoppingCart, Plus, Minus, Check, CreditCard, Banknote, BedDouble, Eraser, Calendar, Loader2, Send, ArrowRightLeft, XCircle, Trash2, Split, RotateCcw } from 'lucide-react';
import { alertDialog, confirmDialog } from '@/lib/dialogs';
import { cachedTenantCurrency, formatCurrency } from '@/lib/currency';
import { canManagePosChecks } from '@/utils/moduleAccess';

// Touch-first waiter terminal: outlet -> table -> open check -> KDS -> payment.
// The v2 order lifecycle keeps the table/check open until an explicit close.

const STEPS = {
  OUTLET: 'outlet',
  TABLE: 'table',
  ORDER: 'order'
};

export const normalizeWaiterMenuItems = list => list
  .filter(item => !['inactive', 'deleted'].includes(item.status))
  .map(item => ({
    ...item,
    item_name: item.item_name || item.name || '',
    unit_price: Number(item.unit_price ?? item.price ?? 0),
    tax_rate: Number(item.tax_rate ?? 0.10),
  }));

export const posErrorMessage = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  if (typeof detail === 'string' && detail.trim()) return detail;
  if (typeof detail?.message === 'string' && detail.message.trim()) return detail.message;
  if (typeof error?.response?.data?.message === 'string' && error.response.data.message.trim()) {
    return error.response.data.message;
  }
  return fallback;
};

const POSWaiterTerminal = ({ user }) => {
  const {
    t
  } = useTranslation();
  const navigate = useNavigate();
  const location = useLocation();
  const [golfPayer, setGolfPayer] = useState(() => location.state?.golfPayer || null);
  const canCorrectCheck = canManagePosChecks(user);
  const [step, setStep] = useState(STEPS.OUTLET);
  const [outlets, setOutlets] = useState([]);
  const [outlet, setOutlet] = useState(null);
  const [tables, setTables] = useState([]);
  const [table, setTable] = useState(null);
  const [menuItems, setMenuItems] = useState([]);
  const [menuQuery, setMenuQuery] = useState('');
  const [barcode, setBarcode] = useState('');
  const [barcodeLoading, setBarcodeLoading] = useState(false);
  const [category, setCategory] = useState('all');
  const [cart, setCart] = useState([]);
  const [inhouse, setInhouse] = useState([]);
  const [roomBooking, setRoomBooking] = useState(null);
  const [guestSearch, setGuestSearch] = useState('');
  const [loading, setLoading] = useState(false);
  const [loadingOutlets, setLoadingOutlets] = useState(true);
  const [loadingTables, setLoadingTables] = useState(false);
  const [loadingMenu, setLoadingMenu] = useState(false);
  const [loadingInhouse, setLoadingInhouse] = useState(false);
  const [lastOrder, setLastOrder] = useState(null);
  const [cashShiftNeeded, setCashShiftNeeded] = useState(false);
  const [activeOrder, setActiveOrder] = useState(null);
  const [transferTarget, setTransferTarget] = useState('');
  const [itemSplitOpen, setItemSplitOpen] = useState(false);
  const [itemSplitQuantities, setItemSplitQuantities] = useState({});
  const [itemSplitTarget, setItemSplitTarget] = useState('');
  const itemSplitRequest = useRef(null);
  const [splitOpen, setSplitOpen] = useState(false);
  const [splitCount, setSplitCount] = useState(2);
  const [splitMethods, setSplitMethods] = useState(['cash', 'card']);
  const [tipAmount, setTipAmount] = useState('0');
  const pendingKeyRef = useRef(null);
  const refundKeyRef = useRef(null);
  const [queueScope, setQueueScope] = useState(null);
  const [queueVersion, setQueueVersion] = useState(0);
  const [pendingCheckout, setPendingCheckout] = useState('');
  const [checkingCheckout, setCheckingCheckout] = useState(false);
  const checkoutChecking = useRef(false);
  const [couponCode, setCouponCode] = useState('');
  const [wristbandCode, setWristbandCode] = useState('');
  const [loyaltyGuest, setLoyaltyGuest] = useState('');
  const [loyaltyPoints, setLoyaltyPoints] = useState('0');
  const [paymentCurrency, setPaymentCurrency] = useState('');
  useEffect(() => {
    if (queueScope) return;
    const controller = new AbortController();
    let checking = false;
    let reported = false;
    const verify = async () => {
      if (checking || controller.signal.aborted) return;
      checking = true;
      try {
        const { data } = await axios.get('/pos/v2/session', { signal: controller.signal });
        if (controller.signal.aborted) return;
        setPendingCheckout(checkoutReference(data) || '');
        setQueueScope(data);
      } catch {
        if (!controller.signal.aborted && !reported) {
          reported = true;
          toast.error('Sipariş kuyruğu için oturum doğrulanamadı. Bağlantı yeniden kontrol edilecek.');
        }
      } finally {
        checking = false;
      }
    };
    void verify();
    const interval = window.setInterval(verify, 15000);
    window.addEventListener('online', verify);
    return () => {
      controller.abort();
      window.clearInterval(interval);
      window.removeEventListener('online', verify);
    };
  }, [queueScope]);
  const [terminals, setTerminals] = useState([]);
  const [terminalId, setTerminalId] = useState('');
  const [terminalLookupFailed, setTerminalLookupFailed] = useState(false);
  const outletId = outlet?.id;
  useEffect(() => {
    setTerminals([]);
    setTerminalId('');
    setTerminalLookupFailed(false);
    if (!outletId) return;
    const request = new AbortController();
    axios.get('/pos/ext/shifts/terminals', { params: { outlet_id: outletId }, signal: request.signal })
      .then(response => { if (!request.signal.aborted) setTerminals(response.data?.terminals || []); })
      .catch(() => { if (!request.signal.aborted) setTerminalLookupFailed(true); });
    return () => request.abort();
  }, [outletId]);
  const queueChanged = useCallback(row => {
    if (pendingKeyRef.current === row?.id) {
      pendingKeyRef.current = null;
      setActiveOrder(null);
      setStep(STEPS.OUTLET);
    }
    setQueueVersion(value => value + 1);
  }, []);

  // Signature pad (canvas) — captured for room charges as proof of authorization.
  const canvasRef = useRef(null);
  const drawingRef = useRef(false);
  const hasSignatureRef = useRef(false);
  const loadOutlets = useCallback(async () => {
    try {
      setLoadingOutlets(true);
      const res = await axios.get('/pos/outlets');
      const list = Array.isArray(res.data) ? res.data : res.data.outlets || [];
      setOutlets(list.filter(o => !['inactive', 'deleted'].includes(o.status)));
    } catch (err) {
      console.error('Satış noktaları yüklenemedi:', err);
      toast.error('Satış noktaları yüklenemedi');
    } finally {
      setLoadingOutlets(false);
    }
  }, []);
  useEffect(() => {
    loadOutlets();
  }, [loadOutlets]);
  const loadTables = useCallback(async outletId => {
    try {
      setLoadingTables(true);
      const res = await axios.get(`/pos/table-layout/${outletId}`);
      const nextTables = res.data.tables || [];
      setTables(nextTables);
      return nextTables;
    } catch (err) {
      console.error('Masalar yüklenemedi:', err); toast.error('Masalar yüklenemedi');
      setTables([]);
      return [];
    } finally {
      setLoadingTables(false);
    }
  }, []);
  const loadMenu = useCallback(async outletId => {
    try {
      setLoadingMenu(true);
      const res = await axios.get('/pos/menu-items', {
        params: {
          outlet_id: outletId
        }
      });
      const list = Array.isArray(res.data) ? res.data : res.data.menu_items || [];
      setMenuItems(normalizeWaiterMenuItems(list));
    } catch (err) {
      console.error('Menü yüklenemedi:', err); toast.error('Menü yüklenemedi');
      setMenuItems([]);
    } finally {
      setLoadingMenu(false);
    }
  }, []);
  const loadInhouse = useCallback(async () => {
    try {
      setLoadingInhouse(true);
      const res = await axios.get('/frontdesk/inhouse');
      setInhouse(Array.isArray(res.data) ? res.data : []);
    } catch (err) {
      console.error('Konaklayan misafirler yüklenemedi:', err);
      toast.error('Konaklayan misafirler yüklenemedi');
      setInhouse([]);
    } finally {
      setLoadingInhouse(false);
    }
  }, []);
  const pickOutlet = o => {
    setOutlet(o);
    setTable(null);
    setCart([]);
    loadTables(o.id);
    loadMenu(o.id);
    setStep(STEPS.TABLE);
  };
  // The server takes a new check only for an available table, so a table left
  // to be cleaned or reserved is released first instead of failing at the end.
  const releaseTable = async t => {
    const question = t.status === 'reserved' ? 'rezerve. Misafir geldi mi, masa açılsın mı?' : 'temizlenecek durumda. Masa hazır mı, müsait yapılsın mı?';
    if (!await confirmDialog({ message: `Masa ${t.table_number} ${question}` })) return false;
    try {
      await axios.put(`/pos/tables/${t.id}/status`, null, { params: { new_status: 'available' } });
      setTables(prev => prev.map(item => item.id === t.id ? { ...item, status: 'available' } : item));
      return true;
    } catch (error) {
      toast.error(posErrorMessage(error, 'Masa durumu güncellenemedi'));
      return false;
    }
  };
  const pickTable = async t => {
    if (['dirty', 'reserved'].includes(t.status) && !t.current_order_id && !await releaseTable(t)) return;
    setItemSplitOpen(false); setItemSplitQuantities({}); setItemSplitTarget(''); itemSplitRequest.current = null;
    setTable(t);
    setCart([]);
    clearSignature();
    setRoomBooking(t.counterSale ? golfPayer : null);
    setTransferTarget('');
    if (t.current_order_id) {
      try {
        const response = await axios.get(`/pos/v2/orders/${t.current_order_id}`);
        setActiveOrder(response.data?.order || null);
      } catch (error) {
        console.error('Açık adisyon yüklenemedi:', error);
        toast.error('Masanın açık adisyonu yüklenemedi');
        return;
      }
    } else {
      setActiveOrder(null);
    }
    setStep(STEPS.ORDER);
  };
  const addToCart = item => {
    if (item.available === false) return;
    setCart(prev => {
      const existing = prev.find(c => c.item_id === item.id);
      if (existing) {
        return prev.map(c => c.item_id === item.id ? {
          ...c,
          quantity: c.quantity + 1
        } : c);
      }
      return [...prev, {
        item_id: item.id,
        item_name: item.item_name,
        unit_price: item.unit_price,
        category: item.category,
        tax_rate: item.tax_rate,
        station: item.station || 'main',
        quantity: 1
      }];
    });
  };
  const changeQty = (itemId, delta) => {
    setCart(prev => prev.map(c => {
      if (c.item_id !== itemId) return c;
      const q = c.quantity + delta;
      return q > 0 ? {
        ...c,
        quantity: q
      } : null;
    }).filter(Boolean));
  };
  const scanBarcode = async () => {
    if (!barcode.trim() || !outlet || barcodeLoading) return;
    setBarcodeLoading(true);
    try {
      const response = await axios.get(`/pos/ext/barcode/lookup/${encodeURIComponent(barcode.trim())}`, { params: { outlet_id: outlet.id } });
      const item = normalizeWaiterMenuItems([response.data.item])[0];
      if (!item) throw new Error('Barkod etkin bir ürüne bağlı değil.');
      addToCart(item); setBarcode(''); toast.success(`${item.item_name} sepete eklendi`);
    } catch (error) { toast.error(displayErrorMessage(posErrorMessage(error, error.message || 'Barkod okunamadı'))); }
    finally { setBarcodeLoading(false); }
  };
  const subtotal = cart.reduce((s, c) => s + c.unit_price * c.quantity, 0);
  const tax = cart.reduce((s, c) => s + c.unit_price * c.quantity * c.tax_rate, 0);
  const pendingTotal = subtotal + tax;
  const activeTotal = Number(activeOrder?.grand_total || 0);
  const total = activeTotal + pendingTotal;
  const currency = String(outlet?.currency || cachedTenantCurrency()).toUpperCase();
  const money = amount => formatCurrency(amount, currency);
  const categories = ['all', ...Array.from(new Set(menuItems.map(item => item.category).filter(Boolean)))];
  const categoryLabels = {
    all: 'Tümü', food: 'Ana Yemek', beverage: 'İçecek', alcohol: 'Alkollü',
    dessert: 'Tatlı', appetizer: 'Başlangıç', retail: 'Perakende',
  };
  const visibleItems = menuItems.filter(item => (category === 'all' || item.category === category) && (item.item_name || '').toLocaleLowerCase().includes(menuQuery.trim().toLocaleLowerCase()));

  // ── Signature canvas ──────────────────────────────────────────────────
  const canvasPoint = e => {
    const canvas = canvasRef.current;
    const rect = canvas.getBoundingClientRect();
    const touch = e.touches?.[0];
    const clientX = touch ? touch.clientX : e.clientX;
    const clientY = touch ? touch.clientY : e.clientY;
    return {
      x: (clientX - rect.left) * (canvas.width / rect.width),
      y: (clientY - rect.top) * (canvas.height / rect.height)
    };
  };
  const startDraw = e => {
    e.preventDefault();
    drawingRef.current = true;
    const ctx = canvasRef.current.getContext('2d');
    const {
      x,
      y
    } = canvasPoint(e);
    ctx.beginPath();
    ctx.moveTo(x, y);
  };
  const moveDraw = e => {
    if (!drawingRef.current) return;
    e.preventDefault();
    const ctx = canvasRef.current.getContext('2d');
    const {
      x,
      y
    } = canvasPoint(e);
    ctx.lineTo(x, y);
    ctx.lineWidth = 2;
    ctx.strokeStyle = '#111827';
    ctx.lineCap = 'round';
    ctx.stroke();
    hasSignatureRef.current = true;
  };
  const endDraw = () => {
    drawingRef.current = false;
  };
  const clearSignature = () => {
    const canvas = canvasRef.current;
    hasSignatureRef.current = false;
    drawingRef.current = false;
    if (canvas) canvas.getContext('2d')?.clearRect(0, 0, canvas.width, canvas.height);
  };
  const resetForNext = () => {
    if (golfPayer) {
      setGolfPayer(null);
      navigate(location.pathname, { replace: true, state: null });
    }
    setCart([]);
    setActiveOrder(null);
    setRoomBooking(null);
    setWristbandCode("");
    setGuestSearch('');
    clearSignature();
  };
  const verifyCheckout = useCallback(async (interactive = false) => {
    if (!queueScope || !pendingCheckout || checkoutChecking.current || navigator.onLine === false) return;
    checkoutChecking.current = true;
    setCheckingCheckout(true);
    try {
      const { data } = await axios.get(`/pos/v2/orders/${encodeURIComponent(pendingCheckout)}/receipt`);
      if (data?.order_id !== pendingCheckout) return;
      forgetCheckout(queueScope, pendingCheckout);
      setPendingCheckout(checkoutReference(queueScope) || '');
      setLastOrder({ id: data.order_id, order_number: data.order_number, total_amount: data.total, payment_method: data.payment_method });
      setActiveOrder(current => current?.id === data.order_id ? null : current);
      toast.success('Ödeme kaydı sunucuda bulundu. Adisyon yeniden tahsil edilmedi.');
    } catch {
      if (interactive) toast.error('Ödeme sonucu henüz doğrulanamadı. Terminal ve adisyon kayıtlarını kontrol edin.');
    } finally {
      checkoutChecking.current = false;
      setCheckingCheckout(false);
    }
  }, [queueScope, pendingCheckout]);

  useEffect(() => {
    if (!queueScope) return;
    const refreshReference = () => setPendingCheckout(checkoutReference(queueScope) || '');
    window.addEventListener('storage', refreshReference);
    return () => window.removeEventListener('storage', refreshReference);
  }, [queueScope]);

  useEffect(() => {
    if (!pendingCheckout) return;
    const verify = () => { void verifyCheckout(); };
    verify();
    window.addEventListener('online', verify);
    return () => window.removeEventListener('online', verify);
  }, [pendingCheckout, verifyCheckout]);

  const buildOrderItems = () => cart.map(c => ({
    item_id: c.item_id,
    name: c.item_name,
    quantity: c.quantity,
    price: c.unit_price,
    tax_rate: c.tax_rate,
    station: c.station || 'main',
  }));
  const refreshActiveOrder = async orderId => {
    const response = await axios.get(`/pos/v2/orders/${orderId}`);
    const next = response.data?.order || null;
    setActiveOrder(next);
    return next;
  };
  const ensureOpenOrder = async () => {
    if (activeOrder && cart.length === 0) return activeOrder;
    if (cart.length === 0) throw new Error('EMPTY_ORDER');
    if (!pendingKeyRef.current) {
      pendingKeyRef.current = globalThis.crypto?.randomUUID?.() || `pos-term-${Date.now()}-${Math.random()}`;
    }
    if (!queueScope) throw new Error('Oturum doğrulanamadı; sipariş kaydedilmedi.');
    if (readQueue(queueScope).length) throw new Error('Önce cihazda bekleyen siparişi gönderin veya çakışmasını çözün.');
    let orderId = activeOrder?.id;
    const path = orderId ? `/pos/v2/orders/${orderId}/items` : '/pos/v2/orders';
    const body = {
      ...(orderId ? {} : { outlet_id: outlet.id, table_number: table.counterSale ? null : String(table.table_number), order_type: table.counterSale ? 'takeaway' : 'dine_in' }),
      items: buildOrderItems().map(({ item_id, quantity, station }) => ({ item_id, quantity, station })),
      idempotency_key: pendingKeyRef.current,
    };
    enqueueOrder(queueScope, path, body);
    setQueueVersion(value => value + 1);
    // The durable row owns this payload now; editing a cart cannot alter it.
    setCart([]);
    const response = await sendQueuedOrder(queueScope, pendingKeyRef.current, axios);
    setQueueVersion(value => value + 1);
    orderId = orderId || response?.data?.order_id || response?.data?.order?.id;
    if (!orderId) throw new Error('Sunucu adisyon numarası döndürmedi; masa durumunu kontrol edin.');
    pendingKeyRef.current = null;
    setCart([]);
    await loadTables(outlet.id);
    return refreshActiveOrder(orderId);
  };
  const sendToKitchen = async () => {
    setLoading(true);
    try {
      await ensureOpenOrder();
      toast.success('Sipariş mutfağa gönderildi ve adisyon açık bırakıldı');
    } catch (error) {
      setQueueVersion(value => value + 1);
      toast.error(displayErrorMessage(posErrorMessage(error, error.message || 'Sipariş mutfağa gönderilemedi')));
    } finally {
      setLoading(false);
    }
  };
  const submitOrder = async (paymentMethod, payments = null) => {
    if (queueScope && checkoutReference(queueScope)) {
      setPendingCheckout(checkoutReference(queueScope));
      return;
    }
    if (cart.length === 0 && !activeOrder) {
      alertDialog({
        message: 'Adisyonda ürün bulunmuyor.'
      });
      return;
    }
    if (paymentMethod === 'room_charge') {
      if (Number(tipAmount || 0) > 0) {
        alertDialog({ message: 'Bahşişli adisyon oda hesabına aktarılamaz. Bahşişi kaldırın veya nakit/kart ödeme seçin.' });
        return;
      }
      if (!roomBooking) {
        alertDialog({
          message: 'Odaya yazmak için konaklayan bir misafir seçin.'
        });
        return;
      }
      if (!hasSignatureRef.current || !canvasRef.current) {
        alertDialog({
          message: 'Odaya yazma işlemi için misafir imzası gereklidir.'
        });
        return;
      }
    }
    if (paymentMethod !== 'room_charge' && terminals.length && !terminalId) {
      toast.error('Tahsilat için bu satış noktasındaki terminali seçin.');
      return;
    }
    setLoading(true);
    let checkoutOrderId;
    let paymentScope = queueScope;
    try {
      // Saving a new check temporarily unmounts the cart and its signature pad.
      const signature = paymentMethod === 'room_charge' ? canvasRef.current.toDataURL('image/png') : null;
      const order = await ensureOpenOrder();
      if (queueScope && readQueue(queueScope).length) throw new Error('Bekleyen siparişler çözülmeden tahsilat yapılamaz.');
      const options = { ...(paymentMethod === 'room_charge' && roomBooking?.folio_id ? { folio_id: roomBooking.folio_id } : {}),
        coupon_code: couponCode || null, guest_id: loyaltyGuest || null,
        loyalty_points: Number(loyaltyPoints || 0), currency_code: paymentCurrency || currency,
        ...(paymentMethod === 'room_charge' && wristbandCode ? { wristband_code: wristbandCode } : {}) };
      const quote = (await axios.post('/pos/v2/checkout/quote', {
        ...options, order_id: order.id, tip_amount: Number(tipAmount || 0),
        post_to_folio: paymentMethod === 'room_charge',
        booking_id: paymentMethod === 'room_charge' ? roomBooking.id : null,
      })).data;
      if (!quote?.quote_id) throw new Error('Ödeme özeti alınamadı.');
      const confirmation = paymentMethod === 'room_charge'
        ? `Oda hesabına aktarım: ${formatCurrency(quote.payable, quote.base_currency, { decimals: 2 })}${quote.all_inclusive ? `\nHer şey dahil kapsamında: ${formatCurrency(quote.all_inclusive.included_amount, quote.base_currency, { decimals: 2 })} (folyoya 0 yazılır).` : ''}${quote.is_complimentary ? `\nTam ikram kapsamında: ${formatCurrency(quote.complimentary_discount, quote.base_currency, { decimals: 2 })}. Misafire borç yazılmayacak.` : ''}\n${roomBooking?.folio_id ? `Folyo: ${roomBooking.folio_number || roomBooking.folio_id} · ${roomBooking.guest_name}\n` : ''}Onaylıyor musunuz?`
        : `Tahsilat: ${formatCurrency(quote.payable, quote.base_currency, { decimals: 2 })}\nKupon indirimi: ${quote.coupon_discount} · Puan indirimi: ${quote.loyalty_discount}\nÖdeme: ${formatCurrency(quote.amount_foreign, quote.currency_code, { decimals: 2 })} (kur: ${quote.rate_used}; döviz yuvarlama farkı: ${quote.fx_rounding_base || 0} ${quote.base_currency}). Onaylıyor musunuz?`;
      if (!await confirmDialog({ message: confirmation })) {
        if (signature) clearSignature();
        return;
      }
      if (payments) {
        const cents = Math.round(quote.payable * 100), part = Math.floor(cents / payments.length);
        payments = payments.map((row, index) => ({ ...row, amount: (part + (index === payments.length - 1 ? cents - part * payments.length : 0)) / 100 }));
      }
      const closeKey = `pos-close:${order.id}:${quote.quote_id}:${paymentMethod}`;
      if (!paymentScope) {
        paymentScope = (await axios.get('/pos/v2/session')).data;
        if (!paymentScope?.tenant_id || !paymentScope?.actor_id) throw new Error('Tahsilat için oturum doğrulanamadı.');
        setQueueScope(paymentScope);
      }
      const pending = checkoutReference(paymentScope);
      if (pending) {
        setPendingCheckout(pending);
        return;
      }
      rememberCheckout(paymentScope, order.id);
      checkoutOrderId = order.id;
      const res = await axios.post('/pos/v2/orders/close', {
          order_id: order.id,
          booking_id: paymentMethod === 'room_charge' ? roomBooking?.id || null : null,
          payment_method: paymentMethod,
          post_to_folio: paymentMethod === 'room_charge',
          guest_signature: signature,
          idempotency_key: closeKey,
          tip_amount: Number(tipAmount || 0),
          payments,
          checkout_options: { ...options, quote_id: quote.quote_id },
          ...(terminalId && paymentMethod !== 'room_charge' && { terminal_id: terminalId }),
      });
      if (res.status >= 200 && res.status < 300) {
        if (checkoutOrderId) forgetCheckout(paymentScope, checkoutOrderId);
        const data = res.data || {};
        setLastOrder({ ...order, total_amount: data.amount_paid, payment_method: data.payment_method });
        if (data.idempotent) {
          alertDialog({
            message: 'Bu sipariş daha önce oluşturulmuş; ikinci kez hesap kesilmedi.'
          });
        } else {
          alertDialog({
            message: paymentMethod === 'room_charge'
              ? data.folio_posting_status === 'queued'
                ? 'Adisyon kapatıldı. Oda folyosuna aktarım güvenli işlem kuyruğuna alındı.'
                : 'Adisyon kapatıldı ve oda folyosuna aktarıldı.'
              : 'Adisyon kapatıldı ve ödeme kaydedildi.'
          });
        }
        resetForNext();
        setSplitOpen(false);
        setTipAmount('0');
        setCouponCode(''); setLoyaltyGuest(''); setLoyaltyPoints('0'); setPaymentCurrency('');
        if (outlet) await loadTables(outlet.id);
        setTable(null);
        setStep(STEPS.TABLE);
      }
    } catch (err) {
      if (checkoutOrderId && isUncertainCheckout(err)) {
        setPendingCheckout(checkoutOrderId);
        return;
      }
      if (checkoutOrderId) forgetCheckout(paymentScope, checkoutOrderId);
      console.error('Sipariş hatası:', err);
      const status = err?.response?.status;
      if (status && status < 500) pendingKeyRef.current = null;
      if (err?.response?.data?.code === 'POS_CASH_SHIFT_REQUIRED') {
        setCashShiftNeeded(true);
        return;
      }
      alertDialog({
        message: posErrorMessage(err, err.message || 'Sipariş oluşturulamadı. Bağlantınızı kontrol edip yeniden deneyin.')
      });
    } finally {
      setLoading(false);
    }
  };
  const submitSplitPayment = async () => {
    const count = Math.max(2, Math.min(8, Number(splitCount) || 2));
    const payableCents = Math.round((total + Number(tipAmount || 0)) * 100);
    const base = Math.floor(payableCents / count);
    const remainder = payableCents - base * count;
    const payments = Array.from({ length: count }, (_, index) => ({
      method: splitMethods[index] || 'cash',
      amount: (base + (index === count - 1 ? remainder : 0)) / 100,
    }));
    await submitOrder('mixed', payments);
  };
  const changeSplitCount = value => {
    const count = Math.max(2, Math.min(8, Number(value) || 2));
    setSplitCount(count);
    setSplitMethods(previous => Array.from({ length: count }, (_, index) => previous[index] || (index % 2 ? 'card' : 'cash')));
  };
  const voidOrderItem = async index => {
    if (!canCorrectCheck || !activeOrder?.id) return;
    const item = activeOrder.order_items?.[index];
    const confirmed = await confirmDialog({ message: `${item?.item_name || 'Bu kalem'} adisyondan ve mutfak kuyruğundan iptal edilsin mi?` });
    if (!confirmed) return;
    setLoading(true);
    try {
      await axios.post(`/pos/v2/orders/${activeOrder.id}/items/void`, {
        line_index: index,
        reason: 'Garson terminalinden kalem iptali',
      });
      await refreshActiveOrder(activeOrder.id);
      toast.success('Kalem iptal edildi; mutfak ekranı güncellendi');
    } catch (error) {
      toast.error(posErrorMessage(error, 'Kalem iptal edilemedi'));
    } finally {
      setLoading(false);
    }
  };
  const refundLastOrder = async () => {
    if (!canCorrectCheck || !lastOrder?.id) return;
    const confirmed = await confirmDialog({ message: 'Son adisyonun tamamı iade edilsin mi? Bu işlem kayıt altına alınır.' });
    if (!confirmed) return;
    setLoading(true);
    try {
      if (refundKeyRef.current?.orderId !== lastOrder.id) refundKeyRef.current = { orderId: lastOrder.id, key: crypto.randomUUID() };
      await axios.post(`/pos/v2/orders/${lastOrder.id}/refund`, {
        ...(terminalId && { terminal_id: terminalId }),
        reason: 'Garson terminalinden tam iade',
        idempotency_key: refundKeyRef.current.key,
      });
      setLastOrder(previous => ({ ...previous, refunded: true }));
      refundKeyRef.current = null;
      toast.success('İade kaydedildi');
    } catch (error) {
      toast.error(posErrorMessage(error, 'İade kaydedilemedi'));
    } finally {
      setLoading(false);
    }
  };
  const splitOrderItems = async () => {
    if (!activeOrder?.id || cart.length || !itemSplitTarget) return;
    const quantities = Object.fromEntries(Object.entries(itemSplitQuantities).filter(([, value]) => Number(value) > 0).map(([key, value]) => [key, Number(value)]));
    if (!Object.keys(quantities).length) return;
    const payloadKey = JSON.stringify([activeOrder.id, itemSplitTarget, quantities]);
    if (itemSplitRequest.current?.key !== payloadKey) itemSplitRequest.current = { key: payloadKey, id: crypto.randomUUID() };
    setLoading(true);
    try {
      const response = await axios.post(`/pos/v2/orders/${activeOrder.id}/split-items`, {
        to_table_number: itemSplitTarget, quantities, request_id: itemSplitRequest.current.id,
      });
      await refreshActiveOrder(activeOrder.id);
      await loadTables(outlet.id);
      setItemSplitOpen(false); setItemSplitQuantities({}); setItemSplitTarget(''); itemSplitRequest.current = null;
      toast.success(`Ürünler Masa ${response.data.to_table} üzerinde ayrı adisyona bölündü. Tahsilat yapılmadı.`);
    } catch (error) { toast.error(posErrorMessage(error, 'Adisyon bölünemedi; sonucu yenileyerek kontrol edin.')); }
    finally { setLoading(false); }
  };
  const transferOrder = async () => {
    if (!activeOrder?.id || !transferTarget) return;
    if (cart.length) { toast.error('Önce yeni ürünleri mutfağa gönderin; ardından masa işlemini yapın.'); return; }
    const destinationTable = tables.find(item => String(item.table_number) === String(transferTarget));
    const merge = Boolean(destinationTable?.current_order_id);
    if (merge && !await confirmDialog({ message: `Bu adisyon Masa ${transferTarget} üzerindeki açık adisyonla birleştirilsin mi? Kalemler hedef masada kalır; kaynak masa boşalır. Tahsilat yapılmaz.` })) return;
    setLoading(true);
    try {
      const response = await axios.post(`/pos/v2/orders/${activeOrder.id}/${merge ? 'merge-table' : 'transfer-table'}`, merge
        ? { target_order_id: destinationTable.current_order_id }
        : { to_table_number: transferTarget });
      const nextOrderId = merge ? response.data?.target_order_id || destinationTable.current_order_id : activeOrder.id;
      toast.success(merge ? `Adisyonlar Masa ${transferTarget} üzerinde birleştirildi` : `Adisyon Masa ${transferTarget} üzerine aktarıldı`);
      const nextTables = await loadTables(outlet.id);
      const persistedTarget = nextTables.find(item => String(item.table_number) === String(transferTarget));
      setTable({
        ...(persistedTarget || destinationTable),
        table_number: transferTarget,
        status: 'occupied',
        current_order_id: nextOrderId,
      });
      if (merge) await refreshActiveOrder(nextOrderId);
      else setActiveOrder(prev => ({ ...prev, table_number: transferTarget }));
      setTransferTarget('');
    } catch (error) {
      toast.error(posErrorMessage(error, 'Masa transferi yapılamadı'));
    } finally {
      setLoading(false);
    }
  };
  const voidActiveOrder = async () => {
    if (!canCorrectCheck || !activeOrder?.id) return;
    const confirmed = await confirmDialog({ message: 'Açık adisyon iptal edilsin mi? Mutfak fişi de iptal edilir.' });
    if (!confirmed) return;
    setLoading(true);
    try {
      await axios.post('/pos/v2/orders/void', { order_id: activeOrder.id, reason: 'Garson terminalinden iptal edildi' });
      toast.success('Adisyon iptal edildi');
      resetForNext();
      await loadTables(outlet.id);
      setTable(null);
      setStep(STEPS.TABLE);
    } catch (error) {
      toast.error(posErrorMessage(error, 'Adisyon iptal edilemedi'));
    } finally {
      setLoading(false);
    }
  };
  const statusColor = s => ({
    available: 'bg-green-100 text-green-800 border-green-300',
    occupied: 'bg-red-100 text-red-800 border-red-300',
    reserved: 'bg-amber-100 text-amber-800 border-amber-300',
    dirty: 'bg-gray-100 text-gray-700 border-gray-300'
  })[s] || 'bg-gray-100 text-gray-700 border-gray-300';
  const statusLabel = s => ({
    available: 'Müsait', occupied: 'Dolu', reserved: 'Rezerve', dirty: 'Temizlenecek',
  })[s] || 'Durum bilinmiyor';
  const outletTypeLabel = type => ({
    restaurant: 'Restoran', bar: 'Bar', cafe: 'Kafe', room_service: 'Oda Servisi',
    banquet: 'Banket', spa: 'SPA', pro_shop: 'Golf Pro-shop',
  })[type] || type;
  const filteredInhouse = inhouse.filter(b => {
    if (!guestSearch.trim()) return true;
    const q = guestSearch.toLowerCase();
    const name = (b.guest?.full_name || b.guest_name || '').toLowerCase();
    const room = String(b.room?.room_number || b.room_number || '').toLowerCase();
    return name.includes(q) || room.includes(q);
  });
  return <div className="p-4 md:p-6 space-y-4">
      {!!terminals.length && <label className="mb-3 block max-w-sm text-sm">
        Ödeme terminali
        <select className="mt-1 block w-full rounded-md border bg-background p-2" value={terminalId}
          disabled={loading} onChange={event => setTerminalId(event.target.value)}>
          <option value="">Terminal seçin</option>
          {terminals.map(terminal => <option key={terminal.id} value={terminal.id}>{terminal.label}</option>)}
        </select>
      </label>}
      {terminalLookupFailed && <p role="status" className="mb-2 text-sm">Terminal listesine ulaşılamadı.</p>}
      {pendingCheckout && <section aria-label="Ödeme sonucu" className="mb-3 space-y-2 rounded border p-3">
        <p role="status">Ödeme sonucu bekleniyor. Yeniden tahsilat yapmadan terminal raporunu kontrol edin.</p>
        <Button variant="outline" disabled={checkingCheckout || loading} onClick={() => verifyCheckout(true)}>Ödeme sonucunu kontrol et</Button>
        <Button variant="ghost" disabled={checkingCheckout || loading} onClick={async () => {
          if (!await confirmDialog({ message: 'Bu ödemenin alınmadığını terminal raporundan ve adisyondan doğruladınız mı?' })) return;
          forgetCheckout(queueScope, pendingCheckout);
          setPendingCheckout(checkoutReference(queueScope) || '');
        }}>Ödeme alınmadığını doğruladım</Button>
      </section>}
      <POSRecoveryQueue scope={queueScope} version={queueVersion} onReplayed={queueChanged} suspended={loading} />
      <PageHeader
        icon={UtensilsCrossed}
        title={t("cm.pages_POSWaiterTerminal.garson_terminali")}
        subtitle={<>
          {outlet ? outlet.outlet_name || outlet.name : 'Satış noktası seçin'}
          {table?.counterSale ? ' • Pro-shop' : table ? ` • Masa ${table.table_number}` : ''}
        </>}
        className="mb-0"
        actions={
          <Button variant="outline" onClick={() => navigate('/pos')} data-testid="btn-back-pos">
            <ArrowLeft aria-hidden="true" />{t("cm.pages_POSWaiterTerminal.pos_paneli")}
          </Button>
        }
      />

      {/* Step 1: Outlet */}
      {step === STEPS.OUTLET && <div>
          <h2 className="text-lg font-semibold mb-3 flex items-center gap-2">
            <Store className="w-5 h-5 text-amber-600" />{t("cm.pages_POSWaiterTerminal.satis_noktasi")}</h2>
          {loadingOutlets ? (
            <Card><CardContent className="p-12 flex items-center justify-center gap-3 text-gray-500">
              <Loader2 className="w-5 h-5 animate-spin" /> Satış noktaları yükleniyor…
            </CardContent></Card>
          ) : outlets.length === 0 ? (
            <Card className="border-dashed border-2 bg-gray-50">
              <CardContent className="p-12 text-center flex flex-col items-center justify-center">
                <div className="w-16 h-16 bg-white rounded-full flex items-center justify-center shadow-sm mb-4">
                  <Store className="w-8 h-8 text-gray-400" />
                </div>
                <h3 className="text-lg font-semibold text-gray-900 mb-2">Satış Noktası Bulunamadı</h3>
                <p className="text-gray-500 max-w-sm mx-auto mb-6">
                  Garson terminalini kullanabilmek için öncelikle POS Paneli üzerinden en az bir satış noktası (Örn: Restoran, Bar) eklemeniz gerekmektedir.
                </p>
                <Button onClick={() => navigate('/pos')} variant="outline" className="gap-2">
                  <ArrowLeft className="w-4 h-4" />
                  POS Paneline Dön
                </Button>
              </CardContent>
            </Card>
          ) : <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
              {outlets.map(outlet => (
                <button
                  key={outlet.id}
                  type="button"
                  className="min-w-0 rounded-xl border bg-card p-4 text-left text-card-foreground shadow-sm transition-colors hover:bg-accent/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  onClick={() => pickOutlet(outlet)}
                  data-testid={'outlet-' + outlet.id}
                >
                  <span className="mb-2 grid size-9 place-items-center rounded-lg bg-muted"><Store className="size-4" aria-hidden="true" /></span>
                  <span className="block break-words font-semibold">{outlet.outlet_name || outlet.name}</span>
                  {outlet.outlet_type && <span className={badgeVariants({ variant: "outline", className: "mt-2" })}>{outletTypeLabel(outlet.outlet_type)}</span>}
                </button>
              ))}
            </div>}
        </div>}

      {/* Step 2: Table */}
      {step === STEPS.TABLE && <div>
          <div className="flex items-center justify-between mb-3">
            <h2 className="text-lg font-semibold flex items-center gap-2">
              <LayoutGrid className="w-5 h-5 text-amber-600" />{t("cm.pages_POSWaiterTerminal.masa_sec")}</h2>
            <Button variant="ghost" size="sm" onClick={() => setStep(STEPS.OUTLET)}>
              <ArrowLeft className="w-4 h-4 mr-1" />{t("cm.pages_POSWaiterTerminal.satis_noktasi")}</Button>
          </div>
              {golfPayer && <Button variant="outline" onClick={() => pickTable({ counterSale: true })}>
                {golfPayer.guest_name} · Pro-shop tezgâh satışı
              </Button>}
          {loadingTables ? <Card><CardContent className="p-8 flex items-center justify-center gap-2 text-gray-500"><Loader2 className="w-5 h-5 animate-spin" /> Masalar yükleniyor…</CardContent></Card> : tables.length === 0 ? <Card><CardContent className="p-8 text-center text-gray-500">{t("cm.pages_POSWaiterTerminal.bu_satis_noktasinda_masa_bulun")}</CardContent></Card> : <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-5 gap-3">
              {tables.map(tbl => <button key={tbl.id} onClick={() => pickTable(tbl)} data-testid={`table-${tbl.table_number}`} className={`rounded-lg border-2 p-4 text-center transition-shadow hover:shadow-md ${statusColor(tbl.status)}`}>
                  <div className="text-xl font-bold">{tbl.table_number}</div>
                  <div className="text-xs mt-1">{tbl.seats} {t("cm.pages_POSWaiterTerminal.kisi")}</div>
                  <div className="text-[11px] mt-1 font-medium">{statusLabel(tbl.status)}</div>
                  {Number(tbl.current_bill || 0) > 0 && <div className="text-xs mt-1 font-bold">{money(tbl.current_bill)}</div>}
                </button>)}
            </div>}
        </div>}

      {/* Step 3: Menu + Cart */}
      {step === STEPS.ORDER && <div className="grid grid-cols-1 md:grid-cols-[minmax(0,1fr)_minmax(280px,0.8fr)] xl:grid-cols-3 gap-4">
          {/* Menu */}
          <div className="xl:col-span-2 space-y-3">
            <div className="flex items-center justify-between flex-wrap gap-2">
              <Button variant="ghost" size="sm" onClick={() => setStep(STEPS.TABLE)}>
                <ArrowLeft className="w-4 h-4 mr-1" />{t("cm.pages_POSWaiterTerminal.masalar")}</Button>
              <div className="flex gap-1 flex-wrap">
                {categories.map(c => <Button key={c} size="sm" variant={category === c ? 'default' : 'outline'} onClick={() => setCategory(c)}>
                    {categoryLabels[c] || c}
                  </Button>)}
              </div>
            </div>
            <Input value={menuQuery} onChange={event => setMenuQuery(event.target.value)} aria-label={t("experience.menuSearch", "Menüde ürün ara")} placeholder={t("experience.menuSearch", "Menüde ürün ara")} />
            <div className="flex gap-2"><Input aria-label="Barkod okut veya yaz" placeholder="Barkod okut veya yaz; Enter ile ekle" value={barcode} onChange={event => setBarcode(event.target.value)} onKeyDown={event => { if (event.key === 'Enter') { event.preventDefault(); scanBarcode(); } }} disabled={loading || barcodeLoading} /><Button variant="outline" onClick={scanBarcode} disabled={!barcode.trim() || loading || barcodeLoading}>Barkodla ekle</Button></div>
            {loadingMenu ? <div className="py-16 flex items-center justify-center gap-2 text-gray-500"><Loader2 className="w-5 h-5 animate-spin" /> Menü yükleniyor…</div> : <div className="grid grid-cols-2 md:grid-cols-3 gap-3">
              {visibleItems.map(item => <Card key={item.id}
                role="button" tabIndex={item.available === false ? -1 : 0}
                aria-label={item.item_name}
                onKeyDown={event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); addToCart(item); } }}
                aria-disabled={item.available === false}
                className={item.available === false
                  ? 'cursor-not-allowed opacity-60'
                  : 'cursor-pointer hover:shadow-md transition-shadow'}
                onClick={() => addToCart(item)} data-testid={`menu-item-${item.id}`}>
                  <CardContent className="p-3">
                    <div className="flex items-start justify-between gap-2">
                      <div className="font-semibold text-sm leading-tight">{item.item_name}</div>
                      {item.available === false && <Badge variant="destructive">Tükendi</Badge>}
                    </div>
                    <Badge variant="outline" className="mt-1 text-xs">{categoryLabels[item.category] || item.category}</Badge>
                    <div className="mt-2 font-bold text-amber-700">
                      {money(item.unit_price)}</div>
                  </CardContent>
                </Card>)}
              {visibleItems.length === 0 && <div className="col-span-full text-center text-gray-500 py-8">{t("cm.pages_POSWaiterTerminal.bu_kategoride_urun_yok")}</div>}
            </div>}
          </div>

          {/* Cart */}
          <div className="space-y-3 md:sticky md:top-4 md:self-start">
            <Card>
              <CardHeader className="pb-3">
                <CardTitle className="flex items-center gap-2 text-base">
                  <ShoppingCart className="w-5 h-5" />{t("cm.pages_POSWaiterTerminal.adisyon")}</CardTitle>
              </CardHeader>
              <CardContent className="space-y-3">
                {activeOrder && <div className="rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-sm" data-testid="active-order-summary">
                    <div className="flex items-center justify-between gap-2">
                      <div><span className="font-semibold">Açık adisyon</span><div className="text-xs text-gray-600">{activeOrder.order_number}</div></div>
                      <span className="font-bold text-emerald-700">{money(activeTotal)}</span>
                    </div>
                    <div className="mt-3 space-y-1 border-t border-emerald-200 pt-2">
                      {(activeOrder.order_items || []).map((item, index) => <div key={`${item.line_id || item.item_id || item.item_name}-${index}`} className="flex items-center justify-between gap-2 text-xs">
                          <span className="truncate">{item.quantity} × {item.item_name || item.name}</span>
                          <span className="ml-auto shrink-0 font-medium">{money(item.total ?? item.unit_price * item.quantity)}</span>
                          {canCorrectCheck && <button type="button" aria-label={`${item.item_name || 'Kalem'} iptal et`} className="rounded p-1 text-red-600 hover:bg-red-100" disabled={loading} onClick={() => voidOrderItem(index)} data-testid={`void-order-item-${index}`}><Trash2 className="h-3.5 w-3.5" /></button>}
                        </div>)}
                    </div>
                    <div className="mt-3 flex gap-2">
                      <select className="h-9 flex-1 rounded-md border bg-white px-2 text-sm" value={transferTarget} onChange={event => setTransferTarget(event.target.value)} aria-label="Hedef masa">
                        <option value="">Başka masaya aktar…</option>
                        {tables.filter(candidate => candidate.id !== table?.id && !candidate.current_transaction_id &&
                          ((candidate.status === 'available' && !candidate.current_order_id) ||
                           (candidate.status === 'occupied' && candidate.current_order_id && candidate.current_order_id !== activeOrder.id)))
                          .map(candidate => <option key={candidate.id} value={candidate.table_number}>Masa {candidate.table_number}{candidate.current_order_id ? ' · Adisyonları birleştir' : ''}</option>)}
                      </select>
                      <Button size="sm" variant="outline" disabled={!transferTarget || loading || cart.length > 0} onClick={transferOrder} data-testid="transfer-table"><ArrowRightLeft className="h-4 w-4 mr-1" />{tables.find(candidate => String(candidate.table_number) === String(transferTarget))?.current_order_id ? 'Birleştir' : 'Aktar'}</Button>
                      {canCorrectCheck && <Button size="sm" variant="destructive" disabled={loading} onClick={voidActiveOrder} data-testid="void-order"><XCircle className="h-4 w-4 mr-1" />İptal</Button>}
                    </div>
                    <Button size="sm" variant="outline" disabled={loading || cart.length > 0} onClick={() => setItemSplitOpen(value => !value)} data-testid="toggle-item-split">Ürünleri ayrı adisyona böl</Button>
                    {itemSplitOpen && <div className="mt-2 space-y-2 rounded border p-2" data-testid="item-split-panel">
                      <p className="text-xs">Seçilen adetler farklı boş masada ayrı adisyon olur. Mutfak durumu korunur; yeniden sipariş veya tahsilat yapılmaz. Kaynakta en az bir ürün bırakın.</p>
                      {(activeOrder.order_items || []).map(item => <label key={item.line_id} className="flex items-center justify-between gap-2 text-xs">
                        <span>{item.item_name || item.name} · mevcut {item.quantity}</span>
                        <Input className="w-20" type="number" min="0" max={item.quantity} step="1" aria-label={`${item.item_name || item.name} bölünecek adet`} value={itemSplitQuantities[item.line_id] || 0}
                          onChange={event => setItemSplitQuantities(previous => ({ ...previous, [item.line_id]: event.target.value }))} />
                      </label>)}
                      <select aria-label="Yeni adisyon masası" className="h-9 w-full rounded border px-2" value={itemSplitTarget} onChange={event => setItemSplitTarget(event.target.value)}>
                        <option value="">Boş masa seçin</option>
                        {tables.filter(candidate => candidate.id !== table?.id && candidate.status === 'available' && !candidate.current_order_id && !candidate.current_transaction_id)
                          .map(candidate => <option key={candidate.id} value={candidate.table_number}>Masa {candidate.table_number}</option>)}
                      </select>
                      <Button size="sm" disabled={loading || cart.length > 0 || !itemSplitTarget || !Object.values(itemSplitQuantities).some(value => Number(value) > 0)} onClick={splitOrderItems} data-testid="submit-item-split">Seçilen ürünleri böl</Button>
                    </div>}
                  </div>}
                {cart.length === 0 && !activeOrder ? <div className="text-center text-gray-500 py-6 text-sm">{t("cm.pages_POSWaiterTerminal.urun_eklemek_icin_menuden_seci")}</div> : cart.length > 0 ? <div className="space-y-2">
                    {cart.map(c => <div key={c.item_id} className="flex items-center justify-between gap-2 p-2 bg-gray-50 rounded">
                        <div className="flex-1 min-w-0">
                          <div className="font-medium text-sm truncate">{c.item_name}</div>
                          <div className="text-xs text-gray-600">
                            {money(c.unit_price)} / adet</div>
                        </div>
                        <div className="flex items-center gap-1">
                          <Button size="sm" variant="outline" onClick={() => changeQty(c.item_id, -1)} data-testid={`cart-minus-${c.item_id}`}>
                            <Minus className="w-3 h-3" />
                          </Button>
                          <span className="w-7 text-center font-medium">{c.quantity}</span>
                          <Button size="sm" variant="outline" onClick={() => changeQty(c.item_id, 1)} data-testid={`cart-plus-${c.item_id}`}>
                            <Plus className="w-3 h-3" />
                          </Button>
                        </div>
                      </div>)}
                  </div> : null}

                {(cart.length > 0 || activeOrder) && <div className="border-t pt-3 space-y-1 text-sm" data-testid="cart-totals">
                    {activeOrder ? <div className="flex justify-between">
                      <span>Yeni eklenenler (KDV dahil)</span><span>{money(pendingTotal)}</span>
                    </div> : <>
                      <div className="flex justify-between">
                        <span>{t("cm.pages_POSWaiterTerminal.ara_toplam")} (KDV hariç)</span><span>{money(subtotal)}</span>
                      </div>
                      <div className="flex justify-between">
                        <span>KDV</span><span>{money(tax)}</span>
                      </div>
                    </>}
                    <div className="flex justify-between font-bold text-base border-t pt-1">
                      <span>{t("cm.pages_POSWaiterTerminal.toplam")}</span>
                      <span className="text-amber-700">{money(total)}</span>
                    </div>
                  </div>}
              </CardContent>
            </Card>

            {/* Payment actions */}
            {(cart.length > 0 || activeOrder) && <Card>
                <CardContent className="p-3 space-y-3">
                  {cart.length > 0 && <Button className="w-full bg-amber-600 hover:bg-amber-700" disabled={loading} onClick={sendToKitchen} data-testid="send-kitchen">
                    <Send className="w-4 h-4 mr-2" />{activeOrder ? 'Yeni Ürünleri Mutfağa Gönder' : 'Mutfağa Gönder ve Adisyonu Aç'}
                  </Button>}
                  <div className="grid grid-cols-2 gap-2">
                    <Button variant="outline" disabled={loading} onClick={() => submitOrder('cash')} data-testid="pay-cash">
                      <Banknote className="w-4 h-4 mr-2" />{t("cm.pages_POSWaiterTerminal.nakit")}</Button>
                    <Button variant="outline" disabled={loading} onClick={() => submitOrder('card')} data-testid="pay-card">
                      <CreditCard className="w-4 h-4 mr-2" />{t("cm.pages_POSWaiterTerminal.kart")}</Button>
                  </div>
                  <Button variant="outline" className="w-full" disabled={loading} onClick={() => setSplitOpen(value => !value)} data-testid="toggle-split-payment">
                    <Split className="w-4 h-4 mr-2" />Hesabı Böl / Karma Öde
                  </Button>
                  {splitOpen && <div className="rounded-lg border bg-gray-50 p-3 space-y-3" data-testid="split-payment-panel">
                    <div className="grid grid-cols-2 gap-2">
                      <label className="text-xs font-medium text-gray-700">Kişi / ödeme sayısı
                        <Input type="number" min="2" max="8" value={splitCount} onChange={event => changeSplitCount(event.target.value)} />
                      </label>
                      <label className="text-xs font-medium text-gray-700">Bahşiş
                        <Input type="number" min="0" step="0.01" value={tipAmount} onChange={event => setTipAmount(event.target.value)} />
                      </label>
                    </div>
                    <div className="space-y-2">
                      {Array.from({ length: splitCount }, (_, index) => {
                        const cents = Math.round((total + Number(tipAmount || 0)) * 100);
                        const base = Math.floor(cents / splitCount);
                        const amount = (base + (index === splitCount - 1 ? cents - base * splitCount : 0)) / 100;
                        return <div key={index} className="flex items-center justify-between gap-2 rounded border bg-white px-2 py-1.5 text-sm">
                          <span>{index + 1}. ödeme · <strong>{money(amount)}</strong></span>
                          <select aria-label={`${index + 1}. ödeme yöntemi`} className="h-8 rounded border px-2" value={splitMethods[index] || 'cash'} onChange={event => setSplitMethods(previous => previous.map((method, methodIndex) => methodIndex === index ? event.target.value : method))}>
                            <option value="cash">Nakit</option><option value="card">Kart</option>
                          </select>
                        </div>;
                      })}
                    </div>
                    <Button className="w-full" disabled={loading} onClick={submitSplitPayment} data-testid="submit-split-payment">Bölünmüş Ödemeyi Tamamla</Button>
                  </div>}

                  {/* Room charge */}
                  <div className="border-t pt-3 space-y-2">
                    <div className="flex items-center gap-2 text-sm font-semibold">
                      <BedDouble className="w-4 h-4 text-amber-600" />{t("cm.pages_POSWaiterTerminal.odaya_yaz")}</div>
                    {!roomBooking ? <>
                        <Input value={guestSearch} onChange={e => setGuestSearch(e.target.value)} onFocus={() => {
                  if (inhouse.length === 0) loadInhouse();
                }} placeholder={t("cm.pages_POSWaiterTerminal.misafir_adi_oda_no")} data-testid="room-guest-search" />
                        <div className="max-h-40 overflow-y-auto space-y-1">
                          {filteredInhouse.map(b => <button key={b.id} onClick={() => setRoomBooking(b)} data-testid={`inhouse-${b.id}`} className="w-full text-left p-2 rounded border hover:bg-amber-50 text-sm">
                              <span className="font-medium">
                                {b.guest?.full_name || b.guest_name || 'Misafir'}
                              </span>
                              {(b.room?.room_number || b.room_number) && <span className="text-gray-500">{t("cm.pages_POSWaiterTerminal._oda")}{b.room?.room_number || b.room_number}</span>}
                            </button>)}
                          {loadingInhouse && <div className="text-xs text-gray-500 p-2 flex items-center gap-2"><Loader2 className="w-3.5 h-3.5 animate-spin" /> Konaklayan misafirler yükleniyor…</div>}
                          {!loadingInhouse && inhouse.length === 0 && guestSearch && <div className="text-xs text-gray-500 p-2">Konaklayan misafir bulunamadı.</div>}
                          {inhouse.length > 0 && filteredInhouse.length === 0 && <div className="text-xs text-gray-500 p-2">{t("cm.pages_POSWaiterTerminal.eslesme_yok")}</div>}
                        </div>
                      </> : <div className="flex items-center justify-between p-2 rounded bg-amber-50 text-sm">
                        <span>
                          <span className="font-medium">
                            {roomBooking.guest?.full_name || roomBooking.guest_name || 'Misafir'}
                          </span>
                          {(roomBooking.room?.room_number || roomBooking.room_number) && <span className="text-gray-600">{t("cm.pages_POSWaiterTerminal._oda")}{roomBooking.room?.room_number || roomBooking.room_number}</span>}
                        </span>
                        <Button size="sm" variant="ghost" onClick={() => { clearSignature(); setRoomBooking(null); }}>{t("cm.pages_POSWaiterTerminal.degistir")}</Button>
                      </div>}

                    {roomBooking && <div className="space-y-1">
                        <input
                          className="w-full rounded border px-2 py-1 text-sm"
                          placeholder="Bileklik kodu (her şey dahil, gerekiyorsa)"
                          value={wristbandCode}
                          onChange={(e) => setWristbandCode(e.target.value)}
                          data-testid="wristband-code"
                        />
                        <div className="flex items-center justify-between">
                          <span className="text-xs text-gray-600">{t("cm.pages_POSWaiterTerminal.misafir_imzasi")}</span>
                          <Button size="sm" variant="ghost" onClick={clearSignature} data-testid="signature-clear">
                            <Eraser className="w-3 h-3 mr-1" />{t("cm.pages_POSWaiterTerminal.temizle")}</Button>
                        </div>
                        <canvas ref={canvasRef} width={320} height={120} className="w-full h-28 border rounded bg-white touch-none" data-testid="signature-pad" onMouseDown={startDraw} onMouseMove={moveDraw} onMouseUp={endDraw} onMouseLeave={endDraw} onTouchStart={startDraw} onTouchMove={moveDraw} onTouchEnd={endDraw} />
                        <Button className="w-full" disabled={loading} onClick={() => submitOrder('room_charge')} data-testid="pay-room">
                          <Check className="w-4 h-4 mr-2" />
                          {loading ? 'Gönderiliyor…' : 'Odaya Yaz ve Onayla'}
                        </Button>
                      </div>}
                  </div>
                </CardContent>
              </Card>}

            {/* Last order summary (adisyon no + business date visible) */}
            {lastOrder && <Card className="border-l-4 border-l-green-500 bg-green-50/40" data-testid="last-order">
                <CardContent className="p-3 text-sm space-y-1">
                  <div className="font-semibold flex items-center gap-2 text-green-700">
                    <Check className="w-4 h-4" />{t("cm.pages_POSWaiterTerminal.son_adisyon")}</div>
                  {lastOrder.adisyon_number != null && <div className="flex justify-between">
                      <span>{t("cm.pages_POSWaiterTerminal.adisyon_no")}</span>
                      <span className="font-bold" data-testid="last-adisyon-number">#{lastOrder.adisyon_number}</span>
                    </div>}
                  {lastOrder.business_date && <div className="flex justify-between text-gray-600">
                      <span className="flex items-center gap-1">
                        <Calendar className="w-3 h-3" />{t("cm.pages_POSWaiterTerminal.is_gunu")}</span>
                      <span data-testid="last-business-date">{lastOrder.business_date}</span>
                    </div>}
                  {lastOrder.total_amount != null && <div className="flex justify-between">
                      <span>{t("cm.pages_POSWaiterTerminal.toplam")}</span>
                      <span>{formatCurrency(lastOrder.total_amount, lastOrder.currency || currency)}</span>
                  </div>}
                  {canCorrectCheck && <Button variant="outline" className="w-full mt-2 border-red-200 text-red-700 hover:bg-red-50" disabled={loading || lastOrder.refunded} onClick={refundLastOrder} data-testid="refund-last-order">
                    <RotateCcw className="w-4 h-4 mr-2" />{lastOrder.refunded ? 'İade edildi' : 'Tam iade yap'}
                  </Button>}
                  <POSReceipt orderId={lastOrder.id} />
                </CardContent>
              </Card>}
          </div>
        </div>}
      {lastOrder && step !== STEPS.ORDER && <Card className="mt-4 border-green-200" data-testid="last-order">
        <CardContent className="space-y-2 p-4 text-sm">
          <strong>Son adisyon: {lastOrder.order_number || lastOrder.id}</strong>
          <p>{formatCurrency(lastOrder.total_amount, lastOrder.currency || currency)}</p>
          <POSReceipt orderId={lastOrder.id} />
          {canCorrectCheck && <Button variant="outline" className="ml-2" disabled={loading || lastOrder.refunded} onClick={refundLastOrder} data-testid="refund-last-order">
            {lastOrder.refunded ? 'İade edildi' : 'Tam iade yap'}
          </Button>}
        </CardContent>
      </Card>}
      <POSCashShiftDialog outlet={outlet} open={cashShiftNeeded} onClose={() => setCashShiftNeeded(false)} />
    </div>;
};
export default POSWaiterTerminal;
