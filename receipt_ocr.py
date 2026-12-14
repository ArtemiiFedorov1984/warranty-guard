"""Receipt OCR scanning and purchase detail extraction (SCRUM-37).

Provides:
- Image validation and preprocessing via Pillow.
- OCR text extraction via pytesseract (with graceful handling when unreadable
  or when the Tesseract binary is unavailable).
- Heuristic receipt parsing to auto-fill Add Item purchase fields.
- Flask blueprint endpoint ``POST /items/scan-receipt`` (protected by auth.py
  CSRF and login guards).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
import io
import re
from typing import Any

from flask import Blueprint, jsonify, request
from PIL import Image, ImageOps, UnidentifiedImageError
import pytesseract
from werkzeug.datastructures import FileStorage
from werkzeug.utils import secure_filename

from document_upload import _measure_stream_size, _resolve_max_bytes, format_size_limit

receipt_ocr_bp = Blueprint("receipt_ocr", __name__)

IMAGE_EXTENSION_MIME_MAP = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
}
ALLOWED_IMAGE_EXTENSIONS = frozenset(IMAGE_EXTENSION_MIME_MAP.keys())

ALLOWED_CATEGORIES = (
    "Electronics",
    "Home Appliances",
    "Computer Components",
    "Musical Instruments",
    "Other",
)

KNOWN_BRANDS = (
    "Apple",
    "Samsung",
    "Sony",
    "LG",
    "Dell",
    "HP",
    "Lenovo",
    "Asus",
    "Acer",
    "MSI",
    "Microsoft",
    "Google",
    "Nintendo",
    "Bose",
    "JBL",
    "Sennheiser",
    "Logitech",
    "Razer",
    "Corsair",
    "NVIDIA",
    "AMD",
    "Intel",
    "Kingston",
    "Crucial",
    "Seagate",
    "Western Digital",
    "Bosch",
    "Philips",
    "Dyson",
    "Siemens",
    "Beko",
    "Arcelik",
    "Vestel",
    "Whirlpool",
    "KitchenAid",
    "DeLonghi",
    "Fender",
    "Gibson",
    "Yamaha",
    "Roland",
    "Casio",
    "Ibanez",
    "Korg",
    "Canon",
    "Nikon",
    "Xiaomi",
    "Huawei",
)

KNOWN_RETAILERS = (
    "Apple Store",
    "Amazon",
    "Best Buy",
    "MediaMarkt",
    "Media Markt",
    "Teknosa",
    "Vatan Computer",
    "Vatan Bilgisayar",
    "Hepsiburada",
    "Trendyol",
    "Walmart",
    "Target",
    "Costco",
    "IKEA",
    "Newegg",
    "Micro Center",
    "Currys",
    "Saturn",
    "Thomann",
    "Guitar Center",
    "B&H Photo",
)

CATEGORY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "Computer Components": (
        "gpu",
        "graphics card",
        "rtx",
        "gtx",
        "radeon",
        "cpu",
        "processor",
        "ryzen",
        "core i5",
        "core i7",
        "core i9",
        "motherboard",
        "mainboard",
        "ssd",
        "nvme",
        "hdd",
        "ram",
        "ddr4",
        "ddr5",
        "power supply",
        "psu",
        "cooler",
        "pc case",
    ),
    "Home Appliances": (
        "refrigerator",
        "fridge",
        "washing machine",
        "washer",
        "dryer",
        "dishwasher",
        "microwave",
        "oven",
        "vacuum",
        "air fryer",
        "coffee maker",
        "espresso",
        "blender",
        "toaster",
        "kettle",
        "iron",
        "air conditioner",
        "heater",
        "humidifier",
        "purifier",
    ),
    "Musical Instruments": (
        "guitar",
        "bass",
        "piano",
        "synthesizer",
        "synth",
        "drum",
        "violin",
        "cello",
        "ukulele",
        "saxophone",
        "trumpet",
        "amplifier",
        "midi controller",
        "digital piano",
    ),
    "Electronics": (
        "iphone",
        "ipad",
        "macbook",
        "laptop",
        "notebook",
        "smartphone",
        "phone",
        "tablet",
        "monitor",
        "television",
        "tv",
        "headphones",
        "earbuds",
        "airpods",
        "speaker",
        "camera",
        "smartwatch",
        "watch",
        "console",
        "playstation",
        "xbox",
        "switch",
        "router",
        "mouse",
        "keyboard",
        "printer",
        "projector",
        "charger",
    ),
}

MONTH_MAP = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

_HEADER_NOISE_RE = re.compile(
    r"^(receipt|tax invoice|invoice|sales receipt|order confirmation|"
    r"tel|phone|fax|www\.|http|date|time|cashier|register|store #|thank you)\b",
    re.IGNORECASE,
)


class ReceiptOCRError(ValueError):
    """Error raised when receipt image validation or OCR recognition fails."""

    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def _extract_extension(filename: str) -> str:
    if "." not in filename:
        return ""
    return filename.rsplit(".", 1)[1].lower()


def validate_receipt_image(
    file_storage: FileStorage | None,
    max_bytes: int | None = None,
) -> bytes:
    """Validate an uploaded receipt image and return its raw bytes."""
    if file_storage is None or not file_storage.filename:
        raise ReceiptOCRError("Please select a receipt image to scan.", status_code=400)

    safe_name = secure_filename(file_storage.filename)
    if not safe_name:
        raise ReceiptOCRError("Invalid receipt image filename.", status_code=400)

    ext = _extract_extension(safe_name)
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_IMAGE_EXTENSIONS))
        raise ReceiptOCRError(
            f"Unsupported image type. Please upload one of: {allowed}.",
            status_code=415,
        )

    expected_mime = IMAGE_EXTENSION_MIME_MAP[ext]
    reported = (file_storage.mimetype or "").split(";", 1)[0].strip().lower()
    if reported and reported != "application/octet-stream":
        if ext in {"jpg", "jpeg"} and reported in {"image/jpeg", "image/jpg"}:
            pass
        elif reported != expected_mime:
            raise ReceiptOCRError(
                f"Unsupported or mismatched MIME type '{reported}' for .{ext} image.",
                status_code=415,
            )

    size_bytes = _measure_stream_size(file_storage)
    if size_bytes == 0:
        raise ReceiptOCRError("Uploaded receipt image is empty.", status_code=400)

    limit = _resolve_max_bytes(max_bytes)
    if size_bytes > limit:
        raise ReceiptOCRError(
            f"Receipt image is too large. Maximum allowed file size is {format_size_limit(limit)}.",
            status_code=413,
        )

    pos = file_storage.stream.tell()
    file_storage.stream.seek(0)
    raw_bytes = file_storage.stream.read()
    file_storage.stream.seek(pos)
    return raw_bytes


def extract_text_from_image(image_bytes: bytes) -> str:
    """Preprocess receipt image bytes and extract text using Tesseract OCR."""
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            img = ImageOps.exif_transpose(img)
            img = img.convert("L")
            img = ImageOps.autocontrast(img)
            if img.width < 1000:
                scale = max(2, int(1200 / max(img.width, 1)))
                img = img.resize(
                    (img.width * scale, img.height * scale),
                    Image.Resampling.LANCZOS,
                )
            text = pytesseract.image_to_string(img, config="--oem 3 --psm 6")
    except pytesseract.TesseractNotFoundError as exc:
        raise ReceiptOCRError(
            "OCR engine (Tesseract) is not available on the server. You can still enter purchase details manually.",
            status_code=503,
        ) from exc
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ReceiptOCRError(
            "Could not read the uploaded image. Please upload a clear PNG, JPG, or WEBP receipt photo, or enter the details manually.",
            status_code=422,
        ) from exc

    return (text or "").strip()


def _parse_money(raw: str) -> str | None:
    """Normalize currency amount strings like '1,299.99' or '1.299,99' to '1299.99'."""
    cleaned = raw.strip().replace(" ", "")
    if not cleaned:
        return None

    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            # European: 1.299,99
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            # US/UK: 1,299.99
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        parts = cleaned.split(",")
        if len(parts[-1]) == 2:
            cleaned = "".join(parts[:-1]) + "." + parts[-1]
        else:
            cleaned = cleaned.replace(",", "")

    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        return None

    if not value.is_finite() or value <= 0 or value > Decimal("10000000"):
        return None

    return f"{value:.2f}"


def _extract_date(text: str) -> str | None:
    """Extract a valid purchase date and return it as ISO YYYY-MM-DD."""
    # 1. ISO YYYY-MM-DD or YYYY/MM/DD or YYYY.MM.DD
    for match in re.finditer(r"\b(20\d{2})[-/.](0?[1-9]|1[0-2])[-/.](0?[1-9]|[12]\d|3[01])\b", text):
        y, m, d = int(match.group(1)), int(match.group(2)), int(match.group(3))
        try:
            return date(y, m, d).isoformat()
        except ValueError:
            continue

    # 2. DD.MM.YYYY, DD/MM/YYYY, DD-MM-YYYY (or MM/DD/YYYY when first part <= 12 and second > 12)
    for match in re.finditer(r"\b(0?[1-9]|[12]\d|3[01])[-/.](0?[1-9]|[12]\d|3[01])[-/.](20\d{2})\b", text):
        first, second, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
        if first > 12 and second <= 12:
            day, month = first, second
        elif second > 12 and first <= 12:
            month, day = first, second
        else:
            # Default to DD.MM.YYYY / DD/MM/YYYY when both <= 12
            day, month = first, second
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            continue

    # 3. Month name formats: "Dec 10, 2026" or "10 Dec 2026"
    month_names = "|".join(MONTH_MAP.keys())
    m1 = re.search(
        rf"\b({month_names})\.?\s+(0?[1-9]|[12]\d|3[01])(?:st|nd|rd|th)?,?\s+(20\d{{2}})\b",
        text,
        re.IGNORECASE,
    )
    if m1:
        month = MONTH_MAP[m1.group(1).lower()]
        day, year = int(m1.group(2)), int(m1.group(3))
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            pass

    m2 = re.search(
        rf"\b(0?[1-9]|[12]\d|3[01])(?:st|nd|rd|th)?\s+({month_names})\.?,?\s+(20\d{{2}})\b",
        text,
        re.IGNORECASE,
    )
    if m2:
        day = int(m2.group(1))
        month = MONTH_MAP[m2.group(2).lower()]
        year = int(m2.group(3))
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            pass

    return None


def _extract_price(lines: list[str]) -> str | None:
    """Extract the total purchase price from receipt lines."""
    money_pattern = r"(?:[$€£₺]|USD|EUR|GBP|TRY|TL)?\s*(\d{1,3}(?:[.,]\d{3})*(?:[.,]\d{2})|\d+(?:[.,]\d{2}))\s*(?:[$€£₺]|USD|EUR|GBP|TRY|TL)?"

    # Priority 1: Explicit Total / Grand Total / Amount Paid / Toplam lines
    total_re = re.compile(
        rf"\b(?:grand\s+total|total\s+paid|amount\s+paid|total\s+due|balance\s+due|total|toplam|price)\b[^0-9\n]*{money_pattern}",
        re.IGNORECASE,
    )
    total_candidates: list[str] = []
    for line in lines:
        if re.search(r"\bsub\s*total\b", line, re.IGNORECASE):
            continue
        match = total_re.search(line)
        if match:
            parsed = _parse_money(match.group(1))
            if parsed is not None:
                total_candidates.append(parsed)
    if total_candidates:
        return total_candidates[-1]

    # Priority 2: Subtotal or explicit currency-marked amount (pick largest)
    currency_re = re.compile(
        r"(?:[$€£₺]\s*(\d{1,3}(?:[.,]\d{3})*(?:[.,]\d{2})|\d+(?:[.,]\d{2}))|"
        r"(\d{1,3}(?:[.,]\d{3})*(?:[.,]\d{2})|\d+(?:[.,]\d{2}))\s*(?:USD|EUR|GBP|TRY|TL|[$€£₺]))",
        re.IGNORECASE,
    )
    amounts: list[Decimal] = []
    for line in lines:
        for m in currency_re.finditer(line):
            raw = m.group(1) or m.group(2)
            parsed = _parse_money(raw)
            if parsed is not None:
                amounts.append(Decimal(parsed))
    if amounts:
        return f"{max(amounts):.2f}"

    return None


def _extract_warranty_months(text: str) -> int | None:
    """Extract warranty duration in months from phrases like '24 months' or '2 year warranty'."""
    m_months = re.search(
        r"(?:warranty|garanti)[^\n]{0,25}?(\d{1,3})\s*(?:months?|mos?|ay)\b|"
        r"\b(\d{1,3})\s*-?\s*(?:months?|mos?|ay)\s*(?:warranty|garanti)\b",
        text,
        re.IGNORECASE,
    )
    if m_months:
        months = int(m_months.group(1) or m_months.group(2))
        if 1 <= months <= 240:
            return months

    m_years = re.search(
        r"(?:warranty|garanti)[^\n]{0,25}?(\d{1,2})\s*(?:years?|yrs?|y[ıi]l)\b|"
        r"\b(\d{1,2})\s*-?\s*(?:years?|yrs?|y[ıi]l)\s*(?:warranty|garanti)\b",
        text,
        re.IGNORECASE,
    )
    if m_years:
        years = int(m_years.group(1) or m_years.group(2))
        if 1 <= years <= 20:
            return years * 12

    return None


def _extract_retailer(lines: list[str], full_text: str) -> str | None:
    """Extract retailer / store name from labels, known retailers, or header."""
    for line in lines:
        m = re.match(r"^(?:store|retailer|merchant|vendor|seller|shop)\s*[:\-]\s*(.+)$", line, re.IGNORECASE)
        if m:
            candidate = m.group(1).strip(" -:|")
            if 2 <= len(candidate) <= 80:
                return candidate

    lower_text = full_text.lower()
    for retailer in KNOWN_RETAILERS:
        if re.search(rf"\b{re.escape(retailer.lower())}\b", lower_text):
            return retailer

    # Fallback: first clean header line (within top 3 lines) that looks like a store name
    for line in lines[:3]:
        cleaned = line.strip(" -:|*#")
        if len(cleaned) < 3 or len(cleaned) > 60:
            continue
        if _HEADER_NOISE_RE.match(cleaned):
            continue
        if ":" in cleaned or re.search(r"\d{2,}", cleaned):
            continue
        if sum(ch.isalpha() for ch in cleaned) >= 3:
            return cleaned

    return None


def _extract_brand(lines: list[str], full_text: str) -> str | None:
    for line in lines:
        m = re.match(r"^brand\s*[:\-]\s*(.+)$", line, re.IGNORECASE)
        if m:
            candidate = m.group(1).strip(" -:|")
            if 1 <= len(candidate) <= 60:
                return candidate

    for brand in KNOWN_BRANDS:
        if re.search(rf"\b{re.escape(brand)}\b", full_text, re.IGNORECASE):
            return brand

    return None


def _extract_model(lines: list[str]) -> str | None:
    for line in lines:
        m = re.match(r"^(?:model(?:\s+no\.?|\s+number)?|part\s+no\.?|sku)\s*[:\-]\s*(.+)$", line, re.IGNORECASE)
        if m:
            candidate = m.group(1).strip(" -:|")
            if 2 <= len(candidate) <= 60:
                return candidate
    return None


def _extract_product_name(lines: list[str], retailer: str | None, brand: str | None) -> str | None:
    # 1. Explicit label
    for line in lines:
        m = re.match(r"^(?:item|product(?:\s+name)?|description)\s*[:\-]\s*(.+)$", line, re.IGNORECASE)
        if m:
            candidate = re.sub(r"\s+(?:[$€£₺]|USD|EUR|GBP|TRY|TL)?\s*\d+[.,]\d{2}.*$", "", m.group(1)).strip(" -:|")
            if len(candidate) >= 2:
                return candidate[:100]

    # 2. Line containing a price on the right (classic receipt line item)
    skip_re = re.compile(
        r"\b(total|subtotal|sub total|tax|vat|kdv|discount|change|cash|card|visa|mastercard|payment|paid|due|balance|qty|date|warranty|garanti)\b",
        re.IGNORECASE,
    )
    for line in lines:
        if skip_re.search(line):
            continue
        if retailer and line.strip().lower() == retailer.lower():
            continue
        m = re.match(
            r"^(?:\d+\s*[xX]\s+)?(.+?)\s+(?:[$€£₺]|USD|EUR|GBP|TRY|TL)?\s*\d{1,3}(?:[.,]\d{3})*[.,]\d{2}\s*(?:[$€£₺]|USD|EUR|GBP|TRY|TL)?$",
            line,
        )
        if m:
            candidate = m.group(1).strip(" -:|")
            if len(candidate) >= 3 and sum(ch.isalpha() for ch in candidate) >= 3:
                return candidate[:100]

    # 3. Line mentioning the detected brand
    if brand:
        for line in lines:
            if skip_re.search(line):
                continue
            if retailer and line.strip().lower() == retailer.lower():
                continue
            if re.search(rf"\b{re.escape(brand)}\b", line, re.IGNORECASE):
                cleaned = re.sub(r"^(?:brand|item|product)\s*[:\-]\s*", "", line, flags=re.IGNORECASE).strip(" -:|")
                if len(cleaned) >= len(brand) + 2:
                    return cleaned[:100]

    return None


def _infer_category(text: str) -> str | None:
    lower = text.lower()
    for category, keywords in CATEGORY_KEYWORDS.items():
        for kw in keywords:
            if re.search(rf"\b{re.escape(kw)}\b", lower):
                return category
    return None


def parse_receipt_text(raw_text: str) -> dict[str, Any]:
    """Parse OCR text from a purchase receipt into Add Item form fields."""
    if not raw_text or not raw_text.strip():
        return {}

    lines = [re.sub(r"\s+", " ", ln).strip() for ln in raw_text.splitlines() if ln.strip()]
    normalized_text = "\n".join(lines)

    fields: dict[str, Any] = {}

    retailer = _extract_retailer(lines, normalized_text)
    if retailer:
        fields["retailer"] = retailer

    purchase_date = _extract_date(normalized_text)
    if purchase_date:
        fields["purchase_date"] = purchase_date

    price = _extract_price(lines)
    if price:
        fields["price"] = price

    warranty_months = _extract_warranty_months(normalized_text)
    if warranty_months is not None:
        fields["warranty_months"] = warranty_months

    brand = _extract_brand(lines, normalized_text)
    if brand:
        fields["brand"] = brand

    model = _extract_model(lines)
    if model:
        fields["model"] = model

    name = _extract_product_name(lines, retailer, brand)
    if name:
        fields["name"] = name

    category_source = " ".join(
        part for part in (name, brand, model, normalized_text) if part
    )
    category = _infer_category(category_source)
    if category:
        fields["category"] = category

    return fields


def scan_receipt_file(
    file_storage: FileStorage | None,
    max_bytes: int | None = None,
) -> dict[str, Any]:
    """Validate, OCR, and parse an uploaded receipt image."""
    image_bytes = validate_receipt_image(file_storage, max_bytes=max_bytes)
    raw_text = extract_text_from_image(image_bytes)
    if not raw_text or not raw_text.strip():
        raise ReceiptOCRError(
            "No readable text was detected in this receipt image. Please try a clearer photo or enter the details manually.",
            status_code=422,
        )

    fields = parse_receipt_text(raw_text)
    if not fields:
        raise ReceiptOCRError(
            "Receipt text was read, but no purchase details could be recognized. Please enter the details manually.",
            status_code=422,
        )

    return {
        "fields": fields,
        "extracted_fields": list(fields.keys()),
        "message": "Receipt scanned. Please review and correct the auto-filled details before saving.",
    }


@receipt_ocr_bp.post("/items/scan-receipt")
def scan_receipt():
    """Accept a receipt image upload and return auto-extracted purchase fields as JSON."""
    uploaded = (
        request.files.get("receipt_image")
        or request.files.get("receipt")
        or request.files.get("file")
    )
    try:
        result = scan_receipt_file(uploaded)
    except ReceiptOCRError as exc:
        return jsonify({"error": str(exc)}), exc.status_code

    return jsonify(result), 200
