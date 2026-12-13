import React, { useEffect, useState } from "react";
import axios from "axios";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { LANGS } from "@/pages/guest/constants";

const EMPTY = { wifi: {}, breakfast: {}, map_url: "", response_minutes: null, checkout_time: null, phone: null };

export default function RoomGuestGuideSettings({ propertyId, onClose }) {
  const { i18n } = useTranslation();
  const tr = (i18n?.resolvedLanguage || i18n?.language || "").startsWith("tr");
  const [lang, setLang] = useState(tr ? "tr" : "en");
  const [guide, setGuide] = useState(EMPTY);
  const [hotel, setHotel] = useState(null);
  const [status, setStatus] = useState("loading");

  useEffect(() => {
    const controller = new AbortController();
    axios.get("/room-qr/guide", { params: { property_id: propertyId }, signal: controller.signal })
      .then(({ data }) => {
        if (controller.signal.aborted) return;
        setGuide({ wifi: data.wifi, breakfast: data.breakfast, map_url: data.map_url, response_minutes: data.response_minutes,
          checkout_time: data.checkout_time, phone: data.phone });
        setHotel({ checkout: data.default_checkout_time, phone: data.default_phone });
        setStatus("ready");
      })
      .catch(() => { if (!controller.signal.aborted) setStatus("loadFailed"); });
    return () => controller.abort();
  }, [propertyId]);

  const change = (key, value) => {
    setGuide(previous => ({ ...previous, [key]: value }));
    setStatus("ready");
  };

  const save = async event => {
    event.preventDefault();
    setStatus("saving");
    try {
      await axios.put("/room-qr/guide", guide, { params: { property_id: propertyId } });
      setStatus("saved");
    } catch {
      setStatus("saveFailed");
    }
  };

  const saving = status === "saving";
  return (
    <Dialog open onOpenChange={open => { if (!open && !saving) onClose(); }}>
      <DialogContent className="max-h-[90vh] max-w-lg overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{tr ? "Otel rehberi ve yanıt süresi" : "Hotel guide and response time"}</DialogTitle>
          <DialogDescription>
            {tr ? "Rehber bilgileri, QR kodunu okutan herkes tarafından görülebilir. Wi-Fi alanına ağ adını ve bağlantı yönergesini yazın." : "Anyone who scans the QR code can see the guide. Enter the network name and connection instructions for Wi-Fi."}
          </DialogDescription>
        </DialogHeader>
        {status === "loading" && <p role="status">{tr ? "Yükleniyor…" : "Loading…"}</p>}
        {status === "loadFailed" && <p role="alert">{tr ? "Tesis ayarları yüklenemedi." : "The property settings could not be loaded."}</p>}
        {hotel && (
          <form onSubmit={save} className="space-y-4">
            <div className="grid gap-1.5">
              <Label htmlFor="room-guide-language">{tr ? "Rehber dili" : "Guide language"}</Label>
              <select id="room-guide-language" value={lang} onChange={event => setLang(event.target.value)}
                className="h-10 rounded-md border border-input bg-background px-3 text-sm">
                {LANGS.map(item => <option value={item.code} key={item.code}>{item.label}</option>)}
              </select>
            </div>
            {[["wifi", "Wi-Fi", "Wi-Fi"], ["breakfast", "Kahvaltı saatleri ve yeri", "Breakfast hours and location"]].map(([key, titleTr, titleEn]) => (
              <div className="grid gap-1.5" key={key}>
                <Label htmlFor={"room-guide-" + key}>{tr ? titleTr : titleEn}</Label>
                <Textarea id={"room-guide-" + key} rows={2} maxLength={500} dir="auto" value={guide[key]?.[lang] || ""}
                  onChange={event => change(key, { ...guide[key], [lang]: event.target.value })} disabled={saving} />
              </div>
            ))}
            <div className="grid gap-1.5">
              <Label htmlFor="room-guide-map">{tr ? "Otel krokisi bağlantısı" : "Hotel map link"}</Label>
              <Input id="room-guide-map" type="url" maxLength={1000} placeholder="https://" value={guide.map_url}
                onChange={event => change("map_url", event.target.value)} disabled={saving} />
            </div>
            <div className="grid gap-1.5">
              <Label htmlFor="room-guide-minutes">{tr ? "Yanıt hedefi (dakika)" : "Response target (minutes)"}</Label>
              <Input id="room-guide-minutes" type="number" min={1} max={1440} step={1} value={guide.response_minutes ?? ""}
                onChange={event => change("response_minutes", event.target.value ? Number(event.target.value) : null)} disabled={saving} />
              <p className="text-sm text-slate-600">{tr ? "Belirlenen süre aşılırsa görev listesinde uyarı görünür. Boş bırakılırsa süre izlenmez." : "Overdue replies are flagged in the task list. Leave blank to disable the response target."}</p>
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1.5">
                <Label htmlFor="room-guide-checkout">{tr ? "Çıkış saati" : "Checkout time"}</Label>
                <Input id="room-guide-checkout" type="time" value={guide.checkout_time || ""} disabled={saving}
                  onChange={event => change("checkout_time", event.target.value || null)} />
                <p className="text-xs text-slate-600">{tr ? "Tesis varsayılanı" : "Property default"} {hotel.checkout}</p>
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="room-guide-phone">{tr ? "Resepsiyon telefonu" : "Front desk phone"}</Label>
                <Input id="room-guide-phone" type="tel" placeholder={hotel.phone || "+902125550100"} value={guide.phone || ""}
                  pattern="[+]?[0-9]{7,15}" disabled={saving} onChange={event => change("phone", event.target.value || null)} />
                <p className="text-xs text-slate-600">{tr ? "Ülke koduyla, boşluksuz yazın." : "Include the country code and omit spaces."}</p>
              </div>
            </div>
            {status === "saveFailed" && <p role="alert" className="text-sm text-red-800">{tr ? "Ayarlar kaydedilemedi. Bağlantı, telefon ve saat bilgilerini kontrol edin." : "Settings could not be saved. Check the map link, telephone and time."}</p>}
            {status === "saved" && <p role="status" className="text-sm text-teal-900">{tr ? "Rehber ve yanıt süresi kaydedildi." : "The guide and response target were saved."}</p>}
            <Button type="submit" className="w-full" disabled={saving}>{saving ? (tr ? "Kaydediliyor…" : "Saving…") : (tr ? "Kaydet" : "Save")}</Button>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}
