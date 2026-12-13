import React, { useRef, useState } from "react";
import axios from "axios";
import { KeyRound } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";

export default function RoomStayCodeAction({ roomId, bookingId }) {
  const { i18n } = useTranslation();
  const tr = (i18n?.resolvedLanguage || i18n?.language || "").startsWith("tr");
  const [state, setState] = useState({ code: "", status: "idle" });
  const pending = useRef(false);

  const show = async () => {
    if (pending.current) return;
    pending.current = true;
    setState({ code: "", status: "loading" });
    try {
      const result = await axios.post("/rooms/" + encodeURIComponent(roomId) + "/qr-stay-code", null,
        { params: bookingId ? { booking_id: bookingId } : undefined });
      setState({ code: result.data.code, status: "ready" });
    } catch (error) {
      setState({ code: "", status: error.response?.status === 409 ? "noStay" : "failed" });
    } finally {
      pending.current = false;
    }
  };

  if (!roomId) return null;
  return (
    <div className="space-y-2">
      <Button type="button" variant="outline" onClick={show} disabled={state.status === "loading"}>
        <KeyRound className="h-4 w-4" aria-hidden="true" />{tr ? "Konaklama kodunu göster" : "Show the stay code"}
      </Button>
      <div aria-live="polite">
        {state.code && (
          <div className="rounded-xl bg-slate-50 p-3">
            <p dir="ltr" className="select-all font-mono text-xl font-semibold tracking-widest text-slate-900">{state.code}</p>
            <p className="mt-1 text-sm text-slate-600">
              {tr ? "Bu kodu yalnızca odanın kayıtlı misafiriyle paylaşın." : "Share this code with the registered guest in this room."}
            </p>
          </div>
        )}
        {state.status === "noStay" && <p className="text-sm text-slate-600">{tr ? "Bu odada aktif konaklama bulunamadı." : "There is no active stay in this room."}</p>}
        {state.status === "failed" && <p className="text-sm text-red-800">{tr ? "Konaklama kodu alınamadı." : "The stay code could not be retrieved."}</p>}
      </div>
    </div>
  );
}
