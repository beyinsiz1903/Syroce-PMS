"""Standard TDHP accounts and payroll mapping a hotel starts with."""

from __future__ import annotations

DEFAULT_CHART_OF_ACCOUNTS = (
    ("100", "Kasa", "asset"),
    ("102", "Bankalar", "asset"),
    ("108", "Diğer Hazır Değerler (Kredi Kartı)", "asset"),
    ("120", "Alıcılar", "asset"),
    ("136", "Diğer Çeşitli Alacaklar", "asset"),
    ("150", "İlk Madde ve Malzeme", "asset"),
    ("153", "Ticari Mallar", "asset"),
    ("191", "İndirilecek KDV", "asset"),
    ("196", "Personel Avansları", "asset"),
    ("257", "Birikmiş Amortismanlar", "asset", "credit"),
    ("320", "Satıcılar", "liability"),
    ("335", "Personele Borçlar", "liability"),
    ("336", "Diğer Çeşitli Borçlar", "liability"),
    ("360", "Ödenecek Vergi ve Fonlar", "liability"),
    ("361", "Ödenecek Sosyal Güvenlik Kesintileri", "liability"),
    ("391", "Hesaplanan KDV", "liability"),
    ("570", "Geçmiş Yıllar Kârları", "equity"),
    ("580", "Geçmiş Yıllar Zararları", "equity", "debit"),
    ("590", "Dönem Net Kârı", "equity"),
    ("591", "Dönem Net Zararı", "equity", "debit"),
    ("600", "Yurtiçi Satışlar (Oda/F&B Geliri)", "revenue"),
    ("611", "Satış İskontoları", "revenue", "debit"),
    ("646", "Kambiyo Kârları", "revenue"),
    ("656", "Kambiyo Zararları", "expense"),
    ("690", "Dönem Kârı veya Zararı", "equity"),
    ("740", "Hizmet Üretim Maliyeti", "expense"),
    ("770", "Genel Yönetim Giderleri", "expense"),
)

DEFAULT_MONETARY_ACCOUNTS = {"102", "108", "120", "136", "320", "335", "336"}

DEFAULT_PAYROLL_MAPPING = {
    "wage_expense_code": "770",
    "withholding_payable_code": "360",
    "net_payable_code": "335",
    "employer_expense_code": "770",
    "sgk_payable_code": "361",
    "advance_receivable_code": "196",
    "other_deductions_code": "336",
}
