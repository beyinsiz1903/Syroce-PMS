import React, { useCallback, useEffect, useState } from "react";
import axios from "axios";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";

const TEXT = {
  tr: {
    title: "SPA ve golf randevusu", spa: "SPA", golf: "Golf", choose: "Hizmet seçin", when: "İstediğiniz saat",
    party: "Kişi sayısı", notes: "Not", send: "Talep gönder", sent: "Talebiniz ekibe iletildi. Onaylanınca burada görünür.",
    requested: "Yanıt bekliyor", confirmed: "Onaylandı", declined: "Uygun değil", mine: "Talepleriniz",
    fail: "Talep gönderilemedi.",
  },
  en: {
    title: "SPA and golf booking", spa: "SPA", golf: "Golf", choose: "Choose a service", when: "Preferred time",
    party: "Players", notes: "Note", send: "Send request", sent: "Your request was sent to the team. It shows here once confirmed.",
    requested: "Waiting", confirmed: "Confirmed", declined: "Not available", mine: "Your requests",
    fail: "Could not send the request.",
  },
};

export default function GuestActivityBooking({ apiPath, token, lang }) {
  const text = TEXT[lang] || TEXT.en;
  const headers = { "X-Guest-Session": token };
  const [catalog, setCatalog] = useState({ spa_services: [], golf_courses: [] });
  const [requests, setRequests] = useState([]);
  const [form, setForm] = useState({ kind: "spa", item_id: "", when: "", party_size: 1, notes: "" });
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const [cat, mine] = await Promise.all([
        axios.get(`${apiPath}/activities`, { headers }),
        axios.get(`${apiPath}/activity-requests`, { headers }),
      ]);
      setCatalog({ spa_services: cat.data?.spa_services || [], golf_courses: cat.data?.golf_courses || [] });
      setRequests(mine.data?.requests || []);
    } catch {
      setCatalog({ spa_services: [], golf_courses: [] });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [apiPath, token]);
  useEffect(() => { load(); }, [load]);

  const items = form.kind === "spa" ? catalog.spa_services : catalog.golf_courses;
  if (!catalog.spa_services.length && !catalog.golf_courses.length) return null;

  const submit = async (event) => {
    event.preventDefault();
    if (busy || !form.item_id || !form.when) return;
    setBusy(true);
    setMessage("");
    try {
      await axios.post(`${apiPath}/activity-requests`, {
        kind: form.kind, item_id: form.item_id, preferred_start: new Date(form.when).toISOString(),
        party_size: Number(form.party_size), notes: form.notes || null,
      }, { headers });
      setMessage(text.sent);
      setForm({ ...form, item_id: "", when: "", notes: "" });
      await load();
    } catch (error) {
      const detail = error.response?.data?.detail;
      setMessage(typeof detail === "string" ? detail : text.fail);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card className="mt-5" data-testid="guest-activity-booking">
      <CardHeader><CardTitle className="text-base">{text.title}</CardTitle></CardHeader>
      <CardContent>
        <form onSubmit={submit} className="space-y-3">
          <div className="flex gap-2">
            {catalog.spa_services.length > 0 && <Button type="button" size="sm" variant={form.kind === "spa" ? "default" : "outline"}
              onClick={() => setForm({ ...form, kind: "spa", item_id: "" })}>{text.spa}</Button>}
            {catalog.golf_courses.length > 0 && <Button type="button" size="sm" variant={form.kind === "golf" ? "default" : "outline"}
              onClick={() => setForm({ ...form, kind: "golf", item_id: "" })}>{text.golf}</Button>}
          </div>
          <div>
            <Label htmlFor="activity-item">{text.choose}</Label>
            <select id="activity-item" required className="h-10 w-full rounded-md border bg-background px-3 text-sm"
              value={form.item_id} onChange={(e) => setForm({ ...form, item_id: e.target.value })}>
              <option value="">{text.choose}</option>
              {items.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select>
          </div>
          <div>
            <Label htmlFor="activity-when">{text.when}</Label>
            <input id="activity-when" required type="datetime-local" className="h-10 w-full rounded-md border px-3 text-sm"
              value={form.when} onChange={(e) => setForm({ ...form, when: e.target.value })} />
          </div>
          {form.kind === "golf" && <div>
            <Label htmlFor="activity-party">{text.party}</Label>
            <input id="activity-party" type="number" min="1" max="8" className="h-10 w-full rounded-md border px-3 text-sm"
              value={form.party_size} onChange={(e) => setForm({ ...form, party_size: e.target.value })} />
          </div>}
          <div>
            <Label htmlFor="activity-notes">{text.notes}</Label>
            <Textarea id="activity-notes" value={form.notes} maxLength={500} onChange={(e) => setForm({ ...form, notes: e.target.value })} />
          </div>
          <Button type="submit" disabled={busy} className="w-full">{text.send}</Button>
          {message && <p role="status" className="text-sm">{message}</p>}
        </form>
        {requests.length > 0 && <div className="mt-4 space-y-1">
          <p className="text-sm font-medium">{text.mine}</p>
          {requests.map((row) => <div key={row.id} className="flex justify-between text-sm">
            <span>{row.item_name}</span><span>{text[row.status] || row.status}</span>
          </div>)}
        </div>}
      </CardContent>
    </Card>
  );
}
