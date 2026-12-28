import React, { useEffect, useState, useCallback, useRef, useMemo } from "react";
import { useParams, useSearchParams } from "react-router-dom";
import axios from "axios";
import { Card, CardContent, CardHeader, CardTitle, CardFooter } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Loader2, Hotel, AlertTriangle, CheckCircle2, Minus, Plus, MessageSquare, ChevronLeft, ChevronRight, ClipboardList, ConciergeBell, BookOpen, LockKeyhole } from "lucide-react";
import { ICONS, LANGS, UI, LOCALE, DEPT_LABELS, DEPT_ICONS, DEPT_DESCRIPTIONS, EXPERIENCE_COPY, REQUEST_PROGRESS } from "./constants";
import { useGuestCart } from "./hooks/useGuestCart";
import { ROOM_EXPERIENCE } from "./roomExperienceCopy";
import GuestStayActivity, { HotelContact } from "./GuestStayActivity";
import GuestActivityBooking from "./GuestActivityBooking";
import { getLabel, getLocalizedText } from "./roomServiceLabels";
import GuestGuide from "./GuestGuide";
import { STAY_COPY } from "./stayCopy";

const QUICK_SERVICES = [
  "housekeeping.extra_bath_towel",
  "housekeeping.room_cleaning",
  "technical.wifi_problem",
  "reception.late_checkout",
];

function getLocalDateString(offsetDays = 0) {
  const d = new Date();
  d.setDate(d.getDate() + offsetDays);
  const pad = n => n.toString().padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function formatRoomCharge(minor, currency, lang) {
  try {
    return new Intl.NumberFormat(LOCALE[lang] || "tr-TR", { style: "currency", currency }).format((Number(minor) || 0) / 100);
  } catch {
    return `${((Number(minor) || 0) / 100).toFixed(2)} ${currency}`;
  }
}

// ----------------------------------------------------------------------
// SERVICE INPUT COMPONENT
// ----------------------------------------------------------------------
function ServiceInput({ service, cartItem, onChange, t, accent, lang, experience }) {
  const type = service.input_type;
  const config = service.input_config || {};
  
  if (type === "one_tap") {
    const isSelected = !!cartItem;
    return (
      <Button 
        variant={isSelected ? "default" : "outline"}
        onClick={() => isSelected ? onChange(null) : onChange({ value: {} })}
        className={
          "mt-3 min-h-11 w-auto self-end rounded-xl px-5 font-semibold " +
          (isSelected ? "bg-teal-900 text-white hover:bg-teal-800" : "border-teal-200 text-teal-900 hover:bg-teal-50")
        }
        aria-pressed={isSelected}
      >
        {isSelected ? experience.serviceAdded : experience.serviceAdd}
      </Button>
    );
  }

  if (type === "quantity") {
    const copy = ROOM_EXPERIENCE[lang] || ROOM_EXPERIENCE.en;
    const qty = cartItem?.value?.quantity;
    const min = config.min ?? 1;
    const max = config.max ?? 99;
    const def = config.default ?? min;
    const currentQty = qty === undefined ? 0 : qty;
    
    return (
      <div className="mt-2 flex flex-col gap-2">
        <div className="flex items-center justify-between bg-slate-50 rounded-lg p-1">
          <Button 
            variant="ghost" 
            size="icon" 
            onClick={() => {
              if (currentQty === 0) return;
              if (currentQty > min) {
                 onChange({ value: { quantity: currentQty - 1 } });
              }
            }}
            disabled={currentQty <= min}
            aria-label={copy.decrease}
            className="h-8 w-8 min-w-[44px] min-h-[44px]"
          >
            <Minus className="w-4 h-4" />
          </Button>
          <span className="font-semibold text-base min-w-[32px] text-center" data-testid={`qty-${service.service_code}`}>{currentQty}</span>
          <Button 
            variant="ghost" 
            size="icon" 
            onClick={() => {
               if (currentQty === 0) {
                 onChange({ value: { quantity: def } });
               } else if (currentQty < max) {
                 onChange({ value: { quantity: currentQty + 1 } });
               }
            }}
            disabled={currentQty >= max && currentQty > 0}
            aria-label={copy.increase}
            className="h-8 w-8 min-w-[44px] min-h-[44px]"
            style={{ color: accent }}
          >
            <Plus className="w-4 h-4" />
          </Button>
        </div>
        {cartItem && (
          <Button variant="ghost" size="sm" onClick={() => onChange(null)} className="text-red-500 self-start p-0 h-auto min-h-[44px]">
            {t.remove}
          </Button>
        )}
      </div>
    );
  }

  if (type === "single_choice") {
    const opts = config.options || [];
    const selected = cartItem?.value?.selected_options?.[0] || "";
    return (
      <div className="mt-2 flex flex-col gap-2">
        <Select value={selected} onValueChange={(val) => onChange({ value: { selected_options: [val] } })}>
          <SelectTrigger aria-label={t.selectOption} className="w-full min-h-[44px]"><SelectValue placeholder={t.selectOption} /></SelectTrigger>
          <SelectContent>
            {opts.map(o => (
              <SelectItem key={o.code} value={o.code}>{getLabel(o, lang, o.code)}</SelectItem>
            ))}
          </SelectContent>
        </Select>
        {cartItem && (
          <Button variant="ghost" size="sm" onClick={() => onChange(null)} className="text-red-500 self-start p-0 h-auto min-h-[44px]">
            {t.remove}
          </Button>
        )}
      </div>
    );
  }

  if (type === "multi_choice") {
    const opts = config.options || [];
    const selected = cartItem?.value?.selected_options || [];
    const minSel = config.min_selections ?? 0;
    const maxSel = config.max_selections ?? 99;

    return (
      <div className="mt-2 flex flex-col gap-2">
        {opts.map(o => {
          const checked = selected.includes(o.code);
          const disabled = !checked && selected.length >= maxSel;
          return (
            <label key={o.code} className={`flex items-center gap-2 min-h-[44px] ${disabled ? "opacity-50 cursor-not-allowed" : "cursor-pointer"}`}>
              <input 
                type="checkbox" 
                checked={checked} 
                disabled={disabled}
                onChange={(e) => {
                  let newSel = e.target.checked ? [...selected, o.code] : selected.filter(x => x !== o.code);
                  newSel = [...new Set(newSel)]; // ensure no duplicates
                  
                  // if min_selections > 0, we still allow UI removal but backend will reject if we submit below min
                  // we will let the cart remove it entirely if length becomes 0 and min_selections is 0
                  if (newSel.length === 0 && minSel === 0) onChange(null);
                  else onChange({ value: { selected_options: newSel } });
                }}
                className="w-5 h-5 rounded border-slate-300"
                style={{ accentColor: accent }}
              />
              <span className="text-sm">{getLabel(o, lang, o.code)}</span>
            </label>
          );
        })}
        {cartItem && minSel > 0 && selected.length < minSel && (
           <span className="text-xs text-red-500">Lütfen en az {minSel} seçim yapın</span>
        )}
        {cartItem && (
          <Button variant="ghost" size="sm" onClick={() => onChange(null)} className="text-red-500 self-start p-0 h-auto min-h-[44px]">
            {t.remove}
          </Button>
        )}
      </div>
    );
  }

  if (type === "date" || type === "time" || type === "datetime") {
    const key = `${type}_value`;
    const val = cartItem?.value?.[key] || "";
    
    let inputType = "date";
    let min = undefined;
    let max = undefined;
    let step = undefined;

    if (type === "date" || type === "datetime") {
      const minDays = config.min_days_ahead ?? 0;
      const maxDays = config.max_days_ahead ?? 365;
      
      if (type === "date") {
        inputType = "date";
        min = getLocalDateString(minDays);
        max = getLocalDateString(maxDays);
      } else {
        inputType = "datetime-local";
        min = getLocalDateString(minDays) + "T00:00";
        max = getLocalDateString(maxDays) + "T23:59";
      }
    }

    if (type === "time") {
      inputType = "time";
    }

    if (type === "time" || type === "datetime") {
      if (config.interval_minutes) {
        step = config.interval_minutes * 60;
      }
    }

    return (
      <div className="mt-3 flex flex-col gap-2">
        <Label htmlFor={`guest-service-${service.service_code}`} className="text-xs font-semibold text-slate-600">
          {type === "time" ? experience.selectTime : type === "date" ? t.date : t.datetime}
        </Label>
        <Input
          id={`guest-service-${service.service_code}`}
          aria-label={type === "time" ? experience.selectTime : type === "date" ? t.date : t.datetime}
          type={inputType}
          value={val}
          min={min}
          max={max}
          step={step}
          onChange={(e) => {
            if (!e.target.value) {
               onChange(null);
               return;
            }
            
            const selectedVal = e.target.value;
            if (min && selectedVal < min) return;
            if (max && selectedVal > max) return;
            
            if ((type === "time" || type === "datetime") && config.interval_minutes) {
               const timePart = type === "datetime" ? selectedVal.split('T')[1] : selectedVal;
               if (timePart) {
                  const [hh, mm] = timePart.split(':');
                  const totalMins = parseInt(hh || 0) * 60 + parseInt(mm || 0);
                  if (totalMins % config.interval_minutes !== 0) return;
               }
            }
            
            onChange({ value: { [key]: selectedVal } });
          }}
          className="min-h-[46px] w-full rounded-xl bg-white text-base sm:max-w-xs"
        />
        {cartItem && (
          <Button variant="ghost" size="sm" onClick={() => onChange(null)} className="text-red-500 self-start p-0 h-auto min-h-[44px]">
            {t.remove}
          </Button>
        )}
      </div>
    );
  }

  return <div className="mt-2 text-xs text-red-500">{t.unsupportedInput}</div>;
}


// ----------------------------------------------------------------------
// MAIN EXPORT
// ----------------------------------------------------------------------
export default function RoomRequestPage() {
  const { tenantId, roomId } = useParams();
  const [params] = useSearchParams();
  const token = params.get("t");
  return <RoomRequestExperience key={JSON.stringify([tenantId, roomId, token])} {...{ tenantId, roomId, token }} />;
}

function RoomRequestExperience({ tenantId, roomId, token }) {

  const [lang, setLang] = useState(() => {
    const nav = (typeof navigator !== "undefined" && navigator.language) ? navigator.language.slice(0, 2) : "tr";
    return UI[nav] ? nav : "tr";
  });
  const t = UI[lang] || UI.tr;
  const experience = EXPERIENCE_COPY[lang] || EXPERIENCE_COPY.en;
  const copy = ROOM_EXPERIENCE[lang] || ROOM_EXPERIENCE.en;
  const stayCopy = STAY_COPY[lang] || STAY_COPY.en;
  const progress = REQUEST_PROGRESS[lang] || REQUEST_PROGRESS.en;
  const rtl = lang === "ar";
  const apiPath = `/public/room-qr/${tenantId}/${roomId}`;
  const storageKey = "room-qr-stay:" + apiPath;

  // Core mode & views
  const [mode, setMode] = useState("loading"); // loading, catalogue, legacy, unavailable, error
  const [view, setView] = useState("departments"); // departments, services, review, success
  const [area, setArea] = useState("services");
  
  // Data
  const [meta, setMeta] = useState(null);
  const [hotelPhone, setHotelPhone] = useState(null);
  const [guestSession, setGuestSession] = useState(null);
  const [catalogueData, setCatalogueData] = useState({ departments: [], services: [] });
  const [selectedDeptCode, setSelectedDeptCode] = useState(null);
  const [featuredService, setFeaturedService] = useState(null);
  const [birthDate, setBirthDate] = useState("");
  const [documentSuffix, setDocumentSuffix] = useState("");
  const [accessError, setAccessError] = useState("");
  const [verifying, setVerifying] = useState(false);
  const [unread, setUnread] = useState({ requests: 0, contact: 0 });
  const publicMetaRef = useRef(null);
  const accessRef = useRef(null);
  const loadSequence = useRef(0);

  // Cart
  const cartState = useGuestCart();
  const { clearCart } = cartState;

  // Legacy fallback states
  const [legacyCategory, setLegacyCategory] = useState(null);
  const [legacyDescription, setLegacyDescription] = useState("");
  const [legacyPriority, setLegacyPriority] = useState("normal");

  // Submit state
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState("");
  const [submittedItems, setSubmittedItems] = useState([]);
  const [refreshHistory, setRefreshHistory] = useState(0);
  const [roomChargeConsent, setRoomChargeConsent] = useState(false);
  const submitGuard = useRef(false);

  const onExpired = useCallback(() => {
    accessRef.current = null;
    loadSequence.current += 1;
    try { window.sessionStorage.removeItem(storageKey); } catch { /* Storage is optional. */ }
    setGuestSession(null);
    setBirthDate("");
    setDocumentSuffix("");
    setArea("services");
    setView("departments");
    setSelectedDeptCode(null);
    setLegacyCategory(null);
    setLegacyDescription("");
    setAccessError("");
    setSubmittedItems([]);
    setUnread({ requests: 0, contact: 0 });
    setRoomChargeConsent(false);
    clearCart();
    setMode(publicMetaRef.current?.requires_guest_identity ? "locked" : "unavailable");
  }, [storageKey, clearCart]);

  const loadData = useCallback(async (identity = null) => {
    const sequence = ++loadSequence.current;
    const isCurrent = () => sequence === loadSequence.current;
    if (!token) {
      onExpired();
      return;
    }
    try {
      if (!publicMetaRef.current) {
        const metaRes = await axios.get(apiPath, { params: { t: token } });
        if (!isCurrent()) return;
        publicMetaRef.current = metaRes.data;
        setMeta(metaRes.data);
      }

      const requiresIdentity = publicMetaRef.current?.requires_guest_identity;
      let current = accessRef.current;
      if (!current && requiresIdentity && !identity) {
        try {
          const saved = JSON.parse(window.sessionStorage.getItem(storageKey) || "null");
          if (typeof saved?.session === "string" && Date.parse(saved.expires) > Date.now()) current = saved;
        } catch { /* Storage is optional. */ }
        if (!current) {
          setMode("locked");
          return;
        }
      }
      let sessionStr = current?.session;
      try {
        if (!sessionStr) {
          const sessionRes = await axios.post(apiPath + "/session", requiresIdentity ? identity : null, { params: { t: token } });
          if (!isCurrent()) return;
          sessionStr = sessionRes.data.session_token;
          current = { session: sessionStr, expires: sessionRes.data.expires_at, phone: sessionRes.data.contact_phone };
          if (requiresIdentity) {
            try { window.sessionStorage.setItem(storageKey, JSON.stringify(current)); } catch { /* Storage is optional. */ }
          }
        }
        accessRef.current = current;
        setHotelPhone(/^\+?\d{7,15}$/.test(current.phone) ? current.phone : null);
        setGuestSession(sessionStr);
        setBirthDate("");
        setDocumentSuffix("");
      } catch (sessionErr) {
        if (!isCurrent()) return;
        const status = sessionErr.response?.status;
        if (requiresIdentity) {
          const reason = status === 429 ? "limit" : [401, 403, 410].includes(status) ? "invalid" : "network";
          setAccessError(reason);
          setMode("locked");
          return;
        }
        if (status === 401 || status === 403 || status === 410) {
          onExpired();
          return;
        } else if (status === 429) {
          setSubmitError(t.rateLimit);
          setMode("error");
          return;
        }
        throw sessionErr; 
      }

      // Fetch catalogue
      try {
        const catRes = await axios.get(apiPath + "/catalogue", {
          params: { lang },
          headers: { "X-Guest-Session": sessionStr }
        });
        if (!isCurrent()) return;
        
        if (catRes.status === 200) {
          if (!catRes.data || !Array.isArray(catRes.data.departments) || !Array.isArray(catRes.data.services)) {
             setSubmitError(t.loadError);
             setMode("error");
             return;
          }
          
          let valid = true;
          const deptCodes = new Set();
          for (const d of catRes.data.departments) {
             if (!d.department_code) valid = false;
             deptCodes.add(d.department_code);
          }
          
          const sCodes = new Set();
          const SUPPORTED_TYPES = ["one_tap", "quantity", "single_choice", "multi_choice", "date", "time", "datetime"];
          
          for (const s of catRes.data.services) {
             if (!s.service_code || sCodes.has(s.service_code)) valid = false;
             sCodes.add(s.service_code);
             if (!deptCodes.has(s.department_code)) valid = false;
             if (!SUPPORTED_TYPES.includes(s.input_type)) valid = false;
             if (s.input_config === null || typeof s.input_config !== "object" || Array.isArray(s.input_config)) valid = false;
          }

          if (!valid) {
             setSubmitError(t.loadError);
             setMode("error");
             return;
          }

          setCatalogueData(catRes.data);
          setMode("catalogue");
        }
      } catch (catErr) {
        if (!isCurrent()) return;
        const status = catErr.response?.status;
        if (status === 404) {
          setMode("legacy");
        } else if (status === 401 || status === 403 || status === 410) {
          onExpired();
        } else if (status === 429) {
          setSubmitError(t.rateLimit);
          setMode("error");
        } else if (status >= 500 || !catErr.response) {
          setSubmitError(t.networkError || "Network error");
          setMode("error");
        } else {
          setSubmitError(t.loadError);
          setMode("error");
        }
      }
    } catch (e) {
       if (!isCurrent()) return;
       const status = e.response?.status;
       if (status === 401 || status === 403 || status === 410) {
         onExpired();
       } else if (status === 429) {
         setSubmitError(t.rateLimit);
         setMode("error");
       } else {
         setSubmitError(t.networkError || "Network error");
         setMode("error");
       }
    }
  }, [apiPath, token, lang, t, onExpired, storageKey]);

  useEffect(() => {
    loadData();
    return () => { loadSequence.current += 1; };
  }, [loadData]);

  const verifyStay = async event => {
    event.preventDefault();
    if (verifying || !birthDate || !/^[0-9A-Z]{4}$/.test(documentSuffix)) return;
    setVerifying(true);
    setAccessError("");
    try { await loadData({ birth_date: birthDate, document_suffix: documentSuffix }); }
    finally { setVerifying(false); }
  };

  const submitLegacy = async () => {
    if (!legacyCategory || submitting || !guestSession) return;
    if (submitGuard.current) return;
    submitGuard.current = true;
    setSubmitting(true);
    setSubmitError("");
    try {
      const selectedCat = meta.categories.find(c => c.id === legacyCategory);
      const catLabel = selectedCat?.labels[lang] || selectedCat?.labels.en || legacyCategory;
      const finalDesc = legacyDescription.trim() || catLabel;

      await axios.post(`/public/room-qr/${tenantId}/${roomId}/submit`, {
        category: legacyCategory, description: finalDesc, priority: legacyPriority, language: lang,
      }, { headers: { "X-Guest-Session": guestSession } });
      setSubmittedItems([catLabel]);
      setRefreshHistory(previous => previous + 1);
      setView("success");
    } catch (e) {
      handleSubmitError(e);
    } finally {
      submitGuard.current = false;
      setSubmitting(false);
    }
  };

  const submitStructured = async () => {
    if (cartState.cart.length === 0 || submitting || !guestSession) return;
    if (submitGuard.current) return;
    
    // Validate min_selections for multi_choice
    for (const item of cartState.cart) {
      const config = item.catalogueItem?.input_config || {};
      if (item.input_type === "multi_choice" && config.min_selections > 0) {
        const len = item.value?.selected_options?.length || 0;
        if (len < config.min_selections) {
          setSubmitError(getLabel(item.catalogueItem, lang, item.service_code) + " · " + copy.invalidRequest);
          return;
        }
      }
    }
    
    submitGuard.current = true;
    setSubmitting(true);
    setSubmitError("");

    let key, payload;
    if (cartState.snapshot && cartState.snapshot.payload?.confirm_room_charge === roomChargeConsent) {
      key = cartState.snapshot.key;
      payload = cartState.snapshot.payload;
    } else {
      key = cartState.generateIdempotencyKey();
      payload = {
        language: lang,
        idempotency_key: key,
        confirm_room_charge: roomChargeConsent,
        items: cartState.cart.map(c => {
           const obj = { service_code: c.service_code };
           if (c.value && Object.keys(c.value).length > 0) obj.value = c.value;
           if (c.note?.trim()) obj.note = c.note.trim();
           return obj;
        })
      };
      cartState.setSnapshot({ key, payload });
    }

    try {
      const readableItems = cartState.cart.map((item) =>
        getLabel(item.catalogueItem, lang, item.service_code),
      );
      await axios.post(`/public/room-qr/${tenantId}/${roomId}/submit`, payload, {
        headers: { "X-Guest-Session": guestSession }
      });
      cartState.clearCart();
      setRoomChargeConsent(false);
      setSubmittedItems(readableItems);
      setRefreshHistory(previous => previous + 1);
      setView("success");
    } catch (e) {
      handleSubmitError(e);
    } finally {
      submitGuard.current = false;
      setSubmitting(false);
    }
  };

  const handleSubmitError = (e) => {
    const status = e.response?.status;
    if (status === 401 || status === 403 || status === 410) {
      onExpired();
    } else if (status === 409) {
      setSubmitError(copy.sameTimeConflict);
    } else if (status === 429) {
      setSubmitError(t.rateLimit);
    } else {
      setSubmitError([400, 422].includes(status) ? copy.invalidRequest : copy.sendFailed);
    }
  };

  const resetFlow = () => {
    setView("departments");
    setArea("services");
    setSelectedDeptCode(null);
    setFeaturedService(null);
    setLegacyCategory(null);
    setLegacyDescription("");
    setLegacyPriority("normal");
    setSubmitError("");
    setSubmittedItems([]);
    setRoomChargeConsent(false);
    if (typeof window !== "undefined") window.scrollTo({ top: 0, behavior: "smooth" });
  };

  const accent = /^#[0-9a-f]{6}$/i.test(meta?.primary_color) ? meta.primary_color : "#087e80";

  if (mode === "loading") {
    return (
      <div lang={lang} dir={rtl ? "rtl" : "ltr"} role="status" className="flex min-h-screen flex-col items-center justify-center gap-3 bg-slate-50 text-sm text-slate-700">
        <Loader2 className="h-8 w-8 animate-spin text-teal-800" aria-hidden="true" />
        {copy.loading}
      </div>
    );
  }

  if (mode === "unavailable") {
    return (
      <div lang={lang} dir={rtl ? "rtl" : "ltr"} className="min-h-screen flex items-center justify-center p-6 bg-slate-50">
        <Card className="max-w-md w-full shadow-xl">
          <CardContent className="p-8 text-center">
            <div className="flex justify-center mb-4"><AlertTriangle className="w-14 h-14 text-slate-400" /></div>
            <h2 className="text-xl font-semibold mb-2">{t.unavailableTitle}</h2>
            <p className="mb-4 text-sm leading-6 text-slate-600">{copy.noSession}</p>
            <Button type="button" variant="outline" className="mb-4 min-h-11 w-full" onClick={() => loadData()}>{t.tryAgain}</Button>
            {hotelPhone && <HotelContact phone={hotelPhone} copy={copy} />}
          </CardContent>
        </Card>
      </div>
    );
  }

  if (mode === "error" && !guestSession) {
    return (
      <div lang={lang} dir={rtl ? "rtl" : "ltr"} className="min-h-screen flex items-center justify-center p-6 bg-slate-50">
        <Card className="max-w-md w-full shadow-xl">
          <CardContent className="p-8 text-center space-y-4">
            <div className="flex justify-center mb-4"><AlertTriangle className="w-14 h-14 text-red-600" /></div>
            <h2 className="text-xl font-semibold mb-2">{t.errorTitle}</h2>
            <p className="text-gray-600 text-sm">{submitError || t.loadError}</p>
            <Button onClick={() => loadData()} className="w-full mt-4">{t.tryAgain}</Button>
          </CardContent>
        </Card>
      </div>
    );
  }

  const renderHeader = () => (
    <header className="relative overflow-hidden bg-[#102b35] text-white">
      <div className="pointer-events-none absolute inset-0 opacity-30" style={{ background: "radial-gradient(ellipse at top right, " + accent + ", transparent 60%)" }} />
      <div className="relative mx-auto max-w-4xl px-4 pb-14 pt-[max(1.25rem,env(safe-area-inset-top))] sm:px-8 sm:pb-16">
        <div className="flex items-center justify-between gap-3">
          <div className="flex min-w-0 items-center gap-3">
            {meta.hotel_logo ? (
              <img src={meta.hotel_logo} alt="" referrerPolicy="no-referrer" className="h-11 w-11 shrink-0 rounded-xl bg-white object-contain p-1.5" />
            ) : (
              <div className="grid h-11 w-11 shrink-0 place-items-center rounded-xl border border-white/20 bg-white/10">
                <Hotel className="h-5 w-5" aria-hidden="true" />
              </div>
            )}
            <span className="min-w-0 break-words text-sm font-semibold sm:text-base">{meta.hotel_name}</span>
          </div>
          <Select value={lang} onValueChange={setLang}>
            <SelectTrigger aria-label={t.language} className="h-11 w-[105px] shrink-0 rounded-xl border-white/20 bg-white/10 px-2.5 text-white shadow-none sm:w-32">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {LANGS.map(language => <SelectItem key={language.code} value={language.code} lang={language.code}>{language.label}</SelectItem>)}
            </SelectContent>
          </Select>
        </div>
        <div className="mt-8 flex flex-wrap items-end justify-between gap-x-6 gap-y-4 sm:mt-10">
          <div className="min-w-0">
            <h1 className="text-3xl font-semibold tracking-tight sm:text-4xl">{experience.guestServices}</h1>
            <p className="mt-2 text-sm leading-6 text-slate-200 sm:text-base">{experience.heroSubtitle}</p>
          </div>
          <div className="inline-flex items-center gap-2 rounded-full border border-white/20 bg-white/10 px-3 py-1.5 text-sm">
            <span>{t.room}</span><bdi className="font-semibold">{meta.room_number}</bdi>
          </div>
        </div>
      </div>
    </header>
  );

  const changeArea = next => {
    setArea(next);
    window.scrollTo({ top: 0, behavior: "auto" });
  };

  const openDepartment = (code, feature = null) => {
    setSelectedDeptCode(code);
    setFeaturedService(feature);
    setView("services");
  };

  const quickServices = QUICK_SERVICES
    .map(code => catalogueData.services.find(service => service.service_code === code))
    .filter(Boolean);

  const selectedServices = catalogueData.services.filter(service => service.department_code === selectedDeptCode);
  const featured = selectedServices.find(service => service.service_code === featuredService);
  const displayedServices = featured ? [featured, ...selectedServices.filter(service => service !== featured)] : selectedServices;
  const submitFeedback = submitError && (
    <p role="alert" className="rounded-xl bg-red-50 px-3 py-2.5 text-sm text-red-900">{submitError}</p>
  );

  const renderSuccess = () => (
          <Card className="rounded-[1.75rem] border-0 shadow-[0_18px_50px_-30px_rgba(15,23,42,0.5)]">
            <CardContent className="p-5 text-center sm:p-8">
              <div className="mx-auto mb-4 grid h-14 w-14 place-items-center rounded-2xl bg-emerald-50">
                <CheckCircle2 className="h-8 w-8 text-emerald-700" />
              </div>
              <h2 className="text-2xl font-bold mb-2">{t.sent}</h2>
              <p className="text-gray-600 mb-6">{copy.seeUpdates}</p>
              
              {submittedItems.length > 0 && (
                <div className="mb-6 rounded-2xl border border-emerald-100 bg-emerald-50/80 p-4 text-start" data-testid="success-summary">
                  <div className="mb-2 text-xs font-semibold uppercase tracking-[0.12em] text-emerald-600/70">
                    {t.requestSummary}
                  </div>
                  <div className="space-y-2">
                    {submittedItems.map((label, index) => (
                      <div key={`${label}-${index}`} className="flex items-center gap-2 text-sm font-medium text-slate-800">
                        <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600" />
                        <span>{label}</span>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              <div className="grid gap-2 sm:grid-cols-2">
                <Button onClick={() => { setView("departments"); setSelectedDeptCode(null); changeArea("requests"); }} className="min-h-11 bg-teal-900 text-white hover:bg-teal-800">{copy.followRequest}</Button>
                <Button onClick={resetFlow} variant="outline" className="min-h-11">{t.newReq}</Button>
              </div>
            </CardContent>
          </Card>
  );

  const renderLegacy = () => (
!selectedDeptCode ? (
             <Card className="rounded-[1.75rem] border-0 shadow-[0_18px_50px_-30px_rgba(15,23,42,0.5)]">
               <CardHeader><CardTitle>{t.pick}</CardTitle></CardHeader>
               <CardContent className="grid grid-cols-2 gap-3 sm:grid-cols-3">
                 {[...new Set(meta.categories.map(c => c.department))].map(dept => {
                   const Icon = DEPT_ICONS[dept] || MessageSquare;
                   const label = (DEPT_LABELS[lang] || DEPT_LABELS.tr)[dept] || dept;
                   return (
                     <button key={dept} onClick={() => setSelectedDeptCode(dept)} className="flex flex-col items-center gap-3 p-4 rounded-xl border-2 border-slate-200 hover:border-slate-400 min-h-[44px]">
                       <div className="w-14 h-14 rounded-full flex items-center justify-center" style={{ background: `${accent}15`, color: accent }}>
                         <Icon className="w-7 h-7" />
                       </div>
                       <span className="text-sm font-semibold text-center">{label}</span>
                     </button>
                   );
                 })}
               </CardContent>
             </Card>
          ) : !legacyCategory ? (
             <Card className="rounded-3xl border-slate-200 shadow-sm">
               <CardHeader className="flex flex-row items-center justify-between pb-2 border-b">
                 <CardTitle className="text-lg">{(DEPT_LABELS[lang] || DEPT_LABELS.tr)[selectedDeptCode] || selectedDeptCode}</CardTitle>
                 <Button variant="ghost" size="sm" onClick={() => setSelectedDeptCode(null)} className="min-h-[44px]">{t.back}</Button>
               </CardHeader>
               <CardContent className="grid grid-cols-2 gap-3 pt-4">
                 {meta.categories.filter(c => c.department === selectedDeptCode).map(c => {
                   const Icon = ICONS[c.icon] || MessageSquare;
                   const label = getLabel(c, lang, c.id);
                   return (
                     <button key={c.id} onClick={() => { setLegacyCategory(c.id); setLegacyPriority(c.default_priority || "normal"); }} className="flex flex-col items-center gap-2 p-3 rounded-xl border-2 border-slate-100 min-h-[44px]">
                       <div className="w-10 h-10 rounded-full flex items-center justify-center bg-slate-100"><Icon className="w-5 h-5 text-slate-600"/></div>
                       <span className="text-sm font-medium text-center">{label}</span>
                     </button>
                   );
                 })}
               </CardContent>
             </Card>
          ) : (
             <Card className="rounded-3xl border-slate-200 shadow-sm">
               <CardHeader className="flex flex-row items-center justify-between">
                 <CardTitle className="text-lg">{getLabel(meta.categories.find(c => c.id === legacyCategory), lang, legacyCategory)}</CardTitle>
                 <Button variant="ghost" size="sm" onClick={() => setLegacyCategory(null)} className="min-h-[44px]">{t.back}</Button>
               </CardHeader>
               <CardContent className="space-y-4">
                 <div>
                   <Label htmlFor="legacy-request-details">{t.describe}</Label>
                   <Textarea id="legacy-request-details" maxLength={2000} value={legacyDescription} onChange={e => setLegacyDescription(e.target.value)} placeholder={t.placeholder} className="mt-1" />
                 </div>
                 <div>
                   <Label>{t.priority}</Label>
                   <Select value={legacyPriority} onValueChange={setLegacyPriority}>
                     <SelectTrigger aria-label={t.priority} className="mt-1 min-h-11"><SelectValue /></SelectTrigger>
                     <SelectContent>
                       <SelectItem value="low">{t.low}</SelectItem>
                       <SelectItem value="normal">{t.normal}</SelectItem>
                       <SelectItem value="high">{t.high}</SelectItem>
                       <SelectItem value="urgent">{t.urgent}</SelectItem>
                     </SelectContent>
                   </Select>
                 </div>
                 {submitFeedback}
                 <Button onClick={submitLegacy} disabled={submitting} className="min-h-11 w-full bg-teal-900 text-white hover:bg-teal-800">
                   {submitting && <Loader2 className="w-4 h-4 mr-2 animate-spin" />}{submitting ? t.sending : t.submit}
                 </Button>
               </CardContent>
             </Card>
          )
  );

  const renderCatalogue = () => (
    <>
        {view === "departments" && quickServices.length > 0 && (
          <section className="rounded-2xl border border-slate-200 bg-white p-4 sm:px-6" aria-label={copy.quick}>
            <h2 className="mb-2 text-sm font-semibold text-slate-800">{copy.quick}</h2>
            <div className="flex flex-wrap gap-2">
              {quickServices.map(service => {
                const Icon = ICONS[service.icon] || ConciergeBell;
                return (
                  <button key={service.service_code} type="button" onClick={() => openDepartment(service.department_code, service.service_code)} className="inline-flex min-h-11 items-center gap-2 rounded-full border border-teal-100 bg-teal-50 px-3 text-sm font-semibold text-teal-900 hover:border-teal-400 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-700">
                    <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
                    {getLabel(service, lang, service.service_code)}
                  </button>
                );
              })}
            </div>
          </section>
        )}
        {view === "departments" && (
          <Card className="overflow-hidden rounded-[1.75rem] border-slate-200 bg-white shadow-sm">
            <CardHeader className="px-5 pb-3 pt-6 sm:px-6">
              <CardTitle className="text-[1.35rem] font-semibold leading-tight tracking-tight">{experience.pickTitle}</CardTitle>
              <p className="pt-1 text-sm leading-6 text-slate-500">{experience.pickHint}</p>
            </CardHeader>
            <CardContent className="grid grid-cols-1 gap-3 px-4 pb-5 sm:grid-cols-2 sm:px-6">
              {!catalogueData.departments.length && (
                <div className="space-y-2 rounded-xl bg-slate-50 p-4 text-sm text-slate-700 sm:col-span-2">
                  <p>{copy.noServices}</p>
                  <Button type="button" variant="outline" className="min-h-11" onClick={() => changeArea("contact")}>{copy.contact}</Button>
                </div>
              )}
              {catalogueData.departments.map(dept => {
                const Icon = ICONS[dept.icon] || MessageSquare;
                const deptDescriptions = DEPT_DESCRIPTIONS[lang] || DEPT_DESCRIPTIONS.en;
                const description = deptDescriptions[dept.department_code] || experience.departmentFallback;
                return (
                  <button
                    key={dept.department_code}
                    onClick={() => openDepartment(dept.department_code)}
                    className="group flex min-h-[76px] w-full items-center gap-3 rounded-2xl border border-slate-200 bg-white p-3.5 text-start transition-colors hover:border-teal-300 hover:bg-teal-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-700"
                    data-testid={`dept-${dept.department_code}`}
                  >
                    <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-2xl transition-transform group-hover:scale-105 sm:h-14 sm:w-14" style={{ background: `${accent}12`, color: accent }}>
                      <Icon className="h-6 w-6 sm:h-7 sm:w-7" />
                    </div>
                    <span className="min-w-0 flex-1">
                      <span className="block text-[15px] font-semibold text-slate-900">{getLabel(dept, lang, dept.department_code)}</span>
                      <span className="mt-0.5 block text-xs leading-5 text-slate-500 break-words">{description}</span>
                    </span>
                    <ChevronRight className={`h-5 w-5 shrink-0 text-slate-300 ${rtl ? "rotate-180" : ""}`} />
                  </button>
                );
              })}
            </CardContent>
          </Card>
        )}

        {view === "services" && (
          <Card className="overflow-hidden rounded-[1.75rem] border-slate-200 bg-white shadow-sm">
            <CardHeader className="border-b border-slate-100 px-5 pb-4 pt-5">
              <div className="flex items-center gap-3">
                <Button variant="ghost" size="icon" onClick={() => setView("departments")} className="h-11 w-11 shrink-0 rounded-full" aria-label={t.back}>
                  <ChevronLeft className={`h-5 w-5 ${rtl ? "rotate-180" : ""}`} />
                  <span className="sr-only">{t.back}</span>
                </Button>
                <div className="min-w-0">
                  <CardTitle className="truncate text-lg font-semibold">
                    {getLabel(catalogueData.departments.find(d => d.department_code === selectedDeptCode), lang, selectedDeptCode)}
                  </CardTitle>
                  <p className="mt-0.5 text-xs text-slate-500">{experience.serviceHint}</p>
                </div>
              </div>
            </CardHeader>
            <CardContent className="space-y-3 bg-slate-50/70 px-4 py-4 sm:px-5">
              {displayedServices.map(service => {
                const Icon = ICONS[service.icon] || MessageSquare;
                const cartItem = cartState.cart.find(c => c.service_code === service.service_code);
                const description = getLocalizedText(service.description, lang);
                const chargeWarning = getLocalizedText(service.charge_warning, lang, t.chargeWarning);
                
                return (
                  <div key={service.service_code} className="flex flex-col rounded-2xl border border-slate-200/80 bg-white p-4 shadow-[0_10px_28px_-26px_rgba(15,23,42,0.9)]" data-testid={`service-${service.service_code}`}>
                    <div className="flex items-start gap-3">
                      <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl" style={{ background: `${accent}12`, color: accent }}>
                        <Icon className="h-5 w-5" />
                      </div>
                      <div className="min-w-0 flex-1 pt-0.5">
                        <h3 className="break-words font-semibold leading-5 text-slate-900">{getLabel(service, lang, service.service_code)}</h3>
                        {description && <p className="mt-1 text-xs leading-5 text-slate-500">{description}</p>}
                        {service.is_chargeable && (
                           <p className="mt-2 inline-block rounded-full bg-amber-50 px-2 py-1 text-[11px] font-medium text-amber-700">
                             {chargeWarning}
                           </p>
                        )}
                        {service.room_charge_enabled && service.currency && (
                          <p className="mt-2 text-sm font-semibold text-slate-900" data-testid={`room-service-price-${service.service_code}`}>
                            {formatRoomCharge(service.unit_price_minor, service.currency, lang)}
                          </p>
                        )}
                        {Number(service.estimated_minutes) > 0 && (
                          <p className="mt-1.5 text-[11px] font-medium text-slate-500">
                            {experience.estimatedTime}: {service.estimated_minutes} {experience.minutes}
                          </p>
                        )}
                      </div>
                    </div>
                    <ServiceInput 
                      service={service} 
                      cartItem={cartItem} 
                      onChange={(updates) => {
                         if (updates === null) {
                            cartState.removeItem(service.service_code);
                         } else {
                            cartState.updateItem(service.service_code, { ...updates, input_type: service.input_type, department_code: service.department_code, catalogueItem: service });
                         }
                      }} 
                      t={t} 
                      accent={accent}
                      lang={lang}
                      experience={experience}
                    />
                  </div>
                );
              })}
            </CardContent>
          </Card>
        )}

        {view === "review" && (
          <Card className="overflow-hidden rounded-[1.75rem] border-slate-200 bg-white shadow-sm">
            <CardHeader className="border-b border-slate-100 px-5 pb-4 pt-5">
              <div className="flex items-center gap-3">
                <Button variant="ghost" size="icon" onClick={() => setView(selectedDeptCode ? "services" : "departments")} className="h-11 w-11 shrink-0 rounded-full" aria-label={t.back}>
                  <ChevronLeft className={`h-5 w-5 ${rtl ? "rotate-180" : ""}`} />
                  <span className="sr-only">{t.back}</span>
                </Button>
                <CardTitle className="text-lg font-semibold">{t.reviewReq}</CardTitle>
              </div>
            </CardHeader>
            <CardContent className="space-y-4 bg-slate-50/70 px-4 py-4 sm:px-5">
              {cartState.cart.length === 0 ? (
                <div className="text-center py-6 text-slate-500">{t.emptyCart}</div>
              ) : (
                <div className="space-y-4">
                  {cartState.cart.map(c => {
                     const service = catalogueData.services.find(s => s.service_code === c.service_code) || c.catalogueItem;
                     const Icon = ICONS[service?.icon] || MessageSquare;
                     return (
                       <div key={c.service_code} className="rounded-2xl border border-slate-200 bg-white p-4" data-testid={`review-item-${c.service_code}`}>
                         <div className="flex items-center gap-3 mb-2">
                           <div className="w-8 h-8 rounded-full bg-white flex items-center justify-center shrink-0">
                             <Icon className="w-4 h-4 text-slate-600" />
                           </div>
                           <div className="flex-1 font-medium text-sm text-slate-800">{getLabel(service, lang, c.service_code)}</div>
                         </div>
                         <ServiceInput 
                           service={service} 
                           cartItem={c} 
                           onChange={(updates) => {
                             if (updates === null) cartState.removeItem(c.service_code);
                             else cartState.updateItem(c.service_code, updates);
                           }} 
                           t={t} accent={accent} lang={lang} experience={experience}
                         />
                         <Input 
                           value={c.note || ""} 
                           onChange={(e) => cartState.updateItem(c.service_code, { note: e.target.value })}
                           placeholder={t.addNote}
                           aria-label={t.addNote + " · " + getLabel(service, lang, c.service_code)}
                           maxLength={1000}
                           className="mt-2 text-sm min-h-[44px]"
                           data-testid={`note-${c.service_code}`}
                         />
                       </div>
                     );
                  })}

                  {cartState.hasChargeable && (
                    <div className="bg-amber-50 border border-amber-200 rounded-lg p-3 flex items-start gap-2">
                      <AlertTriangle className="w-5 h-5 text-amber-500 shrink-0 mt-0.5" />
                      <p className="text-sm text-amber-800">{t.chargeWarning}</p>
                    </div>
                  )}

                  {cartState.hasRoomCharge && (
                    <div className="rounded-2xl border border-emerald-200 bg-emerald-50 p-4" data-testid="room-charge-consent">
                      <div className="flex items-start justify-between gap-4">
                        <div>
                          <p className="font-semibold text-emerald-950">{t.roomChargeTitle}</p>
                          <p className="mt-1 text-sm text-emerald-800">{t.roomChargeDescription}</p>
                          <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-sm font-bold text-emerald-900">
                            {Object.entries(cartState.roomChargeTotals).map(([currency, total]) => (
                              <span key={currency}>{formatRoomCharge(total, currency, lang)}</span>
                            ))}
                          </div>
                        </div>
                      </div>
                      <label className="mt-4 flex cursor-pointer items-start gap-3 rounded-xl bg-white/70 p-3 text-sm text-slate-800">
                        <input type="checkbox" checked={roomChargeConsent} onChange={(e) => { setRoomChargeConsent(e.target.checked); cartState.clearSnapshot(); }} className="mt-0.5 h-4 w-4" />
                        <span>{t.roomChargeConsent}</span>
                      </label>
                    </div>
                  )}

                  {submitFeedback}
                  <Button onClick={submitStructured} disabled={submitting || cartState.cart.length === 0 || (cartState.hasRoomCharge && !roomChargeConsent)} className="mt-4 min-h-12 w-full rounded-xl bg-teal-900 font-semibold text-white hover:bg-teal-800" data-testid="button-structured-submit">
                    {submitting && <Loader2 className="w-4 h-4 mr-2 animate-spin" />}{submitting ? t.sending : t.submit}
                  </Button>
                </div>
              )}
            </CardContent>
          </Card>
        )}

    </>
  );

  const showCart = area === "services" && mode === "catalogue" && cartState.totalItems > 0 && view !== "review";
  if (mode === "locked") return (
    <div lang={lang} dir={rtl ? "rtl" : "ltr"} className="min-h-screen bg-background pb-8">
      {renderHeader()}
      <main className="relative mx-auto -mt-7 max-w-4xl space-y-4 px-4 sm:px-8">
        <Card className="rounded-3xl border-slate-200 bg-white shadow-sm">
          <CardHeader className="px-4 sm:px-6">
            <h2 className="flex items-center gap-3 text-xl font-semibold tracking-tight">
              <LockKeyhole className="h-5 w-5 text-teal-800" aria-hidden="true" />{stayCopy.access}
            </h2>
            <p className="text-sm leading-6 text-slate-600">{stayCopy.accessHint}</p>
          </CardHeader>
          <CardContent className="px-4 sm:px-6">
            <form onSubmit={verifyStay} className="space-y-3">
              <div className="grid gap-3 sm:grid-cols-2">
                <div className="min-w-0">
                  <Label htmlFor="room-guest-birth-date">{stayCopy.birthDate}</Label>
                  <Input id="room-guest-birth-date" type="date" autoComplete="bday" required
                    value={birthDate} onChange={event => { setBirthDate(event.target.value); setAccessError(""); }}
                    className="mt-1 h-11 text-base" />
                </div>
                <div className="min-w-0">
                  <Label htmlFor="room-guest-document">{stayCopy.documentSuffix}</Label>
                  <Input id="room-guest-document" autoComplete="off" autoCapitalize="characters" spellCheck={false} dir="ltr" required
                    value={documentSuffix} onChange={event => {
                      setDocumentSuffix(event.target.value.toUpperCase().replace(/[^0-9A-Z]/g, "").slice(0, 4));
                      setAccessError("");
                    }}
                    className="mt-1 h-11 text-base" />
                </div>
              </div>
              <Button type="submit" className="min-h-11 w-full bg-teal-900 text-white hover:bg-teal-800 sm:w-auto"
                disabled={verifying || !birthDate || documentSuffix.length !== 4}>
                {verifying ? t.sending : stayCopy.verify}
              </Button>
              {accessError && <p role="alert" className="rounded-xl bg-red-50 p-3 text-sm text-red-900">
                {accessError === "limit" ? t.rateLimit : accessError === "network" ? t.networkError : stayCopy.invalidIdentity}
              </p>}
            </form>
          </CardContent>
        </Card>
        <GuestGuide guide={meta.guide} lang={lang} copy={stayCopy} />
      </main>
    </div>
  );

  return (
    <div lang={lang} dir={rtl ? "rtl" : "ltr"} className={"min-h-screen bg-[#f2f6f6] text-slate-900 dark:bg-background " + (showCart ? "pb-32" : "pb-[max(2rem,env(safe-area-inset-bottom))]")}>
      {renderHeader()}
      <main className="relative mx-auto -mt-7 max-w-4xl px-4 sm:px-8">
        <nav aria-label={copy.navigation} className="mb-4 grid grid-cols-2 gap-1 rounded-2xl border border-slate-200 bg-white p-1.5 shadow-sm min-[400px]:grid-cols-4 sm:gap-2 sm:p-2">
          {[
            ["services", copy.services, ConciergeBell],
            ["requests", progress.title, ClipboardList],
            ["contact", copy.contact, MessageSquare],
            ["guide", stayCopy.guide, BookOpen],
          ].map(([key, label, Icon]) => (
            <button key={key} type="button" aria-current={area === key ? "page" : undefined} onClick={() => changeArea(key)} className={"flex min-h-[52px] min-w-0 flex-col items-center justify-center gap-1 rounded-xl px-1 py-2 text-center text-xs font-semibold leading-tight focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-700 sm:flex-row sm:gap-2 sm:text-sm " + (area === key ? "bg-teal-900 text-white" : "text-slate-700 hover:bg-slate-100")}>
              <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
              <span className="min-w-0 break-words">{label}</span>
              {unread[key] > 0 && <span className="rounded-full bg-teal-100 px-1.5 py-0.5 text-xs text-teal-900">
                <span aria-hidden="true">{unread[key]}</span>
                <span className="sr-only">{stayCopy.newReplies.replace("{{count}}", unread[key])}</span>
              </span>}
            </button>
          ))}
        </nav>
        {area === "services" && (
          <div className="space-y-4">
            {view === "success" ? renderSuccess() : mode === "legacy" ? renderLegacy() : mode === "catalogue" ? renderCatalogue() : (
              <Card className="rounded-3xl border-slate-200 bg-white shadow-sm">
                <CardContent className="space-y-3 p-5">
                  <h2 className="text-lg font-semibold">{t.errorTitle}</h2>
                  <p role="status" className="text-sm text-slate-600">{submitError || t.loadError}</p>
                  <Button type="button" variant="outline" className="min-h-11" onClick={() => loadData()}>{t.tryAgain}</Button>
                </CardContent>
              </Card>
            )}
          </div>
        )}
        {area === "guide" && <GuestGuide guide={meta.guide} lang={lang} copy={stayCopy} />}
        {guestSession && <GuestStayActivity key={guestSession} apiPath={apiPath} token={guestSession} t={t} lang={lang} copy={copy} stayCopy={stayCopy} area={area}
          phone={hotelPhone} onBrowse={() => changeArea("services")} onExpired={onExpired} onUnread={setUnread} refreshKey={refreshHistory} />}
        {guestSession && area === "services" && <GuestActivityBooking key={`activities-${guestSession}`} apiPath={apiPath} token={guestSession} lang={lang} />}
        {guestSession && meta.requires_guest_identity && (
          <div className="mt-5 flex justify-end">
            <Button variant="ghost" size="sm" onClick={onExpired} disabled={submitting}>{stayCopy.signOut}</Button>
          </div>
        )}
      </main>

      {showCart && (
        <div className="fixed bottom-0 left-0 right-0 z-50 border-t border-slate-200/80 bg-white/95 p-4 pb-[max(1rem,env(safe-area-inset-bottom))] shadow-[0_-12px_35px_-28px_rgba(15,23,42,0.7)] backdrop-blur" data-testid="sticky-cart">
          <div className="mx-auto flex max-w-4xl items-center justify-between gap-3 sm:px-4">
             <div className="flex flex-col">
               <span className="font-semibold text-slate-800">{cartState.totalItems} {t.items}</span>
               {cartState.hasChargeable && <span className="text-xs text-amber-600 flex items-center gap-1"><AlertTriangle className="w-3 h-3"/> {t.chargeWarning}</span>}
               {cartState.hasRoomCharge && <span className="text-xs font-medium text-emerald-700">{Object.entries(cartState.roomChargeTotals).map(([currency, total]) => formatRoomCharge(total, currency, lang)).join(" · ")}</span>}
             </div>
             <Button onClick={() => setView("review")} className="min-h-12 shrink-0 rounded-xl bg-teal-900 px-4 font-semibold text-white hover:bg-teal-800">
               {t.reviewReq}
             </Button>
          </div>
        </div>
      )}
    </div>
  );
}
