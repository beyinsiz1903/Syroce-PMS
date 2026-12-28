"""Parse bank statements: the provider-independent CSV template or SWIFT MT940.

Turkish banks offer MT940 downloads in their corporate internet banking, so a
hotel can import the bank's own file without retyping it into the template.
"""

import csv
import re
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


_MT940_TAG = re.compile(r"^:(\d{2}[A-Z]?):", re.MULTILINE)
_MT940_61 = re.compile(
    r"(?P<value>\d{6})(?P<entry>\d{4})?(?P<mark>RC|RD|C|D)(?P<funds>[A-Z])?(?P<amount>\d{1,12},\d{0,2})"
    r"(?P<type>[A-Z][A-Z0-9]{3})(?P<customer>[^/\n]{0,16})(?://(?P<bank>[^\n]{1,16}))?(?:\n(?P<details>.{0,34}))?",
    re.DOTALL,
)
_MT940_BALANCE = re.compile(r"(?P<mark>[CD])(?P<date>\d{6})(?P<currency>[A-Z]{3})(?P<amount>\d{1,12},\d{0,2})")


def is_mt940(content):
    return bool(re.search(r"^:20:", content, re.MULTILINE) and re.search(r"^:61:", content, re.MULTILINE))


def _mt940_amount(text):
    whole, _, cents = text.partition(",")
    return amount_minor(f"{int(whole)}.{(cents or '0')[:2]}")


def _mt940_date(yymmdd):
    return date(2000 + int(yymmdd[:2]), int(yymmdd[2:4]), int(yymmdd[4:6])).isoformat()


def _mt940_fields(block):
    fields = []
    matches = list(_MT940_TAG.finditer(block))
    for pos, match in enumerate(matches):
        end = matches[pos + 1].start() if pos + 1 < len(matches) else len(block)
        fields.append((match.group(1), block[match.end():end].strip("\r\n")))
    return fields


def _mt940_text(value):
    text = re.sub(r"\?\d{2}", " ", value.replace("\r", "").replace("\n", " "))
    text = re.sub(r"-}\s*$", "", text)
    return normalize("NFC", " ".join(text.split()))[:400]


def parse_mt940(content, currency):
    """SWIFT MT940 customer statement: :20:, :25:, :28C:, :60F/M:, :61:, :86:, :62F/M:.

    Each statement's opening balance plus its entries must equal its closing
    balance, so a truncated or edited file is refused instead of half-imported.
    """
    starts = [m.start() for m in re.finditer(r"^:20:", content, re.MULTILINE)]
    rows = {}
    for number, start in enumerate(starts):
        block = content[start:starts[number + 1] if number + 1 < len(starts) else len(content)]
        fields = _mt940_fields(block)
        statement_ref = next((v for t, v in fields if t == "20"), "").strip()
        sequence = next((v for t, v in fields if t == "28C"), "").strip()
        opening = closing = None
        total = 0
        current = None
        for tag, value in fields:
            if tag in {"60F", "60M", "62F", "62M"}:
                balance = _MT940_BALANCE.match(value.strip())
                if not balance:
                    raise BankStatementError(f"MT940 :{tag}: bakiye alanı okunamadı.")
                if balance["currency"] != currency:
                    raise BankStatementError("MT940 ekstresinin para birimi seçilen banka hesabıyla aynı olmalıdır.")
                signed = _mt940_amount(balance["amount"]) * (-1 if balance["mark"] == "D" else 1)
                if tag.startswith("60"):
                    opening = signed
                else:
                    closing = signed
            elif tag == "61":
                entry = _MT940_61.match(value.replace("\r", ""))
                if not entry:
                    raise BankStatementError("MT940 :61: hareket satırı okunamadı.")
                units = _mt940_amount(entry["amount"])
                if units == 0:
                    raise BankStatementError("MT940 hareket tutarı sıfır olamaz.")
                signed = units if entry["mark"] in {"C", "RD"} else -units
                total += signed
                if len(rows) >= MAX_STATEMENT_ROWS:
                    raise BankStatementError(f"Bir ekstrede en fazla {MAX_STATEMENT_ROWS} satır olabilir.")
                bank_ref = (entry["bank"] or "").strip()
                customer_ref = (entry["customer"] or "").strip()
                reference = next((r for r in (bank_ref, customer_ref) if r and r.upper() != "NONREF"), "")
                if not reference or reference in rows:
                    reference = f"{statement_ref or 'MT940'}/{sequence or number + 1}/{len(rows) + 1}"
                current = {"reference": normalize("NFC", reference)[:120], "date": _mt940_date(entry["value"]),
                           "currency": currency, "amount_minor": signed,
                           "description": _mt940_text(entry["details"] or "")}
                rows[current["reference"]] = current
            elif tag == "86" and current is not None:
                extra = _mt940_text(value)
                current["description"] = " ".join(p for p in (current["description"], extra) if p)[:400]
                current = None
        if opening is not None and closing is not None and opening + total != closing:
            raise BankStatementError("MT940 açılış bakiyesi ile hareketlerin toplamı kapanış bakiyesini tutmuyor; dosya eksik olabilir.")
    if not rows:
        raise BankStatementError("Ekstre dosyasında banka hareketi bulunamadı.")
    return list(rows.values())


def parse_bank_statement(raw, currency):
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        # Bank MT940 exports are often in the Turkish code page, not UTF-8.
        try:
            content = raw.decode("cp1254") if b":61:" in raw else None
        except UnicodeDecodeError:
            content = None
        if content is None:
            raise BankStatementError("Ekstre dosyası UTF-8 kodlamalı olmalıdır.") from exc
    if "\x00" in content:
        raise BankStatementError("Ekstre dosyasında geçersiz karakter var.")
    if is_mt940(content):
        return parse_mt940(content.replace("\r\n", "\n"), currency)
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
