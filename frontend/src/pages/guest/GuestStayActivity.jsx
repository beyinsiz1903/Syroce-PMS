import React, { useCallback, useEffect, useRef, useState } from "react";
import axios from "axios";
import { ClipboardList, Loader2, MessageSquare, Phone, RefreshCw, Send } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { LOCALE, REQUEST_PROGRESS } from "./constants";
import { getLocalizedText } from "./roomServiceLabels";

const REQUEST_STATUS_STYLE = {
  new: "bg-sky-50 text-sky-950",
  assigned: "bg-indigo-50 text-indigo-950",
  in_progress: "bg-amber-50 text-amber-950",
  completed: "bg-emerald-50 text-emerald-950",
  cancelled: "bg-slate-100 text-slate-800",
  unknown: "bg-slate-100 text-slate-800",
};

function fmtGuestTime(iso, lang) {
  if (!iso) return "";
  try {
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return "";
    return date.toLocaleString(LOCALE[lang] || "tr-TR", {
      day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit",
    });
  } catch {
    return "";
  }
}

function GuestTime({ value, lang }) {
  const label = fmtGuestTime(value, lang);
  return label ? <time dateTime={value} className="text-xs text-slate-500">{label}</time> : null;
}

export function HotelContact({ phone, copy }) {
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-xl border border-slate-200 bg-slate-50 p-3">
      {phone && (
        <a href={"tel:" + phone} className="inline-flex min-h-11 items-center gap-2 rounded-lg border border-slate-200 bg-white px-3 text-sm font-semibold text-slate-800 hover:bg-slate-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-700">
          <Phone className="h-4 w-4" aria-hidden="true" />{copy.call}
        </a>
      )}
      <p className="flex-1 basis-48 text-sm leading-5 text-slate-600">{copy.urgent}</p>
    </div>
  );
}

export default function GuestThread({ apiPath, token, t, lang, copy, stayCopy, area, phone, onBrowse, onExpired, onUnread, refreshKey }) {
  const [messages, setMessages] = useState([]);
  const [requests, setRequests] = useState([]);
  const [loaded, setLoaded] = useState(false);
  const [failed, setFailed] = useState(false);
  const [reply, setReply] = useState("");
  const [sending, setSending] = useState(false);
  const [sendStatus, setSendStatus] = useState("");
  const [requestAction, setRequestAction] = useState(null);
  const [requestDraft, setRequestDraft] = useState("");
  const [requestFeedback, setRequestFeedback] = useState(null);
  const [requestBusy, setRequestBusy] = useState(false);
  const mountedRef = useRef(false);
  const latestLoad = useRef(0);
  const sendGuard = useRef(false);
  const scrollRef = useRef(null);
  const stickToLatest = useRef(true);
  const requestGuard = useRef(false);
  const seenKey = "room-qr-seen:" + token;
  const [seen] = useState(() => {
    try { return new Set(JSON.parse(window.sessionStorage.getItem(seenKey) || "[]")); }
    catch { return new Set(); }
  });
  const progress = REQUEST_PROGRESS[lang] || REQUEST_PROGRESS.tr;

  const load = useCallback(async () => {
    const sequence = ++latestLoad.current;
    try {
      const { data } = await axios.get(apiPath + "/thread", { headers: { "X-Guest-Session": token } });
      if (!mountedRef.current || sequence !== latestLoad.current) return;
      setMessages(Array.isArray(data?.messages) ? data.messages : []);
      setRequests(Array.isArray(data?.requests) ? data.requests : []);
      setLoaded(true);
      setFailed(false);
    } catch (error) {
      if (!mountedRef.current || sequence !== latestLoad.current) return;
      if ([401, 403, 410].includes(error.response?.status)) onExpired();
      else setFailed(true);
    }
  }, [apiPath, token, onExpired]);

  useEffect(() => {
    mountedRef.current = true;
    const refreshVisible = () => { if (!document.hidden) load(); };
    const timer = setInterval(refreshVisible, 15000);
    document.addEventListener("visibilitychange", refreshVisible);
    window.addEventListener("online", refreshVisible);
    return () => {
      mountedRef.current = false;
      latestLoad.current += 1;
      clearInterval(timer);
      document.removeEventListener("visibilitychange", refreshVisible);
      window.removeEventListener("online", refreshVisible);
    };
  }, [load]);

  useEffect(() => { load(); }, [load, refreshKey]);
  useEffect(() => {
    const requestIds = new Set(requests.map(request => request.id));
    const counts = { requests: 0, contact: 0 };
    let changed = false;
    for (const message of messages) {
      if (message.sender_type !== "staff" || !message.id || seen.has(message.id)) continue;
      const group = requestIds.has(message.request_id) ? "requests" : "contact";
      if (area === group && !document.hidden) {
        seen.add(message.id);
        changed = true;
      } else counts[group]++;
    }
    if (changed) {
      try { window.sessionStorage.setItem(seenKey, JSON.stringify([...seen].slice(-300))); }
      catch { /* Keep the read markers in memory. */ }
    }
    onUnread(previous => previous.requests === counts.requests && previous.contact === counts.contact ? previous : counts);
  }, [area, messages, onUnread, requests, seen, seenKey]);
  const lastMessageId = messages.at(-1)?.id;
  useEffect(() => {
    const thread = scrollRef.current;
    if (thread && stickToLatest.current) thread.scrollTop = thread.scrollHeight;
  }, [lastMessageId, area]);

  const send = async (event) => {
    event.preventDefault();
    const text = reply.trim();
    if (!text || sendGuard.current) return;
    sendGuard.current = true;
    setSending(true);
    setSendStatus("");
    try {
      const { data } = await axios.post(
        apiPath + "/thread/message", { body: text },
        { headers: { "X-Guest-Session": token } },
      );
      if (!mountedRef.current) return;
      if (scrollRef.current) scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
      stickToLatest.current = true;
      if (data?.message?.id) setMessages(previous =>
        previous.some(message => message.id === data.message.id) ? previous : [...previous, data.message],
      );
      setReply("");
      setSendStatus("sent");
      load();
    } catch (error) {
      if (!mountedRef.current) return;
      const status = error.response?.status;
      if ([401, 403, 410].includes(status)) onExpired();
      else setSendStatus(status === 429 ? "limit" : "failed");
    } finally {
      sendGuard.current = false;
      if (mountedRef.current) setSending(false);
    }
  };

  const chooseRequestAction = (id, type) => {
    setRequestAction({ id, type });
    setRequestDraft("");
    setRequestFeedback(null);
  };

  const sendRequestAction = async event => {
    event.preventDefault();
    if (requestGuard.current || !requestAction) return;
    const { id, type } = requestAction;
    const text = requestDraft.trim();
    if (type !== "cancel" && !text) return;
    requestGuard.current = true;
    setRequestBusy(true);
    setRequestFeedback(null);
    const headers = { "X-Guest-Session": token };
    try {
      if (type === "cancel") {
        await axios.post(apiPath + "/requests/" + encodeURIComponent(id) + "/cancel", null, { headers });
        setRequests(previous => previous.map(item => item.id === id ? { ...item, status: "cancelled", can_cancel: false } : item));
      } else {
        const { data } = await axios.post(apiPath + "/thread/message", { body: text, request_id: id, reopen: type === "reopen" }, { headers });
        if (data?.message?.id) setMessages(previous => previous.some(message => message.id === data.message.id) ? previous : [...previous, data.message]);
        if (type === "reopen") setRequests(previous => previous.map(item => item.id === id ? { ...item, status: "new" } : item));
      }
      if (!mountedRef.current) return;
      setRequestFeedback({ id, text: type === "cancel" ? stayCopy.cancelDone : type === "reopen" ? stayCopy.reopened : stayCopy.followSent });
      setRequestDraft("");
      setRequestAction(null);
      load();
    } catch (error) {
      if (!mountedRef.current) return;
      const status = error.response?.status;
      if ([401, 403, 410].includes(status)) onExpired();
      else {
        setRequestFeedback({ id, error: true, text: status === 429 ? t.rateLimit : stayCopy.actionFailed });
        if (status === 409) load();
      }
    } finally {
      requestGuard.current = false;
      if (mountedRef.current) setRequestBusy(false);
    }
  };

  if (area !== "requests" && area !== "contact") return null;

  const showRequests = area === "requests";
  const byRequest = new Map(requests.map(request => [request.id, request]));
  const requestLabel = request => getLocalizedText(request?.labels, lang, progress.fallback);
  const title = showRequests ? progress.title : copy.contact;

  return (
    <Card className="overflow-hidden rounded-3xl border-slate-200 bg-white shadow-sm" aria-label={title} data-testid={showRequests ? undefined : "guest-thread-card"}>
      <CardHeader className="gap-2 border-b border-slate-100 px-4 py-4 sm:px-6 sm:py-5">
        <div className="flex items-center justify-between gap-3">
          <div className="flex min-w-0 items-center gap-3">
            <div className="rounded-xl bg-teal-50 p-2.5 text-teal-800">
              {showRequests ? <ClipboardList className="h-5 w-5" aria-hidden="true" /> : <MessageSquare className="h-5 w-5" aria-hidden="true" />}
            </div>
            <CardTitle className="text-xl font-semibold">{title}</CardTitle>
          </div>
          <Button type="button" variant="outline" size="icon" className="h-11 w-11 shrink-0 rounded-xl text-slate-700" onClick={load} title={copy.refresh} aria-label={copy.refresh}>
            <RefreshCw className="h-4 w-4" aria-hidden="true" />
          </Button>
        </div>
        <p className="text-sm leading-6 text-slate-600">{showRequests ? copy.requestsIntro : copy.contactIntro}</p>
      </CardHeader>
      <CardContent className="space-y-4 px-4 py-4 sm:px-6 sm:py-5">
        {failed && (
          <div role="status" className="flex flex-wrap items-center justify-between gap-2 rounded-xl bg-amber-50 p-3 text-sm text-amber-950">
            <span>{copy.unableToRefresh}</span>
            <Button type="button" variant="outline" className="min-h-11" onClick={load}>{t.tryAgain}</Button>
          </div>
        )}
        {!loaded && !failed && <p role="status" className="text-sm text-slate-600">{copy.loading}</p>}
        {showRequests ? (
          loaded && (requests.length > 0 ? (
            <ul className="space-y-3">
              {requests.map(request => {
                const status = Object.hasOwn(REQUEST_STATUS_STYLE, request.status) ? request.status : "unknown";
                const replies = messages.filter(message => message.request_id === request.id && (message.sender_type === "staff" || !message.category));
                const activeAction = requestAction?.id === request.id ? requestAction.type : null;
                const canAddDetail = ["new", "assigned", "in_progress"].includes(status);
                return (
                  <li key={request.id} className="rounded-2xl border border-slate-200 bg-white p-4">
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <h3 className="min-w-0 break-words font-semibold text-slate-950">{requestLabel(request)}</h3>
                      <span className={"rounded-full px-2.5 py-1 text-xs font-semibold " + REQUEST_STATUS_STYLE[status]}>{progress[status]}</span>
                    </div>
                    <div className="mt-1"><GuestTime value={request.updated_at || request.created_at} lang={lang} /></div>
                    <p className="mt-1 text-sm text-slate-600">{copy.statusDetails[status]}</p>
                    {replies.map(message => (
                      <div key={message.id} className="mt-3 rounded-xl bg-teal-50 p-3">
                        <div className="flex flex-wrap items-baseline justify-between gap-x-3 text-sm font-semibold text-teal-900">
                          <span>{message.sender_type === "staff" ? copy.requestReply : t.you}</span><GuestTime value={message.created_at} lang={lang} />
                        </div>
                        <p className="mt-1 whitespace-pre-wrap break-words text-sm text-slate-800" dir="auto">{message.body}</p>
                      </div>
                    ))}
                    {requestFeedback?.id === request.id && <p role="status" className={requestFeedback.error ? "mt-3 text-sm text-red-800" : "mt-3 text-sm text-teal-900"}>{requestFeedback.text}</p>}
                    {activeAction ? (
                      <form onSubmit={sendRequestAction} className="mt-3 space-y-2">
                        {activeAction === "cancel" ? <p className="text-sm text-slate-700">{stayCopy.cancelPrompt}</p> : (
                          <>
                            <Label htmlFor={"request-note-" + request.id}>{activeAction === "reopen" ? stayCopy.help : stayCopy.detail}</Label>
                            <Textarea id={"request-note-" + request.id} rows={3} maxLength={2000} dir="auto"
                              value={requestDraft} onChange={event => setRequestDraft(event.target.value)}
                              disabled={requestBusy} className="text-base" />
                          </>
                        )}
                        <div className="flex flex-wrap items-center gap-2">
                          <Button type="submit" variant={activeAction === "cancel" ? "destructive" : "default"}
                            className="min-h-11 whitespace-normal" disabled={requestBusy || (activeAction !== "cancel" && !requestDraft.trim())}>
                            {requestBusy ? t.sending : activeAction === "cancel" ? stayCopy.cancel : t.send}
                          </Button>
                          <Button type="button" variant="outline" className="min-h-11" disabled={requestBusy}
                            onClick={() => { setRequestAction(null); setRequestFeedback(null); }}>
                            {activeAction === "cancel" ? stayCopy.keep : t.back}
                          </Button>
                        </div>
                      </form>
                    ) : (
                      <div className="mt-3 flex flex-wrap gap-2">
                        {(canAddDetail || status === "completed") && <Button type="button" variant="outline" className="min-h-11 whitespace-normal" disabled={requestBusy}
                          onClick={() => chooseRequestAction(request.id, status === "completed" ? "reopen" : "detail")}>
                          {status === "completed" ? stayCopy.help : stayCopy.detail}
                        </Button>}
                        {request.can_cancel && status === "new" && <Button type="button" variant="ghost" className="min-h-11 text-red-800"
                          disabled={requestBusy} onClick={() => chooseRequestAction(request.id, "cancel")}>{stayCopy.cancel}</Button>}
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          ) : (
            <div className="rounded-2xl bg-slate-50 px-4 py-6 text-center">
              <p className="mb-3 text-sm text-slate-700">{copy.emptyRequests}</p>
              <Button type="button" variant="outline" className="min-h-11" onClick={onBrowse}>{copy.browse}</Button>
            </div>
          ))
        ) : (
          <>
            <HotelContact phone={phone} copy={copy} />
            {loaded && (
              <div
                ref={scrollRef} role="log" aria-label={t.conversation} tabIndex={0}
                className="max-h-[25rem] space-y-3 overflow-y-auto rounded-xl bg-slate-50 p-3 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-teal-700"
                onScroll={event => {
                  const node = event.currentTarget;
                  stickToLatest.current = node.scrollHeight - node.scrollTop - node.clientHeight < 32;
                }}
                data-testid="guest-thread-messages"
              >
                {!messages.length && <p className="py-4 text-center text-sm text-slate-600">{t.noMessages}</p>}
                {messages.map(message => {
                  const isGuest = message.sender_type === "guest";
                  const request = byRequest.get(message.request_id);
                  return (
                    <div key={message.id} className={"flex " + (isGuest ? "justify-end" : "justify-start")}>
                      <div className={"min-w-0 max-w-[90%] rounded-2xl px-3 py-2.5 text-sm sm:max-w-[80%] " + (isGuest ? "bg-teal-50 text-slate-950" : "border border-slate-200 bg-white text-slate-950")}>
                        <div className="mb-1 flex flex-wrap items-baseline gap-x-3 gap-y-0.5">
                          <span className="font-semibold text-teal-900">{isGuest ? t.you : t.team}</span>
                          <GuestTime value={message.created_at} lang={lang} />
                        </div>
                        {request && <p className="mb-1 text-xs font-medium text-slate-600">{requestLabel(request)}</p>}
                        <p className="whitespace-pre-wrap break-words leading-5" dir="auto">{message.body}</p>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
            <form onSubmit={send} className="space-y-2">
              <Label htmlFor="guest-reply" className="text-sm font-semibold">{copy.compose}</Label>
              <Textarea
                id="guest-reply" value={reply} onChange={event => { setReply(event.target.value); setSendStatus(""); }}
                placeholder={t.replyPlaceholder} maxLength={2000} rows={3} disabled={sending}
                dir="auto" className="resize-y text-base" data-testid="input-guest-reply"
              />
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p role="status" className={sendStatus === "sent" ? "text-sm text-teal-900" : "text-sm text-red-800"}>
                  {sendStatus === "sent" ? copy.messageSent : sendStatus === "limit" ? t.rateLimit : sendStatus === "failed" ? copy.messageFailed : ""}
                </p>
                <Button type="submit" disabled={!reply.trim() || sending} className="ms-auto min-h-11 gap-2 rounded-xl bg-teal-900 px-4 text-white hover:bg-teal-800" data-testid="button-guest-send">
                  {sending ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> : <Send className="h-4 w-4" aria-hidden="true" />}
                  {sending ? t.sending : t.send}
                </Button>
              </div>
            </form>
          </>
        )}
      </CardContent>
    </Card>
  );
}
