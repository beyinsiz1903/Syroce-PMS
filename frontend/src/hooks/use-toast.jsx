"use client";
// shadcn `useToast({ title, description, variant })` sözleşmesini uygulamanın
// tek bildirim katmanı olan sonner'a bağlar. Eski sürüm bildirimleri kendi
// deposunda tutuyordu; o depoyu çizen bileşen uygulamaya hiç eklenmediği için
// bu hook'u kullanan ekranlarda başarı ve hata mesajları görünmüyordu.
import { isValidElement } from "react";
import { toast as sonnerToast } from "sonner";
import { errorMessage } from "@/utils/errorMessage";

// API hatalarının `detail` alanı dizi/nesne olabilir; ham nesne çizilemez.
function displayable(value) {
  return isValidElement(value) ? value : errorMessage(value);
}

function show({ title, description, variant, duration, id }) {
  const notify = variant === "destructive" ? sonnerToast.error : sonnerToast.success;
  const options = {};
  if (id !== undefined) options.id = id;
  if (duration !== undefined) options.duration = duration;
  const detail = displayable(description);
  if (title && detail) options.description = detail;
  return notify(title || detail || "", options);
}

function toast(props) {
  const id = show(props);
  return {
    id,
    dismiss: () => sonnerToast.dismiss(id),
    update: (next) => show({ ...props, ...next, id }),
  };
}

const api = { toast, dismiss: (id) => sonnerToast.dismiss(id) };

// Sabit nesne döner: `toast` çoğu ekranda effect/callback bağımlılığıdır.
function useToast() {
  return api;
}

export { useToast, toast };
