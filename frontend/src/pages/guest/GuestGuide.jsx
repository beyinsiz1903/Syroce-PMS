import React from "react";
import { BookOpen, Clock, MapPin, Phone, Utensils, Wifi } from "lucide-react";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { getLocalizedText } from "./roomServiceLabels";

export default function GuestGuide({ guide, lang, copy }) {
  const rows = [
    [copy.wifi, Wifi, getLocalizedText(guide?.wifi, lang)],
    [copy.breakfast, Utensils, getLocalizedText(guide?.breakfast, lang)],
    [copy.checkout, Clock, guide?.checkout_time],
  ].filter(([, , value]) => value);
  const phone = /^\+?\d{7,15}$/.test(guide?.phone) ? guide.phone : null;
  const map = /^https:\/\//i.test(guide?.map_url) ? guide.map_url : null;

  return (
    <Card className="rounded-3xl border-slate-200 bg-white shadow-sm">
      <CardHeader className="px-4 sm:px-6">
        <h2 className="flex items-center gap-3 text-xl font-semibold tracking-tight">
          <BookOpen className="h-5 w-5 text-teal-800" aria-hidden="true" />{copy.guide}
        </h2>
      </CardHeader>
      <CardContent className="space-y-3 px-4 sm:px-6">
        {rows.length === 0 && !map && !phone && <p className="text-sm text-slate-600">{copy.emptyGuide}</p>}
        <dl className="grid gap-2 sm:grid-cols-2">
          {rows.map(([title, Icon, value]) => (
            <div key={title} className="min-w-0 rounded-xl bg-slate-50 p-3">
              <dt className="flex items-center gap-2 text-sm font-semibold text-slate-900">
                <Icon className="h-4 w-4 shrink-0 text-teal-800" aria-hidden="true" />{title}
              </dt>
              <dd className="mt-1 whitespace-pre-wrap break-words text-sm text-slate-700" dir="auto">{value}</dd>
            </div>
          ))}
        </dl>
        {(phone || map) && <div className="flex flex-wrap gap-2">
          {phone && <a href={"tel:" + phone} className="inline-flex min-h-11 items-center gap-2 rounded-xl border border-slate-200 px-3 text-sm text-teal-900">
            <Phone className="h-4 w-4" aria-hidden="true" />{copy.telephone}
          </a>}
          {map && <a href={map} target="_blank" rel="noreferrer" className="inline-flex min-h-11 items-center gap-2 rounded-xl border border-slate-200 px-3 text-sm text-teal-900">
            <MapPin className="h-4 w-4" aria-hidden="true" />{copy.map}
          </a>}
        </div>}
      </CardContent>
    </Card>
  );
}
