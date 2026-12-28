"""SWIFT MT940 statements go through the same import as the CSV template."""

import pytest

from shared_kernel.bank_statement import BankStatementError, parse_bank_statement

MT940 = """{1:F01BANKTRISAXXX0000000000}{2:O940}{4:
:20:STMT20261228
:25:TR330006100519786457841326
:28C:00241/001
:60F:C261227TRY10000,00
:61:2612281228C2500,00NTRFREZ-4471//BNK000123
Havale
:86:?20Rezervasyon 4471 on odeme?32Ayse Yilmaz
:61:261228D150,50NCHGNONREF
:86:EFT ucreti
:61:261228RD40,00NMSCNONREF
:62F:C261228TRY12389,50
-}"""


def test_mt940_rows_signs_and_references():
    rows = parse_bank_statement(MT940.encode(), "TRY")
    assert [r["amount_minor"] for r in rows] == [250000, -15050, 4000]
    assert rows[0]["reference"] == "BNK000123"
    assert rows[0]["date"] == "2026-12-28"
    assert "Rezervasyon 4471 on odeme" in rows[0]["description"]
    assert rows[1]["reference"] == "STMT20261228/00241/001/2"
    assert rows[1]["description"] == "EFT ucreti"


def test_mt940_refuses_when_balances_do_not_add_up():
    broken = MT940.replace(":62F:C261228TRY12389,50", ":62F:C261228TRY12000,00")
    with pytest.raises(BankStatementError, match="kapanış"):
        parse_bank_statement(broken.encode(), "TRY")


def test_mt940_currency_must_match_account():
    with pytest.raises(BankStatementError, match="para birimi"):
        parse_bank_statement(MT940.encode(), "EUR")


def test_mt940_in_turkish_code_page():
    text = MT940.replace("EFT ucreti", "EFT ücreti ğş")
    rows = parse_bank_statement(text.encode("cp1254"), "TRY")
    assert rows[1]["description"] == "EFT ücreti ğş"


def test_csv_template_still_works():
    csv_text = "referans;tarih;tutar;para_birimi;aciklama\nR1;28.12.2026;100,25;TRY;Test\n"
    rows = parse_bank_statement(csv_text.encode(), "TRY")
    assert rows == [{"reference": "R1", "date": "2026-12-28", "currency": "TRY", "amount_minor": 10025, "description": "Test"}]
