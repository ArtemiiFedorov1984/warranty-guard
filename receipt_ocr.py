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

from contextlib import contextmanager
from datetime import date
from decimal import Decimal, InvalidOperation
import io
import re
import struct
from typing import Any
import warnings

from flask import Blueprint, jsonify, request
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

# Accommodate typical 12 MP phone photos, but bound both decoding and OCR work.
MAX_IMAGE_SIDE = 8192
MAX_IMAGE_PIXELS = 16_000_000
MAX_OCR_SIDE = 4096
MAX_OCR_PIXELS = 4_000_000
OCR_TIMEOUT_SECONDS = 15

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
    *,
    for_scan: bool = False,
) -> bytes:
    """Validate an uploaded receipt image and return its raw bytes."""
    if file_storage is None or not file_storage.filename:
        raise ReceiptOCRError("Please select a receipt image.", status_code=400)

    safe_name = secure_filename(file_storage.filename)
    if not safe_name:
        raise ReceiptOCRError("Invalid receipt image filename.", status_code=400)

    ext = _extract_extension(safe_name)
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_IMAGE_EXTENSIONS))
        raise ReceiptOCRError(
            f"Unsupported image type. Supported extensions are {allowed}.",
            status_code=415,
        )

    expected_mime = IMAGE_EXTENSION_MIME_MAP[ext]
    reported = (file_storage.mimetype or "").split(";", 1)[0].strip().lower()
    if reported and reported != "application/octet-stream":
        if ext in {"jpg", "jpeg"} and reported in {"image/jpeg", "image/jpg"}:
            pass
        elif reported != expected_mime:
            raise ReceiptOCRError(
                "The receipt image type does not match its filename.",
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
    try:
        file_storage.stream.seek(0)
        raw_bytes = file_storage.stream.read()
    finally:
        file_storage.stream.seek(pos)

    with _open_image(raw_bytes) as img:
        if expected_mime != f"image/{img.format.lower()}":
            raise ReceiptOCRError("Image contents do not match the receipt filename.", 415)
        img.verify()
    # verify() checks structure. Reopen to decode pixels, either here for
    # attachment or during OCR preprocessing, never twice in the same request.
    if not for_scan:
        with _open_image(raw_bytes) as img:
            img.load()
    return raw_bytes


def _ocr_size(width: int, height: int) -> tuple[int, int]:
    """At most double small print, respecting both limits for tall receipts."""
    scale = min(
        2 if width < 1000 else 1,
        MAX_OCR_SIDE / max(width, height),
        (MAX_OCR_PIXELS / (width * height)) ** 0.5,
    )
    return max(1, int(width * scale)), max(1, int(height * scale))


@contextmanager
def _open_image(image_bytes: bytes):
    """Bound the image before decoding and translate Pillow errors for both routes."""
    # Keep the manual form usable even when optional local OCR setup is incomplete.
    try:
        from PIL import Image
    except ImportError as exc:
        raise ReceiptOCRError(
            "Receipt images are unavailable. You can enter details manually and save without a receipt.", 503
        ) from exc

    formats = ("PNG", "JPEG", "WEBP")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(image_bytes), formats=formats) as img:
                if max(img.size) > MAX_IMAGE_SIDE or img.width * img.height > MAX_IMAGE_PIXELS:
                    raise Image.DecompressionBombError()
                if getattr(img, "is_animated", False):
                    raise ReceiptOCRError("Please select a single still receipt photo.", 415)
                yield img
    except ReceiptOCRError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ReceiptOCRError(
            "Receipt dimensions are too large. Use up to 16 megapixels and 8192 pixels per side.", 413
        ) from exc
    except (OSError, ValueError, SyntaxError, EOFError, struct.error, OverflowError) as exc:
        raise ReceiptOCRError(
            "Could not read the uploaded image. Choose a clear PNG, JPEG or WebP photo or enter details manually.",
            422,
        ) from exc


def extract_text_from_image(image_bytes: bytes) -> str:
    """Preprocess receipt image bytes and extract text using Tesseract OCR."""
    try:
        from PIL import Image, ImageOps
        import pytesseract
    except ImportError as exc:
        raise ReceiptOCRError("OCR is unavailable. Please enter the details manually.", 503) from exc

    with _open_image(image_bytes) as img:
        gray = ImageOps.exif_transpose(img).convert("L")
        size = _ocr_size(*gray.size)
        if size != gray.size:
            gray = gray.resize(size, Image.Resampling.LANCZOS)
        prepared = ImageOps.autocontrast(gray)
    with prepared:
        return _recognize(prepared, pytesseract)


def _recognize(img, engine) -> str:
    try:
        text = engine.image_to_string(img, config="--oem 3 --psm 6", timeout=OCR_TIMEOUT_SECONDS)
    except engine.TesseractNotFoundError as exc:
        raise ReceiptOCRError(
            "OCR engine (Tesseract) is not available on the server. You can still enter purchase details manually.",
            status_code=503,
        ) from exc
    except (RuntimeError, OSError, ValueError) as exc:
        if isinstance(exc, RuntimeError) and "timeout" in str(exc).lower():
            raise ReceiptOCRError(
                "Receipt scanning timed out. Try a smaller photo or enter details manually.", 504
            ) from exc
        raise ReceiptOCRError("OCR failed. Please try again or enter the details manually.", 503) from exc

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


_CURRENCY = r"(?:[$€£₺]|USD|EUR|GBP|TRY|TL)"
_AMOUNT = r"(?:\d{1,3}(?:,\d{3})+\.\d{2}|\d{1,3}(?:\.\d{3})+,\d{2}|\d+[.,]\d{2})"
_PRICE_LINE = re.compile(
    rf"^(.*?)\s*({_CURRENCY})?\s*({_AMOUNT})\s*({_CURRENCY})?\s*$", re.IGNORECASE
)
_TOTAL_LABELS = (
    r"grand total|final total|genel toplam",
    r"total|total amount|purchase total|order total|invoice total|toplam",
)
_PAID_LABEL = re.compile(
    r"amount paid|total paid|total amount paid|paid(?: in full)?|[öo]denen tutar", re.I
)
_DUE_LABEL = re.compile(
    r"(?:(?:remaining|outstanding) )?balance(?: due)?|(?:amount|total) due|"
    r"(?:amount )?(?:remaining|outstanding)|[öo]denecek tutar", re.I
)
_PARTIAL_PAYMENT = re.compile(
    r"\b(?:partial(?:ly)?|deposits?|down payment|install?ments?)\b", re.I
)
_FINANCIAL_NOISE = re.compile(
    r"\b(?:sub[ -]?total|total|tax(?:es|able)?|vat|kdv|topkdv|toplam|ara toplam|"
    r"discount(?:s|ed)?|savings?|saved|coupon|rebate|refund|change|cash|tender(?:ed)?|"
    r"payments?|paid|balance|due|credit|debit|card|visa|mastercard|amex|"
    r"deposits?|install?ments?|outstanding|remaining|advance|financ(?:ed|ing)|"
    r"tip|fee|shipping|rounding|points|indirim|tasarruf|nakit|para [üu]st[üu])\b",
    re.IGNORECASE,
)


def _extract_price(lines: list[str]) -> str | None:
    """A payment or an outstanding balance is not necessarily the purchase cost."""
    totals = [set() for _ in _TOTAL_LABELS]
    payments: set[str] = set()
    prices: set[str] = set()
    settled = False
    partial = False
    other_amounts = False
    for line in lines:
        if _PARTIAL_PAYMENT.search(line):
            partial = True
        if re.fullmatch(r"paid in full[.!]?", line, re.I):
            settled = True
        match = _PRICE_LINE.fullmatch(line.strip())
        if not match:
            continue
        label, prefix, raw, suffix = match.groups()
        label = label.strip(" :*#=")
        if re.search(r"\d[.,]\d{2}|[-−(.,]$", label):
            other_amounts = True
            continue  # Multiple amounts, malformed grouping or negative value.
        if _DUE_LABEL.fullmatch(label):
            if re.fullmatch(r"0+[.,]00", raw):
                settled = True
            else:
                partial = True
            continue
        parsed = _parse_money(raw)
        if parsed is None:
            continue

        for rank, pattern in enumerate(_TOTAL_LABELS):
            if re.fullmatch(pattern, label, re.IGNORECASE):
                totals[rank].add(parsed)
                break
        else:
            if _PAID_LABEL.fullmatch(label):
                payments.add(parsed)
                if label.casefold() == "paid in full":
                    settled = True
            elif _FINANCIAL_NOISE.search(label):
                other_amounts = True
            elif label.casefold() == "price" or prefix or suffix:
                prices.add(parsed)

    for amounts in totals:
        if amounts:
            return next(iter(amounts)) if len(amounts) == 1 else None
    if partial:
        return None
    if payments:
        if len(payments) == 1 and (settled or (payments == prices and not other_amounts)):
            return next(iter(payments))
        return None
    # A single currency-marked item or Price line can stand alone.
    return next(iter(prices)) if len(prices) == 1 and not other_amounts else None


def _extract_warranty_months(text: str) -> int | None:
    """Extract warranty duration in months from phrases like '24 months' or '2 year warranty'."""
    # OCR may split a label and its value. Join only a complete duration on
    # the very next line, never a later financing term or an unrelated number.
    text = re.sub(
        r"^(warranty|garanti) ?[:-]\n(?=\d{1,3} ?(?:months?|mos?|ay|years?|yrs?|y[ıi]l)$)",
        r"\1: ", text, flags=re.I | re.M,
    )
    m_months = re.search(
        r"(?:warranty|garanti)[^\n]{0,25}?(?<!\d)(\d{1,3})\s*(?:months?|mos?|ay)\b|"
        r"\b(\d{1,3})\s*-?\s*(?:months?|mos?|ay)\s*(?:warranty|garanti)\b",
        text,
        re.IGNORECASE,
    )
    if m_months:
        months = int(m_months.group(1) or m_months.group(2))
        if 1 <= months <= 240:
            return months

    m_years = re.search(
        r"(?:warranty|garanti)[^\n]{0,25}?(?<!\d)(\d{1,2})\s*(?:years?|yrs?|y[ıi]l)\b|"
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

    # A lone OCR fragment or a product description is not evidence of a store.
    if len(lines) < 2:
        return None
    header = lines[0].strip(" -:|*#")
    if (3 <= len(header) <= 60 and not re.search(r"[:\d]", header)
            and not _HEADER_NOISE_RE.match(header) and not _FINANCIAL_NOISE.search(header)
            and not _infer_category(header)
            and re.search(r"\b(store|shop|market|mart|ltd|inc|llc|gmbh)\b", header, re.IGNORECASE)):
        return header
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
            candidate = re.sub(rf"\s+{_CURRENCY}?\s*{_AMOUNT}.*$", "", m.group(1)).strip(" -:|")
            if len(candidate) >= 2:
                return candidate[:100]

    # 2. Line containing a price on the right (classic receipt line item)
    skip_re = re.compile(r"\b(qty|date|warranty|garanti|price|retailer|store|merchant|seller)\b", re.IGNORECASE)
    for line in lines:
        if skip_re.search(line) or _FINANCIAL_NOISE.search(line):
            continue
        if retailer and line.strip().lower() == retailer.lower():
            continue
        m = re.match(
            rf"^(?:\d+\s*[xX]\s+)?(.+?)\s+{_CURRENCY}?\s*{_AMOUNT}\s*{_CURRENCY}?$",
            line,
        )
        if m:
            candidate = m.group(1).strip(" -:|")
            if len(candidate) >= 3 and sum(ch.isalpha() for ch in candidate) >= 3:
                return candidate[:100]

    # 3. Line mentioning the detected brand
    if brand:
        for line in lines:
            if skip_re.search(line) or _FINANCIAL_NOISE.search(line):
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

    product_lines = [
        line for line in lines
        if line.casefold() != (retailer or "").casefold()
        and not re.match(r"^(?:store|retailer|merchant|vendor|seller|shop|tel|phone|fax)\s*[:\-]", line, re.I)
    ]
    product_text = "\n".join(product_lines)
    brand = _extract_brand(product_lines, product_text)
    if brand:
        fields["brand"] = brand

    model = _extract_model(lines)
    if model:
        fields["model"] = model

    name = _extract_product_name(product_lines, retailer, brand)
    if name:
        fields["name"] = name

    category_source = " ".join(
        part for part in (name, brand, model, product_text) if part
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
    image_bytes = validate_receipt_image(file_storage, max_bytes=max_bytes, for_scan=True)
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
    except OSError:
        return jsonify({"error": "Could not read the receipt. Retry or enter the details manually."}), 503

    return jsonify(result), 200
