"""Parse the provider-independent bank statement template."""

import csv
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from io import StringIO
from json import dumps
from re import fullmatch
from unicodedata import normalize
from uuid import NAMESPACE_URL, uuid5

MAX_STATEMENT_BYTES = 1_000_000
MAX_STATEMENT_ROWS = 1000
STATEMENT_COLUMNS = ("referans", "tarih", "tutar", "para_birimi", "aciklama")


class BankStatementError(ValueError):
    pass


def amount_minor(value):
    try:
        amount = Decimal(str(value if value is not None else 0))
        units = amount * 100
        if not units.is_finite() or units != units.to_integral_value() or abs(units) > 10**14:
            raise ValueError
        return int(units)
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise BankStatementError("Tutar en fazla iki ondalık basamakla yazılmalıdır.") from exc


def _statement_date(value):
    if fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return date.fromisoformat(value).isoformat()
    if fullmatch(r"\d{2}\.\d{2}\.\d{4}", value):
        return datetime.strptime(value, "%d.%m.%Y").date().isoformat()
    raise ValueError("Tarih YYYY-AA-GG veya GG.AA.YYYY biçiminde olmalıdır.")


def parse_bank_statement(raw, currency):
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise BankStatementError("Ekstre dosyası UTF-8 kodlamalı olmalıdır.") from exc
    if "\x00" in content:
        raise BankStatementError("Ekstre dosyasında geçersiz karakter var.")
    header = content.splitlines()[0] if content.splitlines() else ""
    delimiter = ";" if ";" in header else ","
    reader = csv.reader(StringIO(content, newline=""), delimiter=delimiter, strict=True)
    rows = {}
    try:
        labels = tuple(cell.strip().lower() for cell in next(reader, []))
        if labels != STATEMENT_COLUMNS:
            raise BankStatementError("Sütunlar sırasıyla referans, tarih, tutar, para_birimi ve aciklama olmalıdır.")
        for index, cells in enumerate(reader, 2):
            if index > MAX_STATEMENT_ROWS + 1:
                raise BankStatementError(f"Bir ekstrede en fazla {MAX_STATEMENT_ROWS} satır olabilir.")
            if not cells or not any(cell.strip() for cell in cells):
                continue
            if len(cells) != len(STATEMENT_COLUMNS):
                raise BankStatementError(f"{index}. satırda sütun sayısı geçersiz.")
            reference, raw_date, raw_amount, row_currency, description = (
                normalize("NFC", cell.strip()) for cell in cells
            )
            if not reference or len(reference) > 120 or len(description) > 400:
                raise BankStatementError(f"{index}. satırda referans veya açıklama uzunluğu geçersiz.")
            if row_currency.upper() != currency:
                raise BankStatementError(f"{index}. satırın para birimi seçilen banka hesabıyla aynı olmalıdır.")
            try:
                day = _statement_date(raw_date)
                if not fullmatch(r"[+-]?\d{1,13}(?:[,.]\d{1,2})?", raw_amount):
                    raise ValueError("Tutarı binlik ayırıcı kullanmadan yazın.")
                units = amount_minor(raw_amount.replace(",", "."))
            except ValueError as exc:
                raise BankStatementError(f"{index}. satırda tarih veya tutar geçersiz.") from exc
            if units == 0:
                raise BankStatementError(f"{index}. satırda işlem tutarı sıfır olamaz.")
            row = {"reference": reference, "date": day, "currency": currency,
                   "amount_minor": units, "description": description}
            if reference in rows:
                raise BankStatementError(f"{index}. satırdaki referans dosyada birden fazla kez kullanılmış.")
            rows[reference] = row
    except csv.Error as exc:
        raise BankStatementError(f"{reader.line_num}. satırda CSV biçimi geçersiz.") from exc
    if not rows:
        raise BankStatementError("Ekstre dosyasında banka hareketi bulunamadı.")
    return list(rows.values())


def statement_token(tenant_id, account_id, rows):
    return sha256(dumps([tenant_id, account_id, rows], sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def statement_row_id(tenant_id, account_id, reference):
    return str(uuid5(NAMESPACE_URL, dumps(["bank-statement", tenant_id, account_id, reference], ensure_ascii=False)))
