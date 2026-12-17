"""Read-only report centre projections and snapshot-matched downloads."""

import asyncio
import hashlib
import json
from datetime import date
from io import BytesIO
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from core.security import get_current_user
from core.tenant_currency import get_tenant_currency
from core.tenant_db import get_system_db
from models.schemas import User
from modules.pms_core.report_close_snapshots import booking_pace, subledger_history
from modules.pms_core.report_controls import closing_ledger, control_exceptions, fund_movements, tax_detail, totals_of
from modules.pms_core.report_portfolio import channel_margin, closing_packet, group_events, management_results, open_day, operations_productivity
from modules.pms_core.role_permission_service import require_op

sub_router = APIRouter()

COLUMNS = {
    "day": "İş günü / hareket tarihi", "source_id": "Kaynak kayıt", "booking_id": "Rezervasyon",
    "folio_id": "Folyo", "source": "Kaynak", "source_ref": "Kaynak referansı", "action": "İşlem",
    "reason": "Gerekçe", "actor": "İşlemi yapan", "approver": "Onaylayan", "status": "Kontrol sonucu",
    "category": "Kategori", "department": "Departman", "service_date": "Hizmet tarihi",
    "posting_date": "Kayıt tarihi", "tax_rate": "Kayıtlı vergi oranı", "tax_basis": "Vergi dahil/hariç",
    "fund_type": "Fon türü", "fund_id": "Fon kaydı", "method": "Ödeme yöntemi",
    "amount": "Tutar", "subtotal": "İndirim öncesi", "discount": "İndirim", "net": "Matrah",
    "vat": "KDV", "city_tax": "Konaklama vergisi", "other_tax": "Diğer vergi",
    "account": "Hesap kodu", "label": "Açıklama", "opening": "Açılış", "closing": "Kapanış",
    "debit": "Borç", "credit": "Alacak", "late_posting": "Önceki güne sonradan işlenen",
    "count": "Adet", "original_amount": "Özgün tutar", "original_currency": "Özgün para birimi",
    "rate": "Uygulanan kur", "rate_date": "Kur tarihi", "rate_source": "Kur dayanağı",
    "as_of": "Ölçüm günü", "booked": "Rezervasyonlu oda", "block_rooms": "Blok oda",
    "otb": "Taahhütlü oda", "available": "Satılabilir oda kapasitesi",
    "remaining_rooms": "Kalan satılabilir oda", "overbooked_rooms": "Kapasite aşımı",
    "pickup_1": "1 günlük değişim", "pickup_3": "3 günlük değişim",
    "pickup_7": "7 günlük değişim", "pickup_30": "30 günlük değişim",
    "prior_year_otb": "Geçen yıl aynı rezervasyon sırası",
    "channel": "Kanal", "agency": "Acente", "fee": "Onaylı komisyon",
    "platform_fee": "Onaylı platform bedeli", "estimated_fee": "Tahmini komisyon",
    "net_estimate": "Tahmini net", "original_fee": "Özgün komisyon",
    "original_platform_fee": "Özgün platform bedeli", "original_cost": "Özgün maliyet",
    "period_start": "Dönem başlangıcı", "prior_year": "Geçen yıl gerçekleşen",
    "forecast": "Öngörülen oda tutarı", "budget": "Kayıtlı gelir bütçesi",
    "budgeted_actual": "Bütçe kapsamındaki gelir", "variance": "Aynı kategorilerde bütçe farkı",
    "event_quote": "Teklif neti", "event_cost": "Kayıtlı maliyet", "event_contribution": "Operasyon katkısı",
    "minutes": "Dakika / ortalama dakika", "timed_count": "Süresi ölçülen",
    "room": "Oda", "physical_rooms": "Fiziksel oda", "out_of_order": "Satışa kapalı oda",
    "completed_at": "Tamamlanma zamanı", "archive": "Defter arşivi doğrulandı",
    "inventory_archive": "Envanter arşivi", "pace_archive": "Rezervasyon temposu arşivi",
    "added_bookings": "Geceden önce eklenen", "removed_bookings": "Geceden önce çıkan",
    "lead_days": "Rezervasyon ön süresi (gün)", "cancelled_count": "İptal adedi", "cutoff": "Blok kesim tarihi",
    "period_end": "Bitiş tarihi", "allow_sell": "Satışa açık", "gl_amount": "Mühürlü muhasebe geliri",
    "gl_status": "Muhasebe aktarımı", "gl_id": "Muhasebe fişi",
    "old_price": "Özgün eski fiyat", "new_price": "Özgün yeni fiyat", "rate_evidence": "Kur kaydı",
}

REFERENCE = ("source_id", "booking_id", "folio_id", "gl_id")
FX = ("original_amount", "original_currency", "rate", "rate_date", "rate_source", "rate_evidence")
TAX = ("subtotal", "discount", "net", "vat", "city_tax", "other_tax", "amount")
FX_DETAILS = {*FX, "original_fee", "original_platform_fee", "original_cost", "old_price", "new_price"}
MONEY_COLUMNS = {*TAX, "opening", "closing", "debit", "credit", "fee", "platform_fee", "estimated_fee",
    "net_estimate", "prior_year", "forecast", "budget", "budgeted_actual", "variance", "event_quote", "event_cost", "event_contribution", "gl_amount"}
REPORTS = {
    "closing_ledger": ("Tarihsel Muhasebe Kontrol Defteri", closing_ledger,
        ("day", "account", "label", "debit", "credit", "source", "source_id", "source_ref", "posting_date", "late_posting"),
        "Kapanış anlarında kayıtta olan mühürlü alacak ve güvence hesapları. Borç/alacak işaretleri genel muhasebe esasına göre gösterilir."),
    "fund_movements": ("Avans ve Güvence Hareketleri", fund_movements,
        ("day", "fund_type", "action", "amount", "method", "fund_id", *REFERENCE, *FX),
        "Avans ve güvence ayrı kaynaklardır. Güvence mahsubu iade veya yeni tahsilat oluşturmaz."),
    "control_exceptions": ("İkram, İndirim, İptal ve İade", control_exceptions,
        ("day", "action", "source", "category", *TAX, "reason", "actor", "approver", "status", *REFERENCE, *FX, "old_price", "new_price"),
        "İptal edilen kaydın özgün tutarı ile işlenmiş finansal etki ayrı sütunlardadır. Bir hareket tahsilat ve gelir raporlarında farklı roller üstlenebilir."),
    "tax_detail": ("Vergi ve Matrah Mutabakatı", tax_detail,
        ("day", "service_date", "posting_date", "department", "category", "label", "action", "source", *TAX, "tax_rate", "tax_basis", "status", *REFERENCE, *FX),
        "Folyodaki, ek harcamadaki ve POS’taki işlenmiş matrah ve vergiler. Eksik dayanaklı tutarlar boş gösterilir."),
    "subledger_history": ("Tarihsel Folyo, Cari ve Fon Bakiyeleri", subledger_history,
        ("fund_type", "source_id", "opening", "amount", "closing", "original_currency"),
        "Muhasebe kontrol hesaplarının dayanağı olan iki iş günü kapanışındaki kaynak bakiyeleri."),
    "booking_pace": ("Rezervasyon Durumu, Pickup ve Pace", booking_pace,
        ("day", "as_of", "booked", "block_rooms", "otb", "available", "remaining_rooms", "overbooked_rooms",
         "pickup_1", "pickup_3", "pickup_7", "pickup_30", "added_bookings", "removed_bookings", "prior_year_otb"),
        "Kapanışta saklanan rezervasyon ve blok durumu. Kalan oda, satılabilir kapasiteden taahhütler düşülerek hesaplanır. Pickup, iki arşiv gözlemi arasındaki değişimdir."),
    "channel_margin": ("Kanal ve Acente Net Geliri", channel_margin,
        ("day", "action", "channel", "agency", "amount", "estimated_fee", "net_estimate", "fee", "platform_fee", "net", "lead_days", "status",
         *REFERENCE, *FX, "original_fee", "original_platform_fee"),
        "İşlenmiş oda geliri, tahmini komisyon ve iki tarafın onayladığı ekstre satırları kendi tarih esaslarıyla okunur."),
    "management_results": ("Yönetim Gelir ve Bütçe Karşılaştırması", management_results,
        ("day", "source", "department", "category", "amount", "forecast", "status", *REFERENCE, *FX),
        "Vergi hariç işlenmiş gelir. Bütçe farkı, her ay yalnızca o ay bütçelenen gelir kategorilerinden hesaplanır."),
    "group_events": ("Grup Blok ve MICE Gerçekleşenleri", group_events,
        ("day", "source", "source_id", "status", "block_rooms", "booked", "available", "cutoff", "amount", "event_quote",
         "event_cost", "event_contribution", "source_ref", "original_currency", "original_amount", "original_cost"),
        "Gece bazında grup blok kullanımı. Etkinlikte teklif, işlenmiş gelir ve kaydedilmiş maliyet gösterilir."),
    "operations_productivity": ("Operasyon Verimliliği ve Satışa Kapalı Odalar", operations_productivity,
        ("day", "source", "category", "actor", "room", "source_id", "minutes", "physical_rooms", "available", "out_of_order", "status", "reason", "period_end", "allow_sell"),
        "Tamamlanan kat hizmetleri ve bakım işleri ile iş günü başına oda envanteri."),
    "closing_packet": ("Gün Sonu Kanıt Paketi", closing_packet,
        ("day", "status", "source_id", "completed_at", "count", "gl_status", "source_ref", "archive", "inventory_archive", "pace_archive"),
        "Gerçek kapanışın işlem sayısı, muhasebe fişi ve kullanılabilir rapor arşivleri."),

}
REPORT_COLUMN_LABELS = {"group_events": {"available": "Kalan blok odası"}}


def make_payload(key, first, last, currency, rows, totals, issues, *, department=None, departments=()):
    title, _, fields, description = REPORTS[key]
    rows = sorted(rows, key=lambda row: (str(row.get("day") or ""), str(row.get("source_id") or ""),
                                        str(row.get("action") or ""), str(row.get("account") or ""),
                                        json.dumps(row, sort_keys=True, ensure_ascii=False)))
    totals_fields = list(dict.fromkeys(field for row in totals for field in row))
    column_labels = REPORT_COLUMN_LABELS.get(key, {})
    payload = {
        "key": key, "title": title, "description": description, "start": str(first), "end": str(last),
        "currency": currency, "rows": rows, "totals": totals, "issues": sorted(set(issues)),
        "department": department, "departments": list(departments),
        "columns": [{"key": field, "label": column_labels.get(field, COLUMNS[field]),
                     "detail": field in FX_DETAILS, "money": field in MONEY_COLUMNS} for field in fields],
        "totals_columns": [{"key": field, "label": COLUMNS[field], "money": field in MONEY_COLUMNS} for field in totals_fields],
    }
    payload["snapshot"] = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return payload


def export_xlsx(payload):
    from openpyxl import Workbook

    book = Workbook(write_only=True)
    summary = book.create_sheet("Özet")
    for row in _metadata(payload):
        summary.append(row)
    summary.append([])
    _xlsx_table(summary, payload["totals_columns"], payload["totals"])
    detail = book.create_sheet("Kaynak hareketleri")
    _xlsx_table(detail, payload["columns"], payload["rows"])
    output = BytesIO()
    book.save(output)
    return output.getvalue()


def _xlsx_table(sheet, columns, rows):
    from openpyxl.cell import WriteOnlyCell

    sheet.append([column["label"] for column in columns])
    for row in rows:
        cells = []
        for column in columns:
            value = row.get(column["key"])
            cell = WriteOnlyCell(sheet, value=value)
            if isinstance(value, str):
                cell.data_type = "s"  # Source text stays text, including '=…'.
            elif type(value) is float:
                cell.number_format = "0.00"
            cells.append(cell)
        sheet.append(cells)


def _metadata(payload):
    return [
        [payload["title"]], ["Dönem", payload["start"], payload["end"]],
        ["Para birimi", payload["currency"]], ["Veri kimliği", payload["snapshot"]],
        *([["Departman", payload["department"]]] if payload["department"] else []),
        [payload["description"]], *[[issue] for issue in payload["issues"]],
    ]


def export_pdf(payload):
    from xml.sax.saxutils import escape

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer

    from core.accounting.report_pdf import money_text, report_fonts

    regular, bold = report_fonts()
    output = BytesIO()
    doc = SimpleDocTemplate(output, pagesize=landscape(A4), leftMargin=30, rightMargin=30)
    style = ParagraphStyle("report-cell", fontName=regular, fontSize=8, leading=11, splitLongWords=True)
    heading = ParagraphStyle("report-heading", parent=style, fontName=bold)
    title = ParagraphStyle("report-title", parent=heading, fontSize=14, leading=18)
    width = doc.width - 12

    def paragraph(value, cell_style):
        if type(value) is bool:
            value = "Evet" if value else "Hayır"
        safe = escape(str(value) if value is not None else "—").replace("\n", "<br/>")
        return Paragraph(safe, cell_style)

    def table(columns, rows):
        cells = [[paragraph(column["label"], heading) for column in columns]]
        for row in rows:
            cells.append([paragraph(money_text(row.get(col["key"])) if col.get("money")
                else row.get(col["key"]), style) for col in columns])
        result = LongTable(cells, colWidths=[width / len(columns)] * len(columns),
            repeatRows=1, splitInRow=1, hAlign="LEFT")
        result.setStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e2e8f0")),
            ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#cbd5e1")), ("VALIGN", (0, 0), (-1, -1), "TOP")])
        return result

    story = [paragraph(payload["title"], title), Spacer(1, 8)]
    story.extend(paragraph(" · ".join(map(str, row)), style) for row in _metadata(payload)[1:])
    story.append(Spacer(1, 10))
    if payload["totals_columns"]:
        story.extend([table(payload["totals_columns"], payload["totals"]), Spacer(1, 10)])
    # Row numbers tie the sections of wide reports together across pages.
    columns = payload["columns"]
    indexed = [{"row_number": index, **row} for index, row in enumerate(payload["rows"], 1)]
    for index in range(0, len(columns), 7):
        story.extend([table([{"key": "row_number", "label": "Satır"}, *columns[index:index + 7]], indexed), Spacer(1, 10)])
    doc.build(story)
    return output.getvalue()


@sub_router.get("/reports/control")
async def control_catalogue(user: User = Depends(get_current_user), _perm=Depends(require_op("view_finance_reports"))):
    day = await open_day(get_system_db(), user.tenant_id)
    return {"business_date": day.isoformat() if day else None,
        "reports": [{"key": key, "title": spec[0]} for key, spec in REPORTS.items()]}


@sub_router.get("/reports/control/{key}")
async def get_control_report(
    key: str, start: date, end: date, output: Literal["json", "xlsx", "pdf"] = "json",
    snapshot: str | None = Query(None, max_length=64),
    department: str | None = Query(None, max_length=50),
    workspace: str | None = Query(None, max_length=200),
    user: User = Depends(get_current_user), _perm=Depends(require_op("view_finance_reports")),
):
    if workspace and workspace != user.tenant_id:
        raise HTTPException(409, "Bu bağlantı başka bir tesise ait. Raporu ilgili tesisin çalışma alanında açın.")
    if key not in REPORTS:
        raise HTTPException(404, "Rapor bulunamadı.")
    if start > end or (end - start).days > 365 or start.year < 1900 or end.year > 2199:
        raise HTTPException(422, "Geçerli ve en fazla 366 günlük bir dönem seçin.")
    database = get_system_db()
    native, _ = await get_tenant_currency(user.tenant_id)
    currency = "TRY" if key == "closing_ledger" else native
    rows, totals, issues = await REPORTS[key][1](database, user.tenant_id, start, end, native)
    departments = sorted({row["department"] for row in rows if row.get("department")})
    if department:
        if key != "tax_detail":
            raise HTTPException(422, "Bu raporda departman filtresi yok.")
        rows = [row for row in rows if row.get("department") == department]
        totals = [{"label": department, **totals_of(rows, TAX)}] if rows else []
        if not rows:
            issues = []
    payload = make_payload(key, start, end, currency, rows, totals, issues, department=department, departments=departments)
    if output == "json":
        return payload
    if snapshot != payload["snapshot"]:
        raise HTTPException(409, "Kaynak kayıtlar değişti. Raporu yenileyip yeniden indirin.")
    content = await asyncio.to_thread(export_xlsx if output == "xlsx" else export_pdf, payload)
    media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" if output == "xlsx" else "application/pdf"
    return Response(content, media_type=media, headers={"Content-Disposition": f'attachment; filename="{key}-{start}-{end}.{output}"'})
