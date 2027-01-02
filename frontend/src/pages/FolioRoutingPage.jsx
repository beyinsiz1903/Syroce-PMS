import { useEffect, useState } from "react";
import api from "@/api/axios";
import { ArrowRightLeft, Loader2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { PageHeader } from "@/components/ui/page-header";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";

import { errorMessage } from "@/utils/errorMessage";
import { confirmDialog, alertDialog } from '@/lib/dialogs';
import { useTranslation } from 'react-i18next';
export default function FolioRoutingPage() {
  const { t } = useTranslation();
  const [rules, setRules] = useState([]);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const [form, setForm] = useState({
    source_folio_id: "",
    dest_folio_id: "",
    charge_codes: "",
    note: "",
  });

  const load = async () => {
    setLoading(true);
    try {
      const { data } = await api.get("/folio-routing");
      setRules(data || []);
      setErr("");
    } catch (e) {
      setErr(errorMessage(e?.response?.data?.detail || "Yüklenemedi"));
    } finally {
      setLoading(false);
    }
  };
  useEffect(() => { load(); }, []);

  const submit = async (e) => {
    e.preventDefault();
    try {
      await api.post("/folio-routing", {
        source_folio_id: form.source_folio_id.trim(),
        dest_folio_id: form.dest_folio_id.trim(),
        charge_codes: form.charge_codes
          .split(",").map(s => s.trim()).filter(Boolean),
        note: form.note || null,
      });
      setForm({ source_folio_id: "", dest_folio_id: "", charge_codes: "", note: "" });
      load();
    } catch (e) {
      setErr(errorMessage(e?.response?.data?.detail || "Kayıt başarısız"));
    }
  };

  const remove = async (id) => {
    if (!await confirmDialog({ message: "Bu yönlendirme kuralı silinsin mi?", variant: 'danger' })) return;
    await api.delete(`/folio-routing/${id}`);
    load();
  };

  const apply = async (folio_id) => {
    try {
      const { data } = await api.post(`/folio-routing/apply/${folio_id}`);
      await alertDialog({ message: `Uygulandı: ${data.moved} ücret taşındı (${data.rules} kural)` });
    } catch (e) {
      await alertDialog({ message: errorMessage(e?.response?.data?.detail || "Uygulanamadı") });
    }
  };

  const fields = [
    { name: "source_folio_id", label: "Kaynak folyo", placeholder: "Folyo numarası (oda misafiri)", required: true },
    { name: "dest_folio_id", label: "Hedef folyo", placeholder: t('cm.pages_FolioRoutingPage.hedef_folio_id_sirket_master'), required: true },
    { name: "charge_codes", label: t('cm.pages_FolioRoutingPage.ucret_kodlari'), placeholder: t('cm.pages_FolioRoutingPage.ucret_kodlari_virgulle_bos_tum_room_tax_') },
    { name: "note", label: "Not", placeholder: "Not (opsiyonel)" },
  ];

  return (
    <div className="mx-auto max-w-6xl space-y-4 p-4 sm:p-6">
      <PageHeader
        icon={ArrowRightLeft}
        title={t('cm.pages_FolioRoutingPage.folio_yonlendirme_kurallari')}
        subtitle="Aynı rezervasyonun açık folyoları arasında masraf kalemi taşıma"
        className="mb-0"
      />
      <p className="rounded-lg border bg-muted/40 px-4 py-3 text-sm leading-relaxed text-muted-foreground">
        Mevcut ücretleri taşımak için “Uygula” düğmesini kullanın. Gelecek gece/POS ücretleri için otomatik yönlendirme kapsam dışıdır. Kalemin vergi ve muhasebe günü korunur; çakışan kurallar ve faturalı hesaplar engellenir.
      </p>

      <Card>
        <CardHeader className="pb-4">
          <CardTitle className="text-base">{t('cm.pages_FolioRoutingPage.yeni_kural')}</CardTitle>
        </CardHeader>
        <CardContent>
          <form onSubmit={submit} className="space-y-4">
            <div className="grid gap-4 sm:grid-cols-2">
              {fields.map(({ name, label, placeholder, required }) => (
                <div key={name} className="min-w-0 space-y-2">
                  <Label htmlFor={name}>{label}</Label>
                  <Input
                    id={name}
                    value={form[name]}
                    placeholder={placeholder}
                    required={required}
                    onChange={event => setForm({ ...form, [name]: event.target.value })}
                  />
                </div>
              ))}
            </div>
            <div className="flex justify-end">
              <Button type="submit">{t('cm.pages_FolioRoutingPage.kural_ekle')}</Button>
            </div>
          </form>
        </CardContent>
      </Card>

      {err && <p role="alert" className="rounded-lg border border-destructive/30 bg-destructive/5 px-4 py-3 text-sm text-destructive">{err}</p>}
      <Card className="min-w-0">
        <CardHeader className="pb-4">
          <CardTitle className="text-base">Mevcut Kurallar</CardTitle>
        </CardHeader>
        <CardContent>
          {loading ? (
            <p role="status" className="flex items-center gap-2 py-4 text-sm text-muted-foreground">
              <Loader2 aria-hidden="true" className="size-4 animate-spin" />
              {t('cm.pages_FolioRoutingPage.yukleniyor')}
            </p>
          ) : rules.length === 0 ? (
            <p className="rounded-lg border border-dashed px-4 py-6 text-center text-sm text-muted-foreground">
              {t('cm.pages_FolioRoutingPage.henuz_kural_yok')}
            </p>
          ) : (
            <Table aria-label="Mevcut Kurallar" className="min-w-[580px]">
              <TableHeader className="bg-muted/40">
                <TableRow>
                  <TableHead scope="col">Kaynak</TableHead>
                  <TableHead scope="col">Hedef</TableHead>
                  <TableHead scope="col">{t('cm.pages_FolioRoutingPage.ucret_kodlari')}</TableHead>
                  <TableHead scope="col">Not</TableHead>
                  <TableHead scope="col" className="text-right">Aksiyon</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {rules.map(rule => (
                  <TableRow key={rule.id}>
                    <TableCell className="min-w-28 max-w-[17rem] break-all font-mono text-xs">{rule.source_label || rule.source_folio_id}</TableCell>
                    <TableCell className="min-w-28 max-w-[17rem] break-all font-mono text-xs">{rule.dest_label || rule.dest_folio_id}</TableCell>
                    <TableCell>{(rule.charge_codes || []).join(", ") || "TÜM"}</TableCell>
                    <TableCell className="max-w-48 break-words text-muted-foreground">{rule.note || "-"}</TableCell>
                    <TableCell>
                      <div className="flex justify-end gap-2">
                        <Button type="button" variant="outline" size="sm" onClick={() => apply(rule.source_folio_id)}>Uygula</Button>
                        <Button type="button" variant="ghost" size="sm" className="text-destructive hover:text-destructive" onClick={() => remove(rule.id)}>{t('cm.pages_FolioRoutingPage.sil')}</Button>
                      </div>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
