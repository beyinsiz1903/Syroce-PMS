"""In-process identity document scanning for the PMS API.

The scanner intentionally does not persist document images or extracted raw
text.  It supports hosted vision providers and a local Tesseract fallback so
the PMS can use Quick-ID without running a second public service.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import io
import json
import os
import re
from datetime import datetime
from typing import Any

from PIL import Image, ImageEnhance, ImageFilter, ImageOps

MAX_IMAGE_BYTES = int(os.environ.get("QUICKID_MAX_IMAGE_BYTES", str(8 * 1024 * 1024)))
SCAN_TIMEOUT_SECONDS = float(os.environ.get("QUICKID_SCAN_TIMEOUT_SECONDS", "60"))
MAX_CONCURRENT_SCANS = max(1, int(os.environ.get("QUICKID_MAX_CONCURRENT_SCANS", "2")))

_scan_slots = asyncio.Semaphore(MAX_CONCURRENT_SCANS)

ID_EXTRACTION_PROMPT = """You read identity documents for a hotel PMS.
Extract every visible identity document. Return JSON only, with this shape:
{"document_count":1,"documents":[{"is_valid":true,"document_type":"tc_kimlik|passport|drivers_license|old_nufus_cuzdani|other","first_name":null,"last_name":null,"id_number":null,"birth_date":null,"gender":"M|F|null","nationality":null,"expiry_date":null,"document_number":null,"birth_place":null,"issue_date":null,"mother_name":null,"father_name":null,"address":null,"warnings":[]}]}
Use YYYY-MM-DD dates. Use null for unreadable fields. Do not invent values."""


def _decode_image(value: str) -> tuple[bytes, str]:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Görüntü verisi gerekli")
    encoded = value.strip()
    mime_type = "image/jpeg"
    if encoded.startswith("data:"):
        if "," not in encoded:
            raise ValueError("Geçersiz data URL")
        header, encoded = encoded.split(",", 1)
        mime_type = header[5:].split(";", 1)[0].lower()
    if mime_type not in {"image/jpeg", "image/png", "image/webp"}:
        raise ValueError("Yalnızca JPEG, PNG veya WebP görüntü desteklenir")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Geçersiz base64 görüntü") from exc
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise ValueError(f"Görüntü en fazla {MAX_IMAGE_BYTES // (1024 * 1024)} MB olabilir")
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.verify()
    except Exception as exc:
        raise ValueError("Geçersiz veya bozuk görüntü") from exc
    return data, mime_type


def _parse_json(text: str) -> dict[str, Any]:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.I)
    try:
        result = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("OCR sağlayıcısı geçerli JSON döndürmedi")
        result = json.loads(cleaned[start : end + 1])
    if not isinstance(result, dict):
        raise ValueError("OCR sağlayıcısı geçersiz yanıt döndürdü")
    documents = result.get("documents")
    if not isinstance(documents, list):
        documents = [result]
    normalized = [_normalize_document(doc) for doc in documents if isinstance(doc, dict)]
    return {"document_count": len(normalized), "documents": normalized}


def _normalize_document(document: dict[str, Any]) -> dict[str, Any]:
    text_fields = {
        "document_type": 32,
        "first_name": 120,
        "last_name": 120,
        "id_number": 32,
        "birth_date": 10,
        "gender": 1,
        "nationality": 8,
        "expiry_date": 10,
        "document_number": 32,
        "birth_place": 120,
        "issue_date": 10,
        "mother_name": 120,
        "father_name": 120,
        "address": 500,
    }
    result: dict[str, Any] = {"is_valid": bool(document.get("is_valid"))}
    for field, limit in text_fields.items():
        value = document.get(field)
        result[field] = str(value).strip()[:limit] if value not in (None, "") else None
    result["gender"] = result["gender"] if result["gender"] in {"M", "F"} else None
    result["document_type"] = result["document_type"] if result["document_type"] in {"tc_kimlik", "passport", "drivers_license", "old_nufus_cuzdani", "other"} else "other"
    warnings = document.get("warnings")
    result["warnings"] = [str(item)[:200] for item in warnings[:10]] if isinstance(warnings, list) else []
    return result


async def _openai_scan(image_bytes: bytes, mime_type: str, api_key: str, model: str) -> dict[str, Any]:
    from openai import AsyncOpenAI

    encoded = base64.b64encode(image_bytes).decode("ascii")
    client = AsyncOpenAI(api_key=api_key)
    response = await client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": ID_EXTRACTION_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Read all visible identity documents and return JSON only."},
                    {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{encoded}"}},
                ],
            },
        ],
        response_format={"type": "json_object"},
        max_tokens=2500,
    )
    return _parse_json(response.choices[0].message.content or "")


async def _gemini_scan(image_bytes: bytes, mime_type: str, api_key: str) -> dict[str, Any]:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    response = await client.aio.models.generate_content(
        model=os.environ.get("GEMINI_MODEL", "gemini-2.5-flash"),
        contents=[
            types.Part.from_bytes(data=image_bytes, mime_type=mime_type),
            ID_EXTRACTION_PROMPT,
        ],
        config=types.GenerateContentConfig(response_mime_type="application/json"),
    )
    return _parse_json(response.text or "")


def _tesseract_available() -> bool:
    try:
        import pytesseract

        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


def _date_to_iso(value: str) -> str | None:
    for fmt in ("%d.%m.%Y", "%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _label_value(text: str, labels: list[str]) -> str | None:
    """Read a value printed beside *or below* a document label.

    Turkish identity cards use bilingual headings such as ``Soyadı / Surname``
    with the actual value on the next line.  The old single-regex parser
    returned ``Surname`` as the surname and ``Given Name(s)`` as the first
    name, which made otherwise clear cards fail validation.
    """
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    labels_by_length = sorted(labels, key=len, reverse=True)
    label_expression = "|".join(re.escape(label) for label in labels_by_length)
    any_heading = re.compile(
        r"(?:soyad[ıi]|surname|family name|ad[ıi]|given name(?:\(s\))?|first name|"
        r"doğum tarihi|date of birth|cinsiyet|gender|uyruğu|nationality|"
        r"seri no|document no|son geçerlilik|valid until|imza|signature)",
        flags=re.I,
    )

    for index, line in enumerate(lines):
        match = re.search(rf"(?<![\wÇĞİÖŞÜçğıöşü])(?:{label_expression})(?![\wÇĞİÖŞÜçğıöşü])", line, flags=re.I)
        if not match:
            continue

        # Remove both halves of a bilingual heading before considering the
        # remainder an inline value (e.g. ``Soyadı / Surname SUTAY``).
        remainder = line[match.end() :].strip(" /:-")
        remainder = any_heading.sub("", remainder).strip(" /:-")
        if remainder and not any_heading.search(remainder):
            return remainder[:120]

        # Values on Turkish ID cards normally occupy the next non-empty line.
        for candidate in lines[index + 1 : index + 4]:
            candidate = candidate.strip(" /:-")
            if not candidate or any_heading.search(candidate):
                continue
            return candidate[:120]
    return None


def _clean_person_name(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = re.sub(r"[^A-Za-zÇĞİÖŞÜçğıöşü' -]", " ", value)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" -")
    words = [word for word in cleaned.split(" ") if word]
    forbidden = {
        "TÜRKİYE",
        "TURKEY",
        "REPUBLIC",
        "IDENTITY",
        "KIMLIK",
        "KİMLİK",
        "CARD",
        "SURNAME",
        "GIVEN",
        "NAME",
    }
    if (
        not words
        or len(words) > 5
        or any(len(word.replace("'", "")) < 2 for word in words)
        or any(word.upper() in forbidden for word in words)
        or not 2 <= len(cleaned) <= 120
    ):
        return None
    return cleaned


def _is_valid_tckn(value: str) -> bool:
    """Validate a Turkish identity number using both official check digits."""
    if not re.fullmatch(r"[1-9]\d{10}", value):
        return False
    digits = [int(character) for character in value]
    odd_sum = sum(digits[index] for index in (0, 2, 4, 6, 8))
    even_sum = sum(digits[index] for index in (1, 3, 5, 7))
    tenth = ((odd_sum * 7) - even_sum) % 10
    eleventh = sum(digits[:10]) % 10
    return digits[9] == tenth and digits[10] == eleventh


MRZ_WEIGHTS = (7, 3, 1)


def _mrz_character_value(character: str) -> int:
    if character == "<":
        return 0
    if character.isdigit():
        return int(character)
    if "A" <= character <= "Z":
        return ord(character) - ord("A") + 10
    raise ValueError("Geçersiz MRZ karakteri")


def _mrz_check_digit(value: str) -> str:
    total = sum(_mrz_character_value(character) * MRZ_WEIGHTS[index % 3] for index, character in enumerate(value))
    return str(total % 10)


def _mrz_date(value: str, *, expiry: bool = False) -> str | None:
    if not re.fullmatch(r"\d{6}", value):
        return None
    year, month, day = int(value[:2]), int(value[2:4]), int(value[4:6])
    current_year = datetime.now().year
    if expiry:
        # Passport expiry dates in a live system belong to the current century;
        # an already-expired document remains useful for identifying the guest.
        full_year = 2000 + year
    else:
        full_year = (1900 if year > current_year % 100 else 2000) + year
    try:
        return datetime(full_year, month, day).date().isoformat()
    except ValueError:
        return None


def _mrz_name(value: str) -> str | None:
    cleaned = re.sub(r"<+", " ", value).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned or None


def _mrz_lines(text: str) -> tuple[str, str] | None:
    """Find a TD3 (passport) MRZ pair in noisy OCR output."""
    candidates: list[str] = []
    for raw_line in text.upper().splitlines():
        line = re.sub(r"[^A-Z0-9<]", "", raw_line)
        if 40 <= len(line) <= 48:
            candidates.append(line[:44].ljust(44, "<"))
    for index, first in enumerate(candidates[:-1]):
        if not first.startswith("P<"):
            continue
        second = candidates[index + 1]
        if len(second) == 44:
            return first, second
    return None


def _parse_td3_mrz(text: str) -> dict[str, Any] | None:
    pair = _mrz_lines(text)
    if not pair:
        return None
    first, second = pair
    passport_number = second[0:9]
    birth_raw = second[13:19]
    expiry_raw = second[21:27]
    personal_number = second[28:42]

    checks = {
        "document_number": _mrz_check_digit(passport_number) == second[9],
        "birth_date": _mrz_check_digit(birth_raw) == second[19],
        "expiry_date": _mrz_check_digit(expiry_raw) == second[27],
        "personal_number": second[42] == "<" or _mrz_check_digit(personal_number) == second[42],
        "composite": _mrz_check_digit(second[0:10] + second[13:20] + second[21:43]) == second[43],
    }
    # Never populate identity fields from an MRZ whose three core check digits
    # fail. The composite digit is retained as an additional warning because
    # some countries use filler values in the optional-data field.
    if not all(checks[field] for field in ("document_number", "birth_date", "expiry_date")):
        return None

    name_parts = first[5:44].split("<<", 1)
    last_name = _mrz_name(name_parts[0])
    first_name = _mrz_name(name_parts[1]) if len(name_parts) > 1 else None
    return {
        "is_valid": True,
        "document_type": "passport",
        "first_name": first_name,
        "last_name": last_name,
        "id_number": None,
        "document_number": passport_number.replace("<", "") or None,
        "birth_date": _mrz_date(birth_raw),
        "expiry_date": _mrz_date(expiry_raw, expiry=True),
        "gender": second[20] if second[20] in {"M", "F"} else None,
        "nationality": second[10:13].replace("<", "") or None,
        "birth_place": None,
        "issue_date": None,
        "mother_name": None,
        "father_name": None,
        "address": None,
        "warnings": [] if checks["composite"] else ["MRZ ana alanları doğrulandı; birleşik kontrol basamağı doğrulanamadı"],
        "mrz_checks": checks,
    }


def _parse_tesseract_text(text: str) -> dict[str, Any]:
    mrz_document = _parse_td3_mrz(text)
    if mrz_document:
        return mrz_document
    upper = text.upper()
    tckn_candidates = re.findall(r"\b[1-9]\d{10}\b", text)
    valid_tckn = next((candidate for candidate in tckn_candidates if _is_valid_tckn(candidate)), None)
    is_turkish_id = bool(
        valid_tckn
        and any(
            marker in upper
            for marker in ("KİMLİK KARTI", "KIMLIK KARTI", "IDENTITY CARD")
        )
    )
    is_passport = "PASSPORT" in upper or "PASSEPORT" in upper
    passport_match = re.search(r"\b[A-Z]{1,2}\d{6,8}\b", upper) if is_passport else None
    dates = [iso for raw in re.findall(r"\b(?:\d{2}[./-]\d{2}[./-]\d{4}|\d{4}-\d{2}-\d{2})\b", text) if (iso := _date_to_iso(raw))]
    # Put the specific labels before the short Turkish ``Ad`` label so it can
    # never match inside ``Soyadı``.  `_label_value` also sorts by length as a
    # second line of defence against partial matches.
    first_name = _clean_person_name(
        _label_value(text, ["Given Name(s)", "Given Names", "Given Name", "First Name", "Prénom", "Adı", "Adi", "Ad"])
    )
    last_name = _clean_person_name(
        _label_value(text, ["Family Name", "Surname", "Soyadı", "Soyadi", "Soyad", "Nom"])
    )
    document_type = "tc_kimlik" if is_turkish_id else ("passport" if is_passport else "other")
    nationality = "TR" if any(token in upper for token in ("TÜRKİYE", "TURKEY", "TURKIYE")) else None
    gender = "F" if any(token in upper for token in ("KADIN", "FEMALE", " F ")) else None
    if gender is None and any(token in upper for token in ("ERKEK", "MALE", " M ")):
        gender = "M"
    is_valid = bool(first_name and last_name) and bool(is_turkish_id or (is_passport and passport_match))
    warnings = ["Yerel OCR sonucu; alanları kimlik belgesiyle karşılaştırın"]
    if tckn_candidates and not valid_tckn:
        warnings.append("Okunan T.C. kimlik numarası doğrulama basamaklarını geçmedi")
    return {
        "is_valid": is_valid,
        "document_type": document_type,
        "first_name": first_name,
        "last_name": last_name,
        "id_number": valid_tckn if is_turkish_id else None,
        "document_number": passport_match.group(0) if passport_match else None,
        "birth_date": dates[0] if dates else None,
        "expiry_date": dates[-1] if len(dates) > 1 else None,
        "gender": gender,
        "nationality": nationality,
        "birth_place": _label_value(text, ["Doğum Yeri", "Birth Place", "Place of Birth"]),
        "issue_date": dates[1] if len(dates) > 2 else None,
        "mother_name": _label_value(text, ["Anne Adı", "Mother Name"]),
        "father_name": _label_value(text, ["Baba Adı", "Father Name"]),
        "address": None,
        "warnings": warnings,
    }


def _document_is_acceptable(document: dict[str, Any]) -> bool:
    """Fail closed before any OCR provider output reaches the mobile client."""
    first_name = _clean_person_name(document.get("first_name"))
    last_name = _clean_person_name(document.get("last_name"))
    if not first_name or not last_name:
        return False
    document["first_name"] = first_name
    document["last_name"] = last_name

    document_type = str(document.get("document_type") or "").lower()
    if document_type == "tc_kimlik":
        identity_number = re.sub(r"\D", "", str(document.get("id_number") or ""))
        if not _is_valid_tckn(identity_number):
            document["id_number"] = None
            document["is_valid"] = False
            return False
        document["id_number"] = identity_number
        document["is_valid"] = True
        return True

    if document_type == "passport":
        document_number = str(document.get("document_number") or "").replace("<", "").strip().upper()
        if not re.fullmatch(r"[A-Z0-9]{6,12}", document_number):
            document["is_valid"] = False
            return False
        mrz_checks = document.get("mrz_checks")
        if isinstance(mrz_checks, dict) and not all(
            mrz_checks.get(field) for field in ("document_number", "birth_date", "expiry_date")
        ):
            document["is_valid"] = False
            return False
        document["document_number"] = document_number
        document["is_valid"] = True
        return True

    document["is_valid"] = False
    return False


async def _tesseract_scan(image_bytes: bytes) -> dict[str, Any]:
    import pytesseract

    def run() -> dict[str, Any]:
        image = _prepare_tesseract_image(image_bytes)
        try:
            text = pytesseract.image_to_string(
                image,
                lang="tur+eng",
                config="--oem 3 --psm 6 -c preserve_interword_spaces=1",
                timeout=20,
            )
        except pytesseract.TesseractError:
            try:
                text = pytesseract.image_to_string(
                    image,
                    lang="eng",
                    config="--oem 3 --psm 6 -c preserve_interword_spaces=1",
                    timeout=20,
                )
            except RuntimeError as exc:
                raise ValueError("Yerel OCR zaman aşımına uğradı; fotoğrafı yeniden çekin") from exc
        except RuntimeError as exc:
            raise ValueError("Yerel OCR zaman aşımına uğradı; fotoğrafı yeniden çekin") from exc
        if len(text.strip()) < 5:
            raise ValueError("Görüntüde okunabilir kimlik metni bulunamadı")
        document = _parse_tesseract_text(text)
        if not document["is_valid"]:
            raise ValueError("Kimlik alanları güvenilir biçimde okunamadı; daha net fotoğraf çekin")
        return {"document_count": 1, "documents": [document]}

    return await asyncio.to_thread(run)


def _order_quad_points(points):
    """Return quadrilateral points as top-left, top-right, bottom-right, bottom-left."""
    import numpy as np

    points = np.asarray(points, dtype="float32").reshape(4, 2)
    ordered = np.zeros((4, 2), dtype="float32")
    sums = points.sum(axis=1)
    differences = np.diff(points, axis=1).reshape(-1)
    ordered[0] = points[sums.argmin()]
    ordered[2] = points[sums.argmax()]
    ordered[1] = points[differences.argmin()]
    ordered[3] = points[differences.argmax()]
    return ordered


def _find_identity_card_quad(image):
    """Find the largest plausible ID-card boundary, or return ``None``."""
    import cv2

    height, width = image.shape[:2]
    image_area = float(height * width)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(gray, 45, 140)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))
    edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, kernel, iterations=2)
    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)

    candidates: list[tuple[float, Any]] = []
    for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:30]:
        area = cv2.contourArea(contour)
        if area < image_area * 0.08 or area > image_area * 0.98:
            continue
        perimeter = cv2.arcLength(contour, True)
        polygon = cv2.approxPolyDP(contour, 0.025 * perimeter, True)
        if len(polygon) != 4 or not cv2.isContourConvex(polygon):
            continue
        rectangle = cv2.minAreaRect(polygon)
        side_a, side_b = rectangle[1]
        if min(side_a, side_b) < 60:
            continue
        aspect_ratio = max(side_a, side_b) / min(side_a, side_b)
        if not 1.25 <= aspect_ratio <= 1.95:
            continue
        rectangularity = area / max(side_a * side_b, 1.0)
        if rectangularity < 0.72:
            continue
        # Prefer a large contour close to the ISO/IEC 7810 ID-1 ratio (1.586).
        ratio_score = max(0.0, 1.0 - abs(aspect_ratio - 1.586) / 0.5)
        candidates.append((area * (0.7 + 0.3 * ratio_score), polygon.reshape(4, 2)))
    return max(candidates, key=lambda item: item[0])[1] if candidates else None


def _warp_identity_card(image, points):
    import cv2
    import numpy as np

    top_left, top_right, bottom_right, bottom_left = _order_quad_points(points)
    width = int(max(np.linalg.norm(bottom_right - bottom_left), np.linalg.norm(top_right - top_left)))
    height = int(max(np.linalg.norm(top_right - bottom_right), np.linalg.norm(top_left - bottom_left)))
    if width < 120 or height < 75:
        return image
    destination = np.array(
        [[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]],
        dtype="float32",
    )
    matrix = cv2.getPerspectiveTransform(
        np.array([top_left, top_right, bottom_right, bottom_left], dtype="float32"),
        destination,
    )
    card = cv2.warpPerspective(image, matrix, (width, height), flags=cv2.INTER_CUBIC)
    if card.shape[0] > card.shape[1]:
        card = cv2.rotate(card, cv2.ROTATE_90_CLOCKWISE)
    return card


def _prepare_tesseract_image_opencv(image_bytes: bytes) -> Image.Image:
    """Crop, deskew and enhance a document with OpenCV."""
    import cv2
    import numpy as np

    with Image.open(io.BytesIO(image_bytes)) as source:
        oriented = ImageOps.exif_transpose(source).convert("RGB")
        max_side = max(oriented.size)
        if max_side > 1800:
            scale = 1800 / max_side
            oriented = oriented.resize(
                (max(1, round(oriented.width * scale)), max(1, round(oriented.height * scale))),
                Image.Resampling.LANCZOS,
            )
        image = cv2.cvtColor(np.asarray(oriented), cv2.COLOR_RGB2BGR)

    quadrilateral = _find_identity_card_quad(image)
    if quadrilateral is not None:
        image = _warp_identity_card(image, quadrilateral)

    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    gray = cv2.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8)).apply(gray)
    gray = cv2.bilateralFilter(gray, 7, 45, 45)
    sharpened = cv2.addWeighted(gray, 1.65, cv2.GaussianBlur(gray, (0, 0), 2.0), -0.65, 0)
    binary = cv2.adaptiveThreshold(
        sharpened,
        255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY,
        35,
        11,
    )
    # A small white border keeps characters at the card edge away from the OCR boundary.
    binary = cv2.copyMakeBorder(binary, 18, 18, 18, 18, cv2.BORDER_CONSTANT, value=255)
    return Image.fromarray(binary)


def _prepare_tesseract_image(image_bytes: bytes) -> Image.Image:
    """Prepare OCR input and retain a Pillow-only fallback for safe operation."""
    try:
        return _prepare_tesseract_image_opencv(image_bytes)
    except Exception:
        # A malformed contour or unavailable native OpenCV library must not
        # disable the free local OCR path. The original enhancement remains a
        # deterministic fallback, while the source image is still never saved.
        with Image.open(io.BytesIO(image_bytes)) as source:
            image = ImageOps.exif_transpose(source).convert("L")
            max_side = max(image.size)
            if max_side > 1800:
                scale = 1800 / max_side
                image = image.resize(
                    (max(1, round(image.width * scale)), max(1, round(image.height * scale))),
                    Image.Resampling.LANCZOS,
                )
            image = ImageOps.autocontrast(image, cutoff=1)
            image = ImageEnhance.Contrast(image).enhance(1.7)
            image = image.filter(ImageFilter.UnsharpMask(radius=1.8, percent=170, threshold=3))
            return ImageOps.expand(image, border=18, fill=255)


def provider_catalog(api_keys: dict[str, str] | None = None) -> list[dict[str, Any]]:
    keys = api_keys or {}
    openai_available = bool(keys.get("openai") or os.environ.get("OPENAI_API_KEY"))
    gemini_available = bool(keys.get("gemini") or os.environ.get("GEMINI_API_KEY"))
    return [
        {"id": "gpt-4o-mini", "name": "GPT-4o Mini", "available": openai_available, "cost": "provider"},
        {"id": "gpt-4o", "name": "GPT-4o", "available": openai_available, "cost": "provider"},
        {"id": "gemini-flash", "name": "Gemini Flash", "available": gemini_available, "cost": "provider"},
        {"id": "tesseract", "name": "Yerel Tesseract OCR", "available": _tesseract_available(), "cost": 0},
    ]


LOCAL_PROVIDER = "tesseract"
EXTERNAL_PROVIDERS = ("gpt-4o-mini", "gemini-flash", "gpt-4o")


def scan_chain(provider: str | None, smart_mode: bool, available: set[str], allow_external: bool) -> list[str]:
    """Order of OCR tries. The ID image stays on the hotel's server first.

    OpenAI and Gemini process data abroad, so they are tried only when the
    caller passes ``allow_external`` (hotel setting plus the guest's consent),
    and even then after the local reader unless staff picked one by name.
    """
    if not allow_external:
        chain = [LOCAL_PROVIDER]
    elif provider and provider in EXTERNAL_PROVIDERS:
        chain = [provider] + ([LOCAL_PROVIDER, *(p for p in EXTERNAL_PROVIDERS if p != provider)] if smart_mode else [])
    else:
        chain = [LOCAL_PROVIDER, *EXTERNAL_PROVIDERS] if smart_mode or provider is None else [LOCAL_PROVIDER]
    return [item for item in chain if item in available]


async def scan_document(
    image_base64: str,
    *,
    provider: str | None,
    smart_mode: bool,
    api_keys: dict[str, str] | None = None,
    allow_external: bool = False,
) -> dict[str, Any]:
    image_bytes, mime_type = _decode_image(image_base64)
    keys = api_keys or {}
    openai_key = keys.get("openai") or os.environ.get("OPENAI_API_KEY", "")
    gemini_key = keys.get("gemini") or os.environ.get("GEMINI_API_KEY", "")
    available = {item["id"] for item in provider_catalog(keys) if item["available"]}

    chain = scan_chain(provider, smart_mode, available, allow_external)
    if not chain:
        if not allow_external and available - {LOCAL_PROVIDER}:
            raise RuntimeError("Yerel OCR kurulu değil. Dış servis yalnız otel izin verdiyse ve misafir onay verdiyse kullanılır; bilgileri elle girebilirsiniz")
        raise RuntimeError("Kullanılabilir OCR sağlayıcısı yok; yerel OCR'ı kurun veya bilgileri elle girin")

    errors: list[str] = []
    quality_errors: list[str] = []
    async with _scan_slots:
        async with asyncio.timeout(SCAN_TIMEOUT_SECONDS):
            for candidate in chain:
                try:
                    if candidate == "gemini-flash":
                        extracted = await _gemini_scan(image_bytes, mime_type, gemini_key)
                    elif candidate == "tesseract":
                        extracted = await _tesseract_scan(image_bytes)
                    else:
                        extracted = await _openai_scan(image_bytes, mime_type, openai_key, candidate)
                    documents = [
                        document
                        for document in extracted.get("documents", [])
                        if isinstance(document, dict) and _document_is_acceptable(document)
                    ]
                    if not documents:
                        raise ValueError("OCR sonucu kimlik doğrulama kontrollerini geçmedi; fotoğrafı yeniden çekin")
                    extracted = {**extracted, "documents": documents, "document_count": len(documents)}
                    valid_fields = sum(bool(doc.get(field)) for doc in documents for field in ("first_name", "last_name", "id_number", "document_number", "birth_date"))
                    confidence_score = min(98, 45 + valid_fields * 8) if documents else 0
                    return {
                        "success": True,
                        "mode": "embedded",
                        "extracted_data": extracted,
                        "documents": documents,
                        "document_count": len(documents),
                        "scan": {
                            "confidence_score": confidence_score,
                            "confidence_level": "high" if confidence_score >= 80 else "medium" if confidence_score >= 60 else "low",
                            "provider": candidate,
                            "provider_info": {"name": candidate, "fallback_used": candidate != chain[0]},
                            "review_status": "needs_review",
                        },
                        "provider": candidate,
                        "provider_info": {"name": candidate, "fallback_used": candidate != chain[0]},
                        "external_used": candidate in EXTERNAL_PROVIDERS,
                    }
                except Exception as exc:
                    errors.append(f"{candidate}: {exc}")
                    if isinstance(exc, ValueError):
                        quality_errors.append(f"{candidate}: {exc}")
    # A readable image that local OCR cannot confidently parse is an input
    # quality/recognition problem (422), not a service outage (503).  This also
    # gives the mobile app the correct retake guidance instead of claiming the
    # service is unavailable.
    if errors and len(quality_errors) == len(errors):
        raise ValueError("OCR tamamlanamadı: " + "; ".join(quality_errors)[:500])
    raise RuntimeError("OCR tamamlanamadı: " + "; ".join(errors)[:500])


def health(api_keys: dict[str, str] | None = None) -> dict[str, Any]:
    providers = provider_catalog(api_keys)
    return {
        "available": any(item["available"] for item in providers),
        "mode": "embedded",
        "providers": providers,
        "image_retention": False,
        "max_concurrent_scans": MAX_CONCURRENT_SCANS,
    }
