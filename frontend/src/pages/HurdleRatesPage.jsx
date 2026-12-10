import { useEffect, useState, useCallback } from "react";
import api from "@/api/axios";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Badge } from "@/components/ui/badge";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from "@/components/ui/table";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog";
import { useToast } from "@/hooks/use-toast";
import { Gauge, Plus, RefreshCw, Trash2, Loader2, CheckCircle2, XCircle, Search } from "lucide-react";
import { useTranslation } from "react-i18next";

export default function HurdleRatesPage() {
  const { t } = useTranslation(undefined, { keyPrefix: "cm.pages_HurdleRatesPage" });
  const { toast } = useToast();
  const [tab, setTab] = useState("list");
  const [list, setList] = useState([]);
  const [loading, setLoading] = useState(false);

  const [form, setForm] = useState({
    name: "", date_from: "", date_to: "",
    room_type: "", channel: "", min_rate: "", currency: "TRY", note: "",
  });
  const [submitting, setSubmitting] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState(null);

  const [check, setCheck] = useState({
    date: "", proposed_rate: "", room_type: "", channel: "",
  });
  const [checking, setChecking] = useState(false);
  const [checkResult, setCheckResult] = useState(null);

  const handleErr = useCallback((title, e) => {
    toast({
      title,
      description: e?.response?.data?.detail || e.message,
      variant: "destructive",
    });
  }, [toast]);

  const loadList = useCallback(async () => {
    setLoading(true);
    try {
      const r = await api.get("/hurdle-rates/");
      setList(r.data || []);
    } catch (e) { handleErr(t("load_error"), e); }
    finally { setLoading(false); }
  }, [handleErr, t]);

  useEffect(() => { loadList(); }, [loadList]);

  const addHurdle = async (e) => {
    e.preventDefault();
    setSubmitting(true);
    try {
      await api.post("/hurdle-rates/", {
        ...form,
        min_rate: Number(form.min_rate) || 0,
        room_type: form.room_type || null,
        channel: form.channel || null,
        note: form.note || null,
      });
      toast({ title: t("created") });
      setForm({
        name: "", date_from: "", date_to: "",
        room_type: "", channel: "", min_rate: "", currency: "TRY", note: "",
      });
      loadList();
    } catch (e) { handleErr(t("create_error"), e); }
    finally { setSubmitting(false); }
  };

  const confirmDelete = async () => {
    if (!deleteTarget) return;
    try {
      await api.delete(`/hurdle-rates/${deleteTarget.id}`);
      toast({ title: t("deactivated") });
      setDeleteTarget(null);
      loadList();
    } catch (e) { handleErr(t("deactivate_error"), e); }
  };

  const runCheck = async (e) => {
    e.preventDefault();
    if (!check.date || !check.proposed_rate) return;
    setChecking(true);
    setCheckResult(null);
    try {
      const r = await api.get("/hurdle-rates/check", {
        params: {
          date: check.date,
          proposed_rate: Number(check.proposed_rate),
          room_type: check.room_type || undefined,
          channel: check.channel || undefined,
        },
      });
      setCheckResult(r.data);
    } catch (e) { handleErr(t("check_error"), e); }
    finally { setChecking(false); }
  };

  return (
    <div className="mx-auto max-w-7xl space-y-4 p-4 sm:p-6">
      <PageHeader
        icon={Gauge}
        title={t("title")}
        subtitle={t("tarih_oda_kanal_bazli_minimum_kabul_edil")}
        className="mb-0"
        actions={
          <Button variant="outline" size="sm" onClick={loadList} disabled={loading}>
            <RefreshCw className={`mr-2 h-4 w-4 ${loading ? "animate-spin" : ""}`} /> {t("yenile")}
          </Button>
        }
      />

      <Tabs value={tab} onValueChange={setTab}>
        <TabsList>
          <TabsTrigger value="list" data-testid="tab-hurdles-list">{t("tanimlar")}</TabsTrigger>
          <TabsTrigger value="check" data-testid="tab-hurdles-check">{t("oran_kontrolu")}</TabsTrigger>
        </TabsList>

        <TabsContent value="list">
          <Card>
            <CardHeader>
              <CardTitle>{t("hurdle_tanimlari")}</CardTitle>
              <CardDescription>
                {t("bos_room_type_channel_tum_anlamina_gelir")}
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              <form onSubmit={addHurdle} className="grid grid-cols-1 gap-x-3 gap-y-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 items-end">
                <div className="sm:col-span-2">
                  <Label htmlFor="hurdle-name">{t("name")}</Label>
                  <Input id="hurdle-name"
                    value={form.name}
                    onChange={(e) => setForm({ ...form, name: e.target.value })}
                    placeholder={t("hafta_sonu_min")} required
                    data-testid="input-hurdle-name"
                  />
                </div>
                <div>
                  <Label htmlFor="hurdle-from">{t("baslangic")}</Label>
                  <Input id="hurdle-from" type="date" value={form.date_from}
                    onChange={(e) => setForm({ ...form, date_from: e.target.value })}
                    required data-testid="input-hurdle-from" />
                </div>
                <div>
                  <Label htmlFor="hurdle-to">{t("bitis")}</Label>
                  <Input id="hurdle-to" type="date" value={form.date_to}
                    onChange={(e) => setForm({ ...form, date_to: e.target.value })}
                    required data-testid="input-hurdle-to" />
                </div>
                <div>
                  <Label htmlFor="hurdle-minimum">{t("minimum_price")}</Label>
                  <Input id="hurdle-minimum" type="number" step="0.01" min="0"
                    value={form.min_rate}
                    onChange={(e) => setForm({ ...form, min_rate: e.target.value })}
                    required data-testid="input-hurdle-min" />
                </div>
                <div>
                  <Label htmlFor="hurdle-currency">{t("currency")}</Label>
                  <Input id="hurdle-currency" value={form.currency} maxLength={3}
                    onChange={(e) => setForm({ ...form, currency: e.target.value.toUpperCase() })} />
                </div>
                <div>
                  <Label htmlFor="hurdle-room-type">{t("oda_tipi_bos_tum")}</Label>
                  <Input id="hurdle-room-type" value={form.room_type}
                    onChange={(e) => setForm({ ...form, room_type: e.target.value })}
                    placeholder="standard" />
                </div>
                <div>
                  <Label htmlFor="hurdle-channel">{t("kanal_bos_tum")}</Label>
                  <Input id="hurdle-channel" value={form.channel}
                    onChange={(e) => setForm({ ...form, channel: e.target.value })}
                    placeholder="Booking.com" />
                </div>
                <div className="sm:col-span-2 xl:col-span-3">
                  <Label htmlFor="hurdle-note">{t("note")}</Label>
                  <Input id="hurdle-note" value={form.note}
                    onChange={(e) => setForm({ ...form, note: e.target.value })} />
                </div>
                <Button type="submit" disabled={submitting} data-testid="button-hurdle-add">
                  {submitting ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : <Plus className="h-4 w-4 mr-1" />}
                  {t("ekle")}
                </Button>
              </form>

              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>{t("name")}</TableHead>
                    <TableHead>{t("tarih_araligi")}</TableHead>
                    <TableHead>{t("oda_tipi")}</TableHead>
                    <TableHead>{t("channel")}</TableHead>
                    <TableHead className="text-right">{t("minimum_price")}</TableHead>
                    <TableHead className="w-[60px]" />
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {list.length === 0 ? (
                    <TableRow>
                      <TableCell colSpan={6} className="text-center text-muted-foreground py-6">
                        {t("henuz_hurdle_tanimi_yok")}
                      </TableCell>
                    </TableRow>
                  ) : list.map((h) => (
                    <TableRow key={h.id}>
                      <TableCell className="font-medium">{h.name}</TableCell>
                      <TableCell className="text-xs">{h.date_from} → {h.date_to}</TableCell>
                      <TableCell>{h.room_type ? <Badge variant="secondary">{h.room_type}</Badge> : <span className="text-muted-foreground text-xs">{t("tum")}</span>}</TableCell>
                      <TableCell>{h.channel ? <Badge variant="secondary">{h.channel}</Badge> : <span className="text-muted-foreground text-xs">{t("tum_37971")}</span>}</TableCell>
                      <TableCell className="text-right font-mono">{Number(h.min_rate).toFixed(2)} {h.currency}</TableCell>
                      <TableCell>
                        <Button size="sm" variant="ghost" aria-label={t("deactivate")} onClick={() => setDeleteTarget({ id: h.id, name: h.name })}>
                          <Trash2 className="h-3 w-3" />
                        </Button>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="check">
          <Card>
            <CardHeader>
              <CardTitle>{t("oran_kontrolu_1ac6f")}</CardTitle>
              <CardDescription>
                {t("bir_teklif_fiyatin_hurdle_a_uyup_uymadig")}
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-4">
              <form onSubmit={runCheck} className="grid grid-cols-1 gap-x-3 gap-y-4 sm:grid-cols-2 lg:grid-cols-5 items-end">
                <div>
                  <Label htmlFor="hurdle-check-date">{t("tarih")}</Label>
                  <Input id="hurdle-check-date" type="date" value={check.date}
                    onChange={(e) => setCheck({ ...check, date: e.target.value })}
                    required data-testid="input-check-date" />
                </div>
                <div>
                  <Label htmlFor="hurdle-check-price">{t("proposed_price")}</Label>
                  <Input id="hurdle-check-price" type="number" step="0.01" min="0"
                    value={check.proposed_rate}
                    onChange={(e) => setCheck({ ...check, proposed_rate: e.target.value })}
                    required data-testid="input-check-rate" />
                </div>
                <div>
                  <Label htmlFor="hurdle-check-room-type">{t("oda_tipi_adb74")}</Label>
                  <Input id="hurdle-check-room-type" value={check.room_type}
                    onChange={(e) => setCheck({ ...check, room_type: e.target.value })}
                    placeholder={t("optional")} />
                </div>
                <div>
                  <Label htmlFor="hurdle-check-channel">{t("channel")}</Label>
                  <Input id="hurdle-check-channel" value={check.channel}
                    onChange={(e) => setCheck({ ...check, channel: e.target.value })}
                    placeholder={t("optional")} />
                </div>
                <Button type="submit" disabled={checking} data-testid="button-check">
                  {checking ? <Loader2 className="h-4 w-4 mr-1 animate-spin" /> : <Search className="h-4 w-4 mr-1" />}
                  {t("check_price")}
                </Button>
              </form>

              {checkResult && (
                <Card className={checkResult.allowed ? "border-green-300 bg-green-50/40" : "border-red-300 bg-red-50/40"}>
                  <CardContent className="pt-6 space-y-2">
                    <div className="flex items-center gap-2 text-lg font-semibold">
                      {checkResult.allowed
                        ? <><CheckCircle2 className="h-6 w-6 text-green-600" /> {t(checkResult.applied_hurdle ? "meets_minimum" : "no_matching_rule")}</>
                        : <><XCircle className="h-6 w-6 text-red-600" /> {t("below_minimum")}</>}
                    </div>
                    {checkResult.applied_hurdle && (
                      <div className="text-xs text-muted-foreground border-t pt-2">
                        <strong>{checkResult.applied_hurdle.name}</strong>
                        {" · "}{t("minimum_price")}{" "}
                        {checkResult.applied_hurdle.min_rate} {checkResult.applied_hurdle.currency}
                      </div>
                    )}
                  </CardContent>
                </Card>
              )}
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>

      <Dialog open={!!deleteTarget} onOpenChange={(o) => !o && setDeleteTarget(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t("deactivate")}</DialogTitle>
            <DialogDescription>{t("deactivate_confirmation", { name: deleteTarget?.name })}</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDeleteTarget(null)}>{t("vazgec")}</Button>
            <Button variant="destructive" onClick={confirmDelete} data-testid="button-hurdle-confirm-delete">{t("deactivate")}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
