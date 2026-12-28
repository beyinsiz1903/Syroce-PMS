import { interfaceLabel } from '@/utils/interfaceLabel';
/**
 * Syroce Contact Center — Faz 2 sesli softphone (WebRTC).
 *
 * Tasarım kararları (doktrin):
 *  - LAZY: Bu bileşen App'te ``React.lazy`` ile yüklenir; Twilio Voice SDK'sı da
 *    yalnızca telefon konsolu açıldığında CDN'den enjekte edilir — uygulama
 *    açılışında ne SDK ne de mikrofon izni istenir (gizlilik + bundle maliyeti).
 *  - MIKROFON İZNİ AKTİVASYONDA: ``getUserMedia`` yalnızca açık kullanıcı
 *    eylemiyle çağrılır.
 *  - FAIL-CLOSED: Token ucu 503 (not_configured) dönerse softphone "yapılandırılmamış"
 *    durumunda kalır; sahte/çevrimdışı çağrı simülasyonu YOK.
 *  - PII/SECRET: AccessToken loglanmaz; arayan numarası yalnızca SDK'nın verdiği
 *    kadar gösterilir, kalıcılaştırılmaz.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { Phone, PhoneIncoming, PhoneOutgoing, Mic, MicOff, Grid, MessageCircle, PhoneForwarded } from "lucide-react";
import axios from "axios";
import { toast } from "sonner";
import { websocket } from "@/lib/websocket";
import CallHistory from "./CallHistory";
import CallbackQueue from "./CallbackQueue";
import { SOFTPHONE_DIAL_EVENT } from "@/lib/softphone";

const TWILIO_VOICE_SDK_URL = "/js/twilio.min.js";

let _sdkPromise = null;

// Twilio Voice SDK'sını yalnızca bir kez, ihtiyaç anında CDN'den yükler.
function loadTwilioVoiceSdk() {
  if (typeof window !== "undefined" && window.Twilio?.Device) {
    return Promise.resolve(window.Twilio);
  }
  if (_sdkPromise) return _sdkPromise;
  _sdkPromise = new Promise((resolve, reject) => {
    const existing = document.querySelector(
      `script[src="${TWILIO_VOICE_SDK_URL}"]`,
    );
    if (existing) {
      existing.addEventListener("load", () => resolve(window.Twilio));
      existing.addEventListener("error", () =>
        reject(new Error("sdk_load_failed")),
      );
      return;
    }
    const script = document.createElement("script");
    script.src = TWILIO_VOICE_SDK_URL;
    script.async = true;
    script.onload = () => {
      if (window.Twilio?.Device) resolve(window.Twilio);
      else reject(new Error("sdk_unavailable"));
    };
    script.onerror = () => {
      _sdkPromise = null;
      reject(new Error("sdk_load_failed"));
    };
    document.head.appendChild(script);
  });
  return _sdkPromise;
}

function getJwtExpiration(token) {
  try {
    if (!token) return null;
    const parts = token.split(".");
    if (parts.length !== 3) return null;
    const payload = JSON.parse(
      atob(parts[1].replace(/-/g, "+").replace(/_/g, "/"))
    );
    return payload.exp ? payload.exp * 1000 : null; // in milliseconds
  } catch {
    return null;
  }
}

const STATUS_LABEL = {
  idle: "Kapalı",
  activating: "Etkinleştiriliyor...",
  ready: "Hazır",
  incoming: "Gelen çağrı",
  on_call: "Görüşmede",
  not_configured: "Yapılandırılmamış",
  error: "Hata",
};


export default function Softphone({ user, hideLauncher = false }) {
  const [open, setOpen] = useState(false);
  const [view, setView] = useState("dialer");
  const [status, setStatus] = useState("idle");
  const [detail, setDetail] = useState("");
  const [incomingFrom, setIncomingFrom] = useState("");
  const [dialNumber, setDialNumber] = useState("");
  const [isMuted, setIsMuted] = useState(false);
  const [callDuration, setCallDuration] = useState(0);
  const [showDialpad, setShowDialpad] = useState(false);
  const [showTransfer, setShowTransfer] = useState(false);
  const [transferTarget, setTransferTarget] = useState("");
  const [transferring, setTransferring] = useState(false);
  const [sendingWhatsapp, setSendingWhatsapp] = useState(false);
  const [token, setToken] = useState(null);
  const [isSdkReady, setIsSdkReady] = useState(false);
  const [guestInfo, setGuestInfo] = useState(null);
  const [agentState, setAgentState] = useState("offline");
  const [agentStateDuration, setAgentStateDuration] = useState(0);
  const [lastCallSid, setLastCallSid] = useState("");
  const [dispositionReason, setDispositionReason] = useState("reservation");
  const [dispositionOutcome, setDispositionOutcome] = useState("completed");
  const [dispositionNotes, setDispositionNotes] = useState("");
  const [dispositionTags, setDispositionTags] = useState("");
  const [dispositionCallbackTime, setDispositionCallbackTime] = useState("");
  const [dispositionReservationId, setDispositionReservationId] = useState("");
  const [dispositionComplaintId, setDispositionComplaintId] = useState("");

  const deviceRef = useRef(null);
  const callRef = useRef(null);
  const audioContextRef = useRef(null);
  const connectCancelledRef = useRef(false);
  const deviceConnectCountRef = useRef(0);
  const isConnectingCallRef = useRef(false);

  const generateUuid = () => {
    return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, function (c) {
      const r = (Math.random() * 16) | 0;
      const v = c === "x" ? r : (r & 0x3) | 0x8;
      return v.toString(16);
    });
  };

  const role = user?.role || (user?.roles && user.roles[0]);
  const isStaff = role && role !== "guest";

  useEffect(() => {
    const openPhone = () => setOpen(true);
    const closePhone = () => setOpen(false);
    window.addEventListener('syroce:open-softphone', openPhone);
    window.addEventListener('syroce:close-softphone', closePhone);
    return () => {
      window.removeEventListener('syroce:open-softphone', openPhone);
      window.removeEventListener('syroce:close-softphone', closePhone);
    };
  }, []);

  const fetchToken = useCallback(() => {
    axios.post("/contact-center/voice/token")
      .then((res) => {
        if (res.data?.token) {
          setToken(res.data.token);
        }
      })
      .catch((err) => {
        console.warn("[CC-VOICE] Fetching voice token failed:", err);
      });
  }, []);

  // Telefon konsolu kullanıcı tarafından açılana kadar SDK/token/mikrofon durumu
  // sorgulanmaz. Böylece İletişim Merkezi ve diğer PMS ekranları çağrı altyapısını
  // açılış maliyetine dahil etmez.
  useEffect(() => {
    if (!isStaff || !open) return;
    loadTwilioVoiceSdk()
      .then(() => {
        setIsSdkReady(true);
      })
      .catch((err) => {
        console.warn("[CC-VOICE] Twilio SDK loading failed:", err);
        setStatus("error");
        setDetail("Telefon altyapısı yüklenemedi. Lütfen daha sonra tekrar deneyin.");
      });

    if (navigator.permissions && typeof navigator.permissions.query === "function") {
      navigator.permissions.query({ name: "microphone" })
        .then((result) => {
          if (result.state === "granted") {
            sessionStorage.setItem("microphone_permission_granted", "true");
          }
          result.onchange = () => {
            if (result.state === "granted") {
              sessionStorage.setItem("microphone_permission_granted", "true");
            } else {
              sessionStorage.removeItem("microphone_permission_granted");
            }
          };
        })
        .catch((err) => {
          console.warn("[CC-VOICE] Microphone permission query failed:", err);
        });
    }
  }, [isStaff, open]);

  // Keep token fresh in background + visibility checks + sleep protection (only when drawer is open)
  useEffect(() => {
    if (!isStaff || !open) return;

    const checkAndRefresh = () => {
      const exp = getJwtExpiration(token);
      const isStale = !token || (exp ? Date.now() >= exp - 5 * 60 * 1000 : true);
      if (isStale) {
        fetchToken();
      }
    };

    const handleVisibilityChange = () => {
      if (document.visibilityState === "visible") {
        checkAndRefresh();
      }
    };

    document.addEventListener("visibilitychange", handleVisibilityChange);
    checkAndRefresh();

    // Check every 1 minute to detect sleep/timer-throttling recovery
    const checkInterval = setInterval(checkAndRefresh, 60 * 1000);

    return () => {
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      clearInterval(checkInterval);
    };
  }, [isStaff, fetchToken, token, open]);

  useEffect(() => {
    let timer;
    if (status === "on_call") {
      timer = setInterval(() => setCallDuration((prev) => prev + 1), 1000);
    } else {
      setCallDuration(0);
    }
    return () => clearInterval(timer);
  }, [status]);

  const clearCallState = useCallback(({ preserveDevice = true } = {}) => {
    callRef.current = null;
    isConnectingCallRef.current = false;

    if (!preserveDevice) {
      try {
        deviceRef.current?.destroy?.();
      } catch { /* noop */ }
      deviceRef.current = null;

      try {
        audioContextRef.current?.close?.();
      } catch { /* noop */ }
      audioContextRef.current = null;
    }

    setCallDuration(0);
    setIsMuted(false);
    setShowDialpad(false);
    setShowTransfer(false);
    setIncomingFrom("");
    setGuestInfo(null);
    setStatus((prev) => {
      if (prev === "idle" || prev === "activating") return "idle";
      return deviceRef.current ? "ready" : "idle";
    });
  }, []);

  const resetCallState = clearCallState;

  const teardown = useCallback(() => {
    connectCancelledRef.current = true;
    clearCallState({ preserveDevice: false });
  }, [clearCallState]);

  useEffect(() => () => teardown(), [teardown]);

  const deactivate = useCallback(() => {
    try {
      callRef.current?.disconnect?.();
    } catch { /* noop */ }
    if (deviceRef.current) {
      try {
        deviceRef.current.unregister();
      } catch (e) {
        console.warn("[CC-VOICE] Error unregistering device:", e);
      }
    }
    clearCallState({ preserveDevice: true });
    setAgentState("offline");
    setAgentStateDuration(0);
  }, [clearCallState]);

  const fetchMyState = useCallback(() => {
    axios.get("/contact-center/agents/my-state")
      .then((res) => {
        if (res.data?.state) {
          setAgentState(res.data.state);
          setAgentStateDuration(res.data.duration_seconds || 0);
        }
      })
      .catch((err) => {
        console.warn("[CC-VOICE] Fetching my agent state failed:", err);
      });
  }, []);

  const updateAgentState = useCallback((newState) => {
    const previousState = agentState;
    const previousDuration = agentStateDuration;
    if (newState === "offline") {
      deactivate();
    } else if (newState === "ready") {
      if (deviceRef.current) {
        try {
          deviceRef.current.register();
        } catch (e) {
          console.warn("[CC-VOICE] Error registering device:", e);
        }
      }
    } else if (newState.startsWith("break_")) {
      if (deviceRef.current) {
        try {
          deviceRef.current.unregister();
        } catch (e) {
          console.warn("[CC-VOICE] Error unregistering device:", e);
        }
      }
    }
    setAgentState(newState);
    setAgentStateDuration(0);
    axios.post("/contact-center/agents/states", { state: newState })
      .catch((err) => {
        console.warn("[CC-VOICE] Updating agent state failed:", err);
        setAgentState(previousState);
        setAgentStateDuration(previousDuration);
        setDetail("Operatör durumu kaydedilemedi; önceki durum geri yüklendi.");
        if (previousState === "ready" && deviceRef.current) {
          try {
            deviceRef.current.register();
          } catch (registerError) {
            console.warn("[CC-VOICE] Restoring device registration failed:", registerError);
          }
        }
      });
  }, [agentState, agentStateDuration, deactivate]);

  const fetchGuestInfo = useCallback((callSid) => {
    if (!callSid) return;
    axios.get(`/contact-center/calls/${callSid}/guest-360`)
      .then((res) => {
        if (res.data) {
          const data = res.data;
          const guest = data.guest || {};
          const activeBooking = data.bookings?.find(b => b.status === "checked_in") || data.bookings?.[0];
          setGuestInfo({
            name: guest.name || "Bilinmeyen Misafir",
            phone: guest.phone || "",
            email: guest.email || "",
            vip_level: guest.vip ? "VIP" : "Normal",
            room_number: activeBooking?.room_id || "Oda Atanmadı",
            language: "TR",
            total_reservations: data.bookings?.length || 0,
            open_requests_count: 0,
            recent_calls: [],
            call_history_count: data.call_history_count || 0
          });
        } else {
          setGuestInfo(null);
        }
      })
      .catch((err) => {
        console.warn("[CC-VOICE] Fetching Guest 360 failed:", err);
        setGuestInfo(null);
      });
  }, []);

  const activate = useCallback(() => {
    if (deviceRef.current) {
      setStatus("activating");
      deviceRef.current.register().catch((err) => {
        console.error("[CC-VOICE] Twilio device registration error:", err);
        setStatus("error");
        setDetail("Cihaz kaydı yapılamadı.");
      });
      return;
    }

    const exp = getJwtExpiration(token);
    const isTokenReady = token && (exp ? Date.now() < exp - 5 * 60 * 1000 : false);
    const Twilio = window.Twilio;
    if (!Twilio?.Device || !isTokenReady) {
      setStatus("error");
      setDetail("Bağlantı hazırlanamadı. Lütfen bekleyin veya sayfayı yenileyin.");
      if (!isTokenReady) fetchToken();
      return;
    }

    setStatus("activating");
    setDetail("");

    if ("Notification" in window && Notification.permission === "default") {
      Notification.requestPermission();
    }

    const AudioContextClass = window.AudioContext || window.webkitAudioContext;
    if (AudioContextClass && !audioContextRef.current) {
      try {
        const audioCtx = new AudioContextClass();
        audioContextRef.current = audioCtx;
        if (audioCtx.state === "suspended") {
          audioCtx.resume().catch((err) => {
            console.warn("[CC-VOICE] Synchronous AudioContext resume rejected:", err);
          });
        }
      } catch (err) {
        console.warn("[CC-VOICE] AudioContext creation failed:", err);
      }
    }

    const alreadyGranted = sessionStorage.getItem("microphone_permission_granted") === "true";
    if (!alreadyGranted) {
      navigator.mediaDevices.getUserMedia({ audio: true })
        .then((stream) => {
          stream.getTracks().forEach((t) => t.stop());
          sessionStorage.setItem("microphone_permission_granted", "true");
        })
        .catch((err) => {
          console.warn("[CC-VOICE] Microphone permission handling:", err);
          setStatus("error");
          if (err.name === "NotAllowedError" || err.name === "PermissionDeniedError") {
            setDetail("Mikrofon izni reddedildi. Sesli çağrı için tarayıcı ayarlarından mikrofon izni vermeniz gerekir.");
          } else {
            setDetail("Mikrofon erişim hatası: " + (err.message || err.name));
          }
          clearCallState({ preserveDevice: false });
        });
    }

    try {
      const device = new Twilio.Device(token, { closeProtection: true });
      deviceRef.current = device;

      device.on("registered", () => {
        setStatus("ready");
        setDetail("");
        setAgentState("ready");
        setAgentStateDuration(0);
        axios.post("/contact-center/agents/states", { state: "ready" }).catch(() => {});
      });
      device.on("unregistered", () => {
        setStatus("idle");
        setDetail("");
      });
      device.on("error", (e) => {
        setStatus("error");
        setDetail("Cihaz hatası: " + (e?.code || "bilinmiyor"));
      });
      device.on("incoming", (call) => {
        if (callRef.current) {
          try { call.reject(); } catch { /* noop */ }
          return;
        }
        callRef.current = call;
        setIncomingFrom(call?.parameters?.From || "");
        setStatus("incoming");
        setView("dialer");
        setOpen(true);

        if (call?.parameters?.CallSid) {
          fetchGuestInfo(call.parameters.CallSid);
        }

        call.on("disconnect", () => {
          console.log(`[CC-VOICE] Call disconnect event. SIDs: parent=${call?.parameters?.CallSid}`);
          if (call?.parameters?.CallSid) setLastCallSid(call.parameters.CallSid);
          clearCallState({ preserveDevice: true });
        });
        call.on("cancel", () => {
          console.log(`[CC-VOICE] Call cancel event. SIDs: parent=${call?.parameters?.CallSid}`);
          clearCallState({ preserveDevice: true });
        });
        call.on("reject", () => {
          console.log(`[CC-VOICE] Call reject event. SIDs: parent=${call?.parameters?.CallSid}`);
          clearCallState({ preserveDevice: true });
        });
      });

      device.register().catch((err) => {
        console.error("[CC-VOICE] Twilio device registration error:", err);
        setStatus("error");
        setDetail("Cihaz kaydı yapılamadı.");
      });
    } catch (err) {
      console.error("[CC-VOICE] Twilio device initialization error:", err);
      setStatus("error");
      setDetail("Sesli arama cihazı başlatılamadı.");
    }
  }, [token, fetchToken, clearCallState, fetchGuestInfo]);

  const startCall = useCallback((override) => {
    const device = deviceRef.current;
    if (!device) {
      setDetail("Önce softphone'u aktifleştirin.");
      return;
    }
    if (status === "connecting" || status === "on_call" || isConnectingCallRef.current) {
      return;
    }
    
    const target = (typeof override === "string" ? override : dialNumber || "").trim();
    if (!target) {
      setDetail("Aranacak numarayı girin.");
      return;
    }

    isConnectingCallRef.current = true;
    setStatus("connecting");
    setDetail("");
    connectCancelledRef.current = false;

    try {
      const attemptId = generateUuid();
      deviceConnectCountRef.current += 1;
      console.log(`[CC-VOICE] [Ara Click] Attempt: ${attemptId}, Connect invocation count: ${deviceConnectCountRef.current}`);

      const callPromise = device.connect({ 
        params: { 
          To: target,
          call_attempt_id: attemptId
        } 
      });
      
      callPromise
        .then((call) => {
          isConnectingCallRef.current = false;
          if (connectCancelledRef.current) {
            try { call.disconnect(); } catch { /* noop */ }
            callRef.current = null;
            setStatus(deviceRef.current ? "ready" : "idle");
            return;
          }
          callRef.current = call;

          if (call?.parameters?.CallSid) {
            fetchGuestInfo(call.parameters.CallSid);
          }

          call.on("accept", () => {
            console.log(`[CC-VOICE] Call accept event. Attempt ID: ${attemptId}, CallSid: ${call?.parameters?.CallSid}`);
            setStatus("on_call");
            setDetail("");
          });

          call.on("disconnect", () => {
            console.log(`[CC-VOICE] Call disconnect event. Attempt ID: ${attemptId}, CallSid: ${call?.parameters?.CallSid}`);
            if (call?.parameters?.CallSid) setLastCallSid(call.parameters.CallSid);
            clearCallState();
          });
          call.on("cancel", () => {
            console.log(`[CC-VOICE] Call cancel event. Attempt ID: ${attemptId}, CallSid: ${call?.parameters?.CallSid}`);
            clearCallState();
          });
          call.on("reject", () => {
            console.log(`[CC-VOICE] Call reject event. Attempt ID: ${attemptId}, CallSid: ${call?.parameters?.CallSid}`);
            clearCallState();
          });
          call.on("error", (e) => {
            console.error(`[CC-VOICE] Call error event: ${e?.message || e?.name || "unknown"}. Attempt ID: ${attemptId}, CallSid: ${call?.parameters?.CallSid}`);
            clearCallState();
            setDetail("Çağrı hatası: " + (e?.message || e?.name || "bilinmiyor"));
          });
        })
        .catch((err) => {
          isConnectingCallRef.current = false;
          console.error("[CC-VOICE] Call connect promise failed:", err);
          callRef.current = null;
          setStatus(deviceRef.current ? "ready" : "idle");
          setDetail("Giden çağrı başlatılamadı: " + (err.message || err.name || "bilinmiyor"));
        });
    } catch (err) {
      isConnectingCallRef.current = false;
      console.error("[CC-VOICE] Device.connect failed synchronously:", err);
      setStatus(deviceRef.current ? "ready" : "idle");
      if (err.name === "NotAllowedError") {
        setDetail("Tarayıcı engeli: Ses çalmak veya arama başlatmak için bir kullanıcı hareketi gerekiyor.");
      } else {
        setDetail("Giden çağrı başlatılamadı: " + (err.message || err.name));
      }
    }
  }, [dialNumber, status, fetchGuestInfo, clearCallState]);

  // Browser Notifications & Ringtones
  useEffect(() => {
    if (status === "incoming" && "Notification" in window && Notification.permission === "granted") {
      const notif = new Notification("Gelen Çağrı", {
        body: `Arayan: ${incomingFrom}`,
        icon: "/favicon.ico",
        requireInteraction: true
      });
      return () => notif.close();
    }
  }, [status, incomingFrom]);



  useEffect(() => {
    if (!isStaff) return;
    const onDial = (e) => {
      const number = (e?.detail?.number || "").trim();
      if (!number) return;
      setDialNumber(number);
      setOpen(true);
      if (status === "ready") {
        setDetail("Numara hazır. Arama başlatmak için 'Ara' butonuna tıklayın.");
      } else if (status === "on_call" || status === "incoming") {
        setDetail("Görüşme sürüyor; numara hazır, görüşme bitince arayabilirsiniz.");
      } else {
        setDetail("Numara hazır. Aramak için önce softphone'u aktifleştirin.");
      }
    };
    window.addEventListener("syroce:softphone-dial", onDial);
    return () => window.removeEventListener("syroce:softphone-dial", onDial);
  }, [isStaff, status]);

  useEffect(() => {
    if (!isStaff) return;
    const unsub = websocket.on("contact_center:incoming_call", (data) => {
      if (status === "on_call" || status === "incoming") return;
      setIncomingFrom(data.from || "");
      setStatus("incoming");
      setView("dialer");
      setOpen(true);
      if (data.call_id) {
        fetchGuestInfo(data.call_id);
      }
    });
    return () => unsub();
  }, [isStaff, status, fetchGuestInfo]);

  useEffect(() => {
    let timer;
    if (agentState !== "offline") {
      timer = setInterval(() => setAgentStateDuration((prev) => prev + 1), 1000);
    } else {
      setAgentStateDuration(0);
    }
    return () => clearInterval(timer);
  }, [agentState]);

  const acceptCall = useCallback(() => {
    try {
      callRef.current?.accept?.();
      setStatus("on_call");
    } catch {
      setStatus("error");
      setDetail("Çağrı kabul edilemedi.");
    }
  }, []);

  const rejectCall = useCallback(() => {
    try {
      callRef.current?.reject?.();
    } catch (e) {
      console.warn("[CC-VOICE] Error rejecting call:", e);
    }
    clearCallState();
  }, [clearCallState]);

  const endCall = useCallback(() => {
    if (status === "connecting" && !callRef.current) {
      connectCancelledRef.current = true;
      clearCallState();
      return;
    }
    try {
      callRef.current?.disconnect?.();
    } catch (e) {
      console.warn("[CC-VOICE] Error disconnecting call:", e);
    }
    clearCallState();
  }, [status, clearCallState]);

  const toggleMute = useCallback(() => {
    if (callRef.current) {
      const currentMuted = callRef.current.isMuted();
      callRef.current.mute(!currentMuted);
      setIsMuted(!currentMuted);
    }
  }, []);

  // Keyboard Shortcuts
  useEffect(() => {
    if (status !== "incoming" && status !== "on_call") return;
    
    const handleKeyDown = (e) => {
      if (['INPUT', 'TEXTAREA', 'SELECT'].includes(e.target.tagName)) return;

      switch(e.key.toLowerCase()) {
        case 'enter':
          if (status === "incoming") {
            e.preventDefault();
            callRef.current?.accept?.();
            setStatus("on_call");
          }
          break;
        case 'escape':
          e.preventDefault();
          if (status === "incoming") callRef.current?.reject?.();
          else if (status === "on_call") callRef.current?.disconnect?.();
          setStatus("idle");
          setCallDuration(0);
          break;
        case 'm':
          if (status === "on_call") {
            e.preventDefault();
            toggleMute();
          }
          break;
        case 't':
          if (status === "on_call") {
            e.preventDefault();
            setShowTransfer(prev => !prev);
            setShowDialpad(false);
          }
          break;
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [status, toggleMute]);

  const transferCall = async () => {
    if (!transferTarget.trim() || !callRef.current) return;
    setTransferring(true);
    try {
      await axios.post(`/contact-center/voice/live/${callRef.current.parameters.CallSid}/transfer`, {
        target: transferTarget.trim()
      });
      setShowTransfer(false);
      setTransferTarget("");
    } catch (err) {
      console.error("Transfer failed", err);
      alert("Aktarma başarısız oldu.");
    } finally {
      setTransferring(false);
    }
  };

  const sendWhatsAppTemplate = async (templateName) => {
    if (!callRef.current) return;
    setSendingWhatsapp(true);
    try {
      const phone = callRef.current.parameters.From || callRef.current.parameters.To || incomingFrom || dialNumber;
      if (!phone) throw new Error("No phone number to send message to.");
      
      const response = await axios.post(`/contact-center/voice/live/${callRef.current.parameters.CallSid}/whatsapp`, {
        phone: phone,
        template_name: templateName,
        language_code: "tr"
      });
      if (response.data?.status === "simulated") {
        alert("Test modu: Mesaj gerçek WhatsApp’a gönderilmedi.");
      } else {
        alert("Mesaj gönderim kuyruğuna alındı.");
      }
    } catch (err) {
      console.error("WhatsApp error", err);
      const status = err.response?.status;
      let errorMsg = "WhatsApp mesajı gönderilemedi.";
      if (status === 404) {
        if (err.response?.data?.detail === "Çağrı bulunamadı.") {
          errorMsg = "Aktif çağrı kaydı bulunamadı.";
        } else {
          errorMsg = "WhatsApp gönderim adresi bulunamadı.";
        }
      } else if (status === 503) {
        errorMsg = "WhatsApp servisi yapılandırılmamış.";
      } else if (status === 502) {
        errorMsg = "WhatsApp sağlayıcısı mesajı gönderemedi.";
      } else if (err.response?.data?.detail) {
        errorMsg = err.response.data.detail;
      } else if (err.message) {
        errorMsg = err.message;
      }
      alert(errorMsg);
    } finally {
      setSendingWhatsapp(false);
    }
  };



  if (!isStaff) return null;

  const exp = getJwtExpiration(token);
  const isTokenReady = !!(token && exp && Date.now() < exp - 5 * 60 * 1000);
  const isReadyToActivate = isSdkReady && isTokenReady;

  const formatTimer = (sec) => {
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    return `${m}:${s.toString().padStart(2, "0")}`;
  };

  return (
    <div className={`communication-panel fixed z-50 flex gap-4 items-end ${hideLauncher ? 'safe-fixed-bottom-raised right-5' : 'safe-fixed-bottom left-4'}`}>
      {open ? (
        <div className="relative w-72 rounded-lg border border-gray-200 bg-white shadow-xl">
          <div className="flex items-center justify-between border-b border-gray-100 px-4 py-3">
            <div className="flex items-center gap-2">
              <span
                className={`inline-block h-2 w-2 rounded-full ${
                  status === "ready"
                    ? "bg-emerald-500"
                    : status === "on_call" || status === "incoming"
                      ? "bg-amber-500"
                      : status === "error" || status === "not_configured"
                        ? "bg-red-500"
                        : "bg-gray-300"
                }`}
              />
              <span className="text-sm font-medium text-gray-900">Softphone</span>
              <span className="text-[9px] font-mono text-gray-400">({import.meta.env.VITE_COMMIT_SHA?.slice(0, 7) || "unknown"})</span>
              <span className="text-xs text-gray-500">
                {STATUS_LABEL[status] || status}
              </span>
            </div>
            <button
              type="button"
              onClick={() => setOpen(false)}
              className="text-gray-400 hover:text-gray-600"
              aria-label="Kapat"
            >
              ×
            </button>
          </div>

          <div className="flex border-b border-gray-100">
            <button
              type="button"
              onClick={() => setView("dialer")}
              className={`flex-1 px-4 py-2 text-xs font-medium ${
                view === "dialer"
                  ? "border-b-2 border-gray-900 text-gray-900"
                  : "text-gray-500 hover:text-gray-700"
              }`}
            >
              Telefon
            </button>
            <button
              type="button"
              onClick={() => setView("history")}
              className={`flex-1 px-4 py-2 text-xs font-medium ${
                view === "history"
                  ? "border-b-2 border-gray-900 text-gray-900"
                  : "text-gray-500 hover:text-gray-700"
              }`}
            >
              Geçmiş
            </button>
            <button
              type="button"
              onClick={() => setView("callbacks")}
              className={`flex-1 px-4 py-2 text-xs font-medium ${
                view === "callbacks"
                  ? "border-b-2 border-gray-900 text-gray-900"
                  : "text-gray-500 hover:text-gray-700"
              }`}
            >
              Geri Arama
            </button>
          </div>

          {view === "history" ? (
            <div className="px-4 py-4">
              <CallHistory />
            </div>
          ) : view === "callbacks" ? (
            <div className="px-4 py-4">
              <CallbackQueue onDial={async (num, cbId) => {
                setDialNumber(num);
                setView("dialer");
                try {
                  await axios.post(`/contact-center/callbacks/${cbId}/assign`);
                } catch (e) {
                  console.error(e);
                  setDetail("Geri arama talebi size atanamadı; numara yine de arama için hazırlandı.");
                }
              }} />
            </div>
          ) : (
          <div className="space-y-3 px-4 py-4">
            {detail ? (
              <p className="text-xs leading-relaxed text-gray-600">{detail}</p>
            ) : null}

            {status === "incoming" ? (
              <div className="space-y-2">
                <p className="text-sm text-gray-700">
                  Gelen çağrı{incomingFrom ? `: ${incomingFrom}` : ""}
                </p>
                <div className="flex gap-2">
                  <button
                    type="button"
                    onClick={acceptCall}
                    className="flex-1 rounded-md bg-emerald-600 px-3 py-2 text-sm font-medium text-white hover:bg-emerald-700"
                  >
                    Yanıtla
                  </button>
                  <button
                    type="button"
                    onClick={rejectCall}
                    className="flex-1 rounded-md border border-gray-300 px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50"
                  >
                    Reddet
                  </button>
                </div>
              </div>
            ) : status === "on_call" ? (
              <div className="space-y-4">
                <div className="flex flex-col items-center justify-center p-4 bg-gray-50 rounded-lg border border-gray-100">
                  <div className="text-sm text-gray-500 mb-1">Görüşme Süresi</div>
                  <div className="text-3xl font-mono font-medium text-gray-800 tracking-wider">
                    {formatTimer(callDuration)}
                  </div>
                </div>
                <div className="space-y-2">
                  <div className="flex gap-2">
                    <button
                      type="button"
                      onClick={toggleMute}
                      className={`flex flex-1 items-center justify-center gap-2 rounded-md border px-3 py-2 text-sm font-medium transition-colors ${
                        isMuted
                          ? "border-red-300 bg-red-50 text-red-700 hover:bg-red-100"
                          : "border-gray-300 bg-white text-gray-700 hover:bg-gray-50"
                      }`}
                    >
                      {isMuted ? <MicOff className="h-4 w-4" /> : <Mic className="h-4 w-4" />}
                      {isMuted ? "Sesi Aç" : "Sustur"}
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setShowDialpad(!showDialpad);
                        setShowTransfer(false);
                      }}
                      className={`flex flex-1 items-center justify-center gap-2 rounded-md border px-3 py-2 text-sm font-medium transition-colors ${
                        showDialpad
                          ? "border-indigo-300 bg-indigo-50 text-indigo-700 hover:bg-indigo-100"
                          : "border-gray-300 bg-white text-gray-700 hover:bg-gray-50"
                      }`}
                    >
                      <Grid className="h-4 w-4" />
                      Tuş Takımı
                    </button>
                  </div>
                  <div className="flex gap-2">
                    <button
                      type="button"
                      onClick={() => {
                        setShowTransfer(!showTransfer);
                        setShowDialpad(false);
                      }}
                      className={`flex flex-1 items-center justify-center gap-2 rounded-md border px-3 py-2 text-sm font-medium transition-colors ${
                        showTransfer
                          ? "border-amber-300 bg-amber-50 text-amber-700 hover:bg-amber-100"
                          : "border-gray-300 bg-white text-gray-700 hover:bg-gray-50"
                      }`}
                    >
                      <PhoneForwarded className="h-4 w-4" />
                      Aktar
                    </button>
                    <div className="flex w-full gap-2 mt-2">
                      <select
                        className="flex-1 rounded-md border-gray-300 text-sm py-1.5 focus:border-emerald-500 focus:ring-emerald-500"
                        onChange={(e) => {
                          if (e.target.value) {
                            sendWhatsAppTemplate(e.target.value);
                            e.target.value = ""; // reset after send
                          }
                        }}
                        disabled={sendingWhatsapp}
                      >
                        <option value="">WhatsApp Gönder...</option>
                        <option value="hello_world">Demo Mesajı (Hello World)</option>
                        <option value="reservation_confirmation">Rezervasyon Onayı</option>
                        <option value="checkin_welcome">Giriş Hoşgeldiniz Mesajı</option>
                        <option value="checkout_thank_you">Çıkış Teşekkür Mesajı</option>
                      </select>
                    </div>
                  </div>
                </div>
                {showTransfer && (
                  <div className="p-3 bg-amber-50 rounded-md border border-amber-100 flex flex-col gap-2">
                    <label className="text-xs font-medium text-amber-800">Aktarılacak Hedef</label>
                    <div className="flex flex-col gap-2">
                      <select 
                        className="w-full rounded-md border-gray-300 text-sm py-1.5 focus:border-amber-500 focus:ring-amber-500"
                        onChange={(e) => setTransferTarget(e.target.value)}
                        value={transferTarget.startsWith("client:") ? transferTarget : "custom"}
                      >
                        <option value="">-- Hedef Seçin --</option>
                        <option value="client:reception">Resepsiyon</option>
                        <option value="client:restaurant">Restoran</option>
                        <option value="client:spa">{interfaceLabel("dashboard.spaWellness", "Spa & Wellness")}</option>
                        <option value="client:concierge">{interfaceLabel("settings.roles.concierge", "Concierge")}</option>
                        <option value="custom">Diğer Numara (Dış Hat)...</option>
                      </select>
                      
                      {(!transferTarget.startsWith("client:") || transferTarget === "custom") && (
                        <input
                          type="text"
                          value={transferTarget === "custom" ? "" : transferTarget}
                          onChange={(e) => setTransferTarget(e.target.value)}
                          className="w-full rounded-md border-gray-300 shadow-sm focus:border-amber-500 focus:ring-amber-500 sm:text-sm px-3 py-2"
                          placeholder="+90555... veya dahili"
                        />
                      )}
                      
                      <button
                        onClick={transferCall}
                        disabled={transferring || !transferTarget || transferTarget === "custom"}
                        className="w-full bg-amber-600 text-white px-3 py-2 rounded-md text-sm font-medium hover:bg-amber-700 disabled:opacity-50 mt-1"
                      >
                        {transferring ? 'Aktarılıyor...' : 'Çağrıyı Aktar'}
                      </button>
                    </div>
                  </div>
                )}
                {showDialpad && (
                  <div className="grid grid-cols-3 gap-2 p-2 bg-gray-50 rounded-md border border-gray-100">
                    {['1', '2', '3', '4', '5', '6', '7', '8', '9', '*', '0', '#'].map((digit) => (
                      <button
                        key={digit}
                        type="button"
                        onClick={() => {
                          if (callRef.current) callRef.current.sendDigits(digit);
                        }}
                        className="flex items-center justify-center h-10 bg-white border border-gray-200 rounded-md shadow-sm text-lg font-medium text-gray-700 hover:bg-gray-50 active:bg-gray-100"
                      >
                        {digit}
                      </button>
                    ))}
                  </div>
                )}
                <button
                  type="button"
                  onClick={endCall}
                  className="w-full rounded-md bg-red-600 px-3 py-2 text-sm font-medium text-white hover:bg-red-700"
                >
                  Görüşmeyi sonlandır
                </button>
              </div>
            ) : (status === "ready" || status === "connecting" || (status === "idle" && agentState !== "offline")) ? (
              <div className="space-y-2">
                <label className="block text-xs font-medium text-gray-600">
                  Aranacak numara
                </label>
                <input
                  type="tel"
                  inputMode="tel"
                  value={dialNumber}
                  onChange={(e) => setDialNumber(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && status !== "connecting") startCall();
                  }}
                  disabled={status === "connecting"}
                  placeholder="+90 5XX XXX XX XX"
                  className="w-full rounded-md border border-gray-300 px-3 py-2 text-sm text-gray-900 focus:border-gray-500 focus:outline-none disabled:bg-gray-50 disabled:text-gray-400"
                />
                <button
                  type="button"
                  onClick={startCall}
                  disabled={!dialNumber.trim() || status === "connecting"}
                  className="w-full rounded-md bg-emerald-600 px-3 py-2 text-sm font-medium text-white hover:bg-emerald-700 disabled:cursor-not-allowed disabled:bg-gray-200 disabled:text-gray-500"
                >
                  {status === "connecting" ? "Bağlanıyor..." : "Ara"}
                </button>
                {status === "connecting" ? (
                  <button
                    type="button"
                    onClick={endCall}
                    className="w-full rounded-md bg-red-600 px-3 py-2 text-sm font-medium text-white hover:bg-red-700"
                  >
                    İptal Et
                  </button>
                ) : (
                  <div className="border-t border-gray-100 pt-3 mt-3">
                    <label className="block text-[10px] uppercase font-semibold text-gray-400 mb-1">
                      Durum Kontrolü
                    </label>
                    <div className="flex gap-2 items-center">
                      <select
                        value={agentState}
                        onChange={(e) => updateAgentState(e.target.value)}
                        className="flex-1 rounded-md border-gray-300 text-xs py-1.5 focus:border-emerald-500 focus:ring-emerald-500"
                      >
                        <option value="ready">🟢 Müsait (Hazır)</option>
                        <option value="wrap_up">🟡 Wrap-up</option>
                        <option value="break_short">☕ Kısa Mola</option>
                        <option value="break_meal">🍔 Yemek Molası</option>
                        <option value="meeting">👥 Toplantı</option>
                        <option value="training">🎓 Eğitim</option>
                        <option value="offline">🔴 Çevrimdışı</option>
                      </select>
                      <span className="text-xs font-mono bg-gray-100 px-2 py-1 rounded text-gray-600">
                        {formatTimer(agentStateDuration)}
                      </span>
                    </div>
                  </div>
                )}
              </div>
            ) : status === "activating" ? (
              <button
                type="button"
                disabled
                className="w-full cursor-not-allowed rounded-md bg-gray-200 px-3 py-2 text-sm font-medium text-gray-500"
              >
                Etkinleştiriliyor...
              </button>
            ) : (
              <button
                type="button"
                onClick={activate}
                disabled={!isReadyToActivate}
                className={`w-full flex items-center justify-center gap-2 rounded-md px-3 py-2 text-sm font-medium transition-colors ${
                  isReadyToActivate 
                    ? "bg-emerald-600 text-white hover:bg-emerald-700" 
                    : "bg-gray-200 text-gray-500 cursor-not-allowed"
                }`}
              >
                <span className={`w-2 h-2 rounded-full ${isReadyToActivate ? "bg-white" : "bg-gray-400"}`}></span>
                {isReadyToActivate ? "Müsait (Çevrimiçi Ol)" : "Telefon hazırlanıyor..."}
              </button>
            )}
          </div>
          )}
          {/* Call Disposition Overlay */}
          {agentState === "wrap_up" && (
            <div className="absolute inset-0 bg-white/95 z-50 flex flex-col p-4 overflow-y-auto text-xs">
              <div className="border-b border-gray-100 pb-2 mb-3">
                <h3 className="font-semibold text-gray-900 text-sm">Çağrı Değerlendirme Formu</h3>
                <p className="text-[10px] text-gray-500">Müsait durumuna geçebilmek için lütfen formu doldurun.</p>
              </div>
              <form onSubmit={async (e) => {
                e.preventDefault();
                try {
                  await axios.post("/contact-center/agents/disposition", {
                    call_id: lastCallSid || null,
                    disposition: dispositionReason,
                    notes: dispositionNotes,
                    tags: dispositionTags.split(",").map(t => t.trim()).filter(Boolean),
                    callback_at: dispositionOutcome === "callback_requested" && dispositionCallbackTime ? new Date(dispositionCallbackTime).toISOString() : null,
                    linked_reservation_id: dispositionReservationId || null,
                    linked_complaint_id: dispositionComplaintId || null,
                  });
                  // Reset states
                  setDispositionNotes("");
                  setDispositionTags("");
                  setDispositionCallbackTime("");
                  setDispositionReservationId("");
                  setDispositionComplaintId("");
                  setAgentState("ready");
                  setAgentStateDuration(0);
                } catch (err) {
                  console.error(err);
                  toast.error("Çağrı değerlendirmesi kaydedilemedi. Lütfen tekrar deneyin.");
                }
              }} className="space-y-3 flex-1 flex flex-col justify-between">
                <div className="space-y-2.5">
                  <div>
                    <label className="block text-[10px] font-semibold uppercase text-gray-400 mb-1">Arama Nedeni</label>
                    <select
                      value={dispositionReason}
                      onChange={(e) => setDispositionReason(e.target.value)}
                      className="w-full rounded-md border-gray-300 text-xs py-1.5 focus:border-emerald-500 focus:ring-emerald-500"
                    >
                      <option value="reservation">Rezervasyon Sorgusu</option>
                      <option value="complaint">Şikayet & Destek</option>
                      <option value="info">Bilgi Talebi</option>
                      <option value="other">Diğer</option>
                    </select>
                  </div>

                  <div>
                    <label className="block text-[10px] font-semibold uppercase text-gray-400 mb-1">Görüşme Sonucu</label>
                    <select
                      value={dispositionOutcome}
                      onChange={(e) => setDispositionOutcome(e.target.value)}
                      className="w-full rounded-md border-gray-300 text-xs py-1.5 focus:border-emerald-500 focus:ring-emerald-500"
                    >
                      <option value="completed">Çözüldü / Tamamlandı</option>
                      <option value="callback_requested">Geri Arama İstendi</option>
                      <option value="no_answer">Ulaşılamadı</option>
                    </select>
                  </div>

                  {dispositionOutcome === "callback_requested" && (
                    <div>
                      <label className="block text-[10px] font-semibold uppercase text-gray-400 mb-1">Geri Arama Zamanı</label>
                      <input
                        type="datetime-local"
                        value={dispositionCallbackTime}
                        onChange={(e) => setDispositionCallbackTime(e.target.value)}
                        required
                        className="w-full rounded-md border-gray-300 text-xs py-1 focus:border-emerald-500 focus:ring-emerald-500"
                      />
                    </div>
                  )}

                  <div className="grid grid-cols-2 gap-2">
                    <div>
                      <label className="block text-[10px] font-semibold uppercase text-gray-400 mb-1">Rezervasyon ID</label>
                      <input
                        type="text"
                        value={dispositionReservationId}
                        onChange={(e) => setDispositionReservationId(e.target.value)}
                        placeholder="Opsiyonel"
                        className="w-full rounded-md border-gray-300 text-xs py-1 focus:border-emerald-500 focus:ring-emerald-500"
                      />
                    </div>
                    <div>
                      <label className="block text-[10px] font-semibold uppercase text-gray-400 mb-1">Şikayet ID</label>
                      <input
                        type="text"
                        value={dispositionComplaintId}
                        onChange={(e) => setDispositionComplaintId(e.target.value)}
                        placeholder="Opsiyonel"
                        className="w-full rounded-md border-gray-300 text-xs py-1 focus:border-emerald-500 focus:ring-emerald-500"
                      />
                    </div>
                  </div>

                  <div>
                    <label className="block text-[10px] font-semibold uppercase text-gray-400 mb-1">Notlar</label>
                    <textarea
                      value={dispositionNotes}
                      onChange={(e) => setDispositionNotes(e.target.value)}
                      placeholder="Görüşme detayları..."
                      rows={2}
                      className="w-full rounded-md border-gray-300 text-xs py-1 focus:border-emerald-500 focus:ring-emerald-500"
                    />
                  </div>

                  <div>
                    <label className="block text-[10px] font-semibold uppercase text-gray-400 mb-1">Etiketler (Virgülle Ayırın)</label>
                    <input
                      type="text"
                      value={dispositionTags}
                      onChange={(e) => setDispositionTags(e.target.value)}
                      placeholder="örn: vip, satış, şikayet"
                      className="w-full rounded-md border-gray-300 text-xs py-1 focus:border-emerald-500 focus:ring-emerald-500"
                    />
                  </div>
                </div>

                <button
                  type="submit"
                  className="w-full bg-emerald-600 hover:bg-emerald-700 text-white font-medium py-2 rounded-md transition-colors mt-3"
                >
                  Kaydet ve Müsait Ol
                </button>
              </form>
            </div>
          )}
        </div>
      ) : hideLauncher ? null : (
        <button
          type="button"
          onClick={() => setOpen(true)}
          className={`flex h-12 w-12 items-center justify-center rounded-full text-white shadow-lg ${
            status === "incoming"
              ? "animate-pulse bg-amber-500"
              : status === "ready" || status === "on_call"
                ? "bg-emerald-600"
                : "bg-black hover:bg-gray-800"
          }`}
          aria-label="Softphone"
          title="Softphone"
        >
          <svg
            xmlns="http://www.w3.org/2000/svg"
            viewBox="0 0 24 24"
            fill="currentColor"
            className="h-5 w-5"
          >
            <path d="M6.62 10.79a15.05 15.05 0 0 0 6.59 6.59l2.2-2.2a1 1 0 0 1 1.02-.24 11.36 11.36 0 0 0 3.57.57 1 1 0 0 1 1 1V20a1 1 0 0 1-1 1A17 17 0 0 1 3 4a1 1 0 0 1 1-1h3.5a1 1 0 0 1 1 1c0 1.25.2 2.45.57 3.57a1 1 0 0 1-.25 1.02l-2.2 2.2z" />
          </svg>
        </button>
      )}

      {/* Guest 360 Sidebar */}
      {open && guestInfo && (
        <div className="w-80 rounded-lg border border-gray-200 bg-white shadow-xl flex flex-col max-h-[500px] overflow-y-auto">
          <div className="border-b border-gray-100 px-4 py-3 bg-gray-50 flex items-center justify-between">
            <div className="flex items-center gap-2">
              <span className="text-sm font-semibold text-gray-900">Misafir 360 Profil</span>
              {guestInfo.vip_level && guestInfo.vip_level !== "Normal" && (
                <span className="rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-bold text-amber-800">
                  {guestInfo.vip_level}
                </span>
              )}
            </div>
          </div>
          
          <div className="p-4 space-y-4 text-xs">
            <div className="space-y-1">
              <div className="text-sm font-medium text-gray-800">{guestInfo.name}</div>
              <div className="text-gray-500">{guestInfo.phone}</div>
              {guestInfo.email && <div className="text-gray-500">{guestInfo.email}</div>}
            </div>

            <hr className="border-gray-100" />

            <div className="grid grid-cols-2 gap-3 bg-indigo-50/50 p-2.5 rounded-md">
              <div>
                <span className="text-[10px] text-gray-400 block uppercase font-medium">Oda</span>
                <span className="font-semibold text-gray-800">{guestInfo.room_number || "Oda Atanmadı"}</span>
              </div>
              <div>
                <span className="text-[10px] text-gray-400 block uppercase font-medium">Dil</span>
                <span className="font-semibold text-gray-800 uppercase">{guestInfo.language || "TR"}</span>
              </div>
              <div>
                <span className="text-[10px] text-gray-400 block uppercase font-medium">Açık Talepler</span>
                <span className="font-semibold text-gray-800">{guestInfo.open_requests_count || 0}</span>
              </div>
              <div>
                <span className="text-[10px] text-gray-400 block uppercase font-medium">Toplam Rezervasyon</span>
                <span className="font-semibold text-gray-800">{guestInfo.total_reservations || 0}</span>
              </div>
            </div>

            {guestInfo.check_out && (
              <div className="text-gray-600 bg-gray-50 p-2 rounded">
                <strong>Çıkış Tarihi:</strong> {new Date(guestInfo.check_out).toLocaleDateString("tr-TR")}
              </div>
            )}

            {guestInfo.recent_calls && guestInfo.recent_calls.length > 0 && (
              <div className="space-y-2">
                <div className="font-medium text-gray-700">Son Görüşmeler</div>
                <div className="space-y-2">
                  {guestInfo.recent_calls.map((c) => (
                    <div key={c.id} className="border-l-2 border-indigo-200 pl-2 py-0.5 space-y-0.5">
                      <div className="flex justify-between text-[10px] text-gray-400">
                        <span>{new Date(c.started_at).toLocaleDateString("tr-TR")}</span>
                        <span className="capitalize">{c.direction === "inbound" ? "Gelen" : "Giden"}</span>
                      </div>
                      {c.notes && <div className="text-gray-700 italic">"{c.notes}"</div>}
                      <div className="text-[10px] text-gray-500">
                        Durum: <span className="font-medium">{c.status}</span>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
