"""Automated tests for SCRUM-37: Scan Purchase Receipt and Auto-Fill Purchase Details."""

from __future__ import annotations

from base64 import b64decode
from contextlib import closing
import io
from pathlib import Path
import shutil
import sqlite3
from unittest.mock import Mock

import pytest
from werkzeug.datastructures import FileStorage

import database
from document_view import list_purchase_documents
import receipt_ocr
from app import app
from conftest import TEST_CSRF_TOKEN


@pytest.fixture
def client(tmp_path, monkeypatch, login):
    monkeypatch.setattr(database, "DATABASE_PATH", tmp_path / "test.sqlite3")
    database.init_db()
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER", str(uploads))
    monkeypatch.setitem(app.config, "TESTING", True)

    c = app.test_client()
    login(c, "scanner@example.com")
    return c


def _make_png_bytes(lines: list[str] | None = None, size: tuple[int, int] = (700, 360)) -> bytes:
    """Create a synthetic PNG receipt image in memory."""
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", size, color="white")
    if lines:
        draw = ImageDraw.Draw(img)
        font = ImageFont.load_default()
        y = 24
        for line in lines:
            draw.text((24, y), line, fill="black", font=font)
            y += 28
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# --- Unit tests for receipt text parsing -----------------------------------

def test_parse_receipt_text_extracts_core_fields():
    raw = """
    Best Buy
    Date: 12/05/2026
    Item: Sony WH-1000XM5 Wireless Headphones
    Model: WH1000XM5
    Warranty: 24 months
    Subtotal: $349.99
    Tax: $28.00
    Total: $377.99
    """
    fields = receipt_ocr.parse_receipt_text(raw)

    assert fields["retailer"] == "Best Buy"
    assert fields["purchase_date"] == "2026-05-12"
    assert fields["brand"] == "Sony"
    assert fields["model"] == "WH1000XM5"
    assert fields["name"] == "Sony WH-1000XM5 Wireless Headphones"
    assert fields["category"] == "Electronics"
    assert fields["warranty_months"] == 24
    assert fields["price"] == "377.99"


def test_parse_receipt_text_european_formats_and_years_warranty():
    raw = """
    MediaMarkt
    Date: 10.12.2026
    Bosch Serie 6 Washing Machine  1.299,90 EUR
    2 year warranty included
    Total: 1.299,90 EUR
    """
    fields = receipt_ocr.parse_receipt_text(raw)

    assert fields["retailer"] == "MediaMarkt"
    assert fields["purchase_date"] == "2026-12-10"
    assert fields["brand"] == "Bosch"
    assert fields["category"] == "Home Appliances"
    assert fields["warranty_months"] == 24
    assert fields["price"] == "1299.90"
    assert "Bosch" in fields["name"]


def test_parse_receipt_text_month_name_date_and_components_category():
    raw = """
    Newegg
    Order Date: Dec 8, 2026
    NVIDIA GeForce RTX 4070 GPU $599.99
    Grand Total: $599.99
    """
    fields = receipt_ocr.parse_receipt_text(raw)

    assert fields["retailer"] == "Newegg"
    assert fields["purchase_date"] == "2026-12-08"
    assert fields["brand"] == "NVIDIA"
    assert fields["category"] == "Computer Components"
    assert fields["price"] == "599.99"


def test_parse_receipt_text_empty_returns_empty_dict():
    assert receipt_ocr.parse_receipt_text("") == {}
    assert receipt_ocr.parse_receipt_text("   \n  ") == {}


# --- Endpoint tests: POST /items/scan-receipt ------------------------------

def test_add_item_page_renders_receipt_scanner(client):
    resp = client.get("/items/new")
    assert resp.status_code == 200
    assert b'enctype="multipart/form-data"' in resp.data
    assert b'id="receipt_image"' in resp.data
    assert b'id="scan-receipt-btn"' in resp.data
    assert b"Scan &amp; Auto-Fill" in resp.data
    assert b"Review and correct" in resp.data
    assert b'data-max-bytes="5242880"' in resp.data
    assert b"/items/scan-receipt" in resp.data


def test_scan_receipt_returns_extracted_fields(client, monkeypatch):
    monkeypatch.setattr(
        receipt_ocr,
        "extract_text_from_image",
        lambda _bytes: (
            "Apple Store\n"
            "Date: 2026-11-20\n"
            "Item: Apple MacBook Air M3\n"
            "Warranty: 12 months\n"
            "Total: $1099.00\n"
        ),
    )

    resp = client.post(
        "/items/scan-receipt",
        data={
            "csrf_token": TEST_CSRF_TOKEN,
            "receipt_image": (io.BytesIO(_make_png_bytes()), "receipt.png"),
        },
        content_type="multipart/form-data",
    )

    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["fields"]["retailer"] == "Apple Store"
    assert payload["fields"]["purchase_date"] == "2026-11-20"
    assert payload["fields"]["brand"] == "Apple"
    assert payload["fields"]["name"] == "Apple MacBook Air M3"
    assert payload["fields"]["warranty_months"] == 12
    assert payload["fields"]["price"] == "1099.00"
    assert payload["fields"]["category"] == "Electronics"


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract binary not installed")
def test_scan_receipt_end_to_end_with_real_tesseract(client):
    img_bytes = _make_png_bytes(
        [
            "Best Buy",
            "Date: 2026-12-10",
            "Item: Dell XPS 15 Laptop",
            "Warranty: 24 months",
            "Total: $1499.99",
        ],
        size=(900, 360),
    )
    resp = client.post(
        "/items/scan-receipt",
        data={
            "csrf_token": TEST_CSRF_TOKEN,
            "receipt_image": (io.BytesIO(img_bytes), "synthetic_receipt.png"),
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    fields = resp.get_json()["fields"]
    assert fields.get("purchase_date") == "2026-12-10"
    assert fields.get("price") == "1499.99"


def test_scan_receipt_rejects_missing_or_empty_file(client):
    resp_missing = client.post(
        "/items/scan-receipt",
        data={"csrf_token": TEST_CSRF_TOKEN},
        content_type="multipart/form-data",
    )
    assert resp_missing.status_code == 400

    resp_empty = client.post(
        "/items/scan-receipt",
        data={
            "csrf_token": TEST_CSRF_TOKEN,
            "receipt_image": (io.BytesIO(b""), "empty.png"),
        },
        content_type="multipart/form-data",
    )
    assert resp_empty.status_code == 400


def test_scan_receipt_rejects_unsupported_file_type(client):
    resp = client.post(
        "/items/scan-receipt",
        data={
            "csrf_token": TEST_CSRF_TOKEN,
            "receipt_image": (io.BytesIO(b"not an image"), "notes.txt"),
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 415
    assert "Unsupported image type" in resp.get_json()["error"]


def test_scan_receipt_handles_corrupted_unreadable_image(client):
    resp = client.post(
        "/items/scan-receipt",
        data={
            "csrf_token": TEST_CSRF_TOKEN,
            "receipt_image": (io.BytesIO(b"corrupted-not-a-real-png"), "broken.png"),
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 422
    assert "Could not read" in resp.get_json()["error"]


def test_scan_receipt_handles_blank_ocr_result(client, monkeypatch):
    monkeypatch.setattr(receipt_ocr, "extract_text_from_image", lambda _bytes: "   ")
    resp = client.post(
        "/items/scan-receipt",
        data={
            "csrf_token": TEST_CSRF_TOKEN,
            "receipt_image": (io.BytesIO(_make_png_bytes()), "blank.png"),
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 422
    assert "No readable text" in resp.get_json()["error"]


def test_scan_receipt_handles_missing_tesseract_binary(client, monkeypatch):
    import pytesseract

    def _raise_missing(*_args, **_kwargs):
        raise pytesseract.TesseractNotFoundError()

    monkeypatch.setattr(pytesseract, "image_to_string", _raise_missing)
    resp = client.post(
        "/items/scan-receipt",
        data={
            "csrf_token": TEST_CSRF_TOKEN,
            "receipt_image": (io.BytesIO(_make_png_bytes()), "receipt.png"),
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 503
    assert "manually" in resp.get_json()["error"].lower()


def test_scan_receipt_requires_csrf_token(client):
    resp = client.post(
        "/items/scan-receipt",
        data={"receipt_image": (io.BytesIO(_make_png_bytes()), "receipt.png")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 400


# --- Integration tests: POST /items saving purchase + auto-attaching receipt

def test_save_item_auto_attaches_uploaded_receipt_image(client):
    png_bytes = _make_png_bytes(["Receipt"])
    resp = client.post(
        "/items",
        data={
            "csrf_token": TEST_CSRF_TOKEN,
            "name": "Sony Headphones",
            "category": "Electronics",
            "brand": "Sony",
            "model": "WH-1000XM5",
            "purchase_date": "2026-12-10",
            "warranty_months": "24",
            "retailer": "Best Buy",
            "price": "377.99",
            "attach_receipt": "1",
            "receipt_image": (io.BytesIO(png_bytes), "sony_receipt.png"),
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 302
    location = resp.headers["Location"]
    item_id = int(location.rsplit("/", 1)[1])

    docs = list_purchase_documents(item_id)
    assert len(docs) == 1
    assert docs[0]["original_filename"] == "sony_receipt.png"
    assert docs[0]["mime_type"] == "image/png"

    details = client.get(location)
    assert details.status_code == 200
    assert b"sony_receipt.png" in details.data


def test_save_item_skips_receipt_attachment_when_unchecked(client):
    png_bytes = _make_png_bytes(["Receipt"])
    resp = client.post(
        "/items",
        data={
            "csrf_token": TEST_CSRF_TOKEN,
            "name": "Logitech Mouse",
            "category": "Electronics",
            "purchase_date": "2026-12-10",
            "warranty_months": "12",
            "attach_receipt": "0",
            "receipt_image": (io.BytesIO(png_bytes), "mouse_receipt.png"),
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 302
    item_id = int(resp.headers["Location"].rsplit("/", 1)[1])
    assert list_purchase_documents(item_id) == []


def test_save_item_applies_backend_validation_before_storing_receipt(client):
    png_bytes = _make_png_bytes(["Receipt"])
    resp = client.post(
        "/items",
        data={
            "csrf_token": TEST_CSRF_TOKEN,
            "name": "",  # invalid
            "category": "Electronics",
            "purchase_date": "2026-12-10",
            "warranty_months": "12",
            "attach_receipt": "1",
            "receipt_image": (io.BytesIO(png_bytes), "receipt.png"),
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 400
    assert database.list_purchases() == []


def test_save_item_rolls_back_purchase_if_receipt_attachment_invalid(client):
    resp = client.post(
        "/items",
        data={
            "csrf_token": TEST_CSRF_TOKEN,
            "name": "Valid Laptop",
            "category": "Electronics",
            "purchase_date": "2026-12-10",
            "warranty_months": "12",
            "attach_receipt": "1",
            "receipt_image": (io.BytesIO(b"bad"), "malware.exe"),
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 415
    assert database.list_purchases() == []


def test_manual_purchase_entry_without_receipt_still_works(client):
    resp = client.post(
        "/items",
        data={
            "csrf_token": TEST_CSRF_TOKEN,
            "name": "Manual Keyboard",
            "category": "Electronics",
            "purchase_date": "2026-12-10",
            "warranty_months": "12",
        },
    )
    assert resp.status_code == 302
    item_id = int(resp.headers["Location"].rsplit("/", 1)[1])
    assert list_purchase_documents(item_id) == []


# SCRUM-37 integration regressions

@pytest.mark.parametrize("total, expected", [
    ("Total: $1,249.99", "1249.99"),
    ("Grand Total: 1.249,90 EUR", "1249.90"),
    ("Genel Toplam 1.249,90 TL", "1249.90"),
    ("TOPLAM ₺249,50", "249.50"),
    ("Total $30.00\nAmount Paid: £25.00", "30.00"),
    ("Price $30.00\nTotal paid USD 25.00", None),  # Price and a payment with a remaining balance.
])
def test_final_total_beats_later_financial_lines(total, expected):
    text = (
        f"Subtotal $123.45\n{total}\nTax Total $11.50\nTotal VAT 1,50 EUR\n"
        "Toplam KDV 8,99 TL\nTotal savings $17.00\nTotal discount $4.00\n"
        "Cash tendered $2000.00\nChange $15.99\nVisa $50.00\nSubtotal $85.00\nBalance due $3.99"
    )
    fields = receipt_ocr.parse_receipt_text(text)
    if expected is None:
        assert "price" not in fields
    else:
        assert fields["price"] == expected


@pytest.mark.parametrize("text, expected", [
    ("Total: $377.99\nPaid: $100.00\nBalance Due: $277.99", "377.99"),
    ("Deposit $99.00\nAmount paid $99.00\nAmount due $60.00\nTotal $159.00", "159.00"),
    ("Total $320.00\nTax $20.00\nGrand Total $340.00\nTotal paid $100.00", "340.00"),
    ("Subtotal $90.00\nDiscount $10.00\nTax $1.00\nTotal $81.00\nSavings $10.00", "81.00"),
    ("Total $60.00\nCash $100.00\nChange $40.00\nBalance due $0.00", "60.00"),
    ("Paid $18.00\nBalance Due $0.00", "18.00"),
    ("Amount paid $43.00\nRemaining balance $0.00", "43.00"),
    ("Total Paid 24,95 EUR\nPaid in full", "24.95"),
    ("Paid in full: $19.99", "19.99"),
    ("Keyboard $32.00\nAmount paid $32.00", "32.00"),
    ("Order total $25.00\nOrder total $25.00\nPayment $5.00", "25.00"),
])
def test_purchase_cost_is_distinct_from_payment_and_balance(text, expected):
    assert receipt_ocr.parse_receipt_text(text)["price"] == expected


@pytest.mark.parametrize("text", [
    "Paid $100.00\nBalance due $277.99",
    "Paid $100.00",
    "Amount paid $100.00\nAmount due $200.00\nTax $12.00",
    "Balance Due $80.00",
    "Deposit: $50.00",
    "Down payment $15.00\nRemaining $15.00",
    "Partial payment\nPaid $25.00\nBalance $0.00",
    "Paid in full: $50.00\nOutstanding balance: $15.00",
    "Total due $50.00\nPaid $20.00",
    "Paid $20.00\nPaid $40.00\nBalance due $0.00",
    "Grand Total $40.00\nGrand Total $90.00\nTotal paid $90.00\nPaid in full",
    "Total $33.00\nTotal $42.00\nPaid $33.00\nBalance $0.00",
    "Subtotal $100.00\nTaxes $5.00\nTotal savings $15.00\nDiscount $2.00",
])
def test_unreliable_payments_and_conflicting_totals_need_review(text):
    assert "price" not in receipt_ocr.parse_receipt_text(text)


@pytest.mark.parametrize("text, expected", [
    ("Warranty:\n\n24 months", 24),
    ("Warranty -\n2 years", 24),
    ("Garanti:\n12 ay", 12),
])
def test_duration_on_next_line_after_warranty_label(text, expected):
    assert receipt_ocr.parse_receipt_text(text)["warranty_months"] == expected


@pytest.mark.parametrize("text", [
    "24 months", "Warranty:\nPayment plan: 24 months", "Warranty:\n24 months financing",
    "Warranty:\nOther terms\n24 months", "Warranty: 1024 months", "Warranty:\n0 months",
])
def test_no_warranty_guess_from_unrelated_or_invalid_duration(text):
    assert "warranty_months" not in receipt_ocr.parse_receipt_text(text)


@pytest.mark.parametrize("text", [
    "Tax Total $8.00\nVAT $1.10\nKDV TOPLAM 5,90 TL",
    "Total Savings $20.00\nDiscounted Price $23.00\nTaxable Amount $24.00",
    "Cash $100.00\nTendered $200.00\nChange $15.00\nPayment $20.00",
    "Total $22.50\nTotal $44.00",
    "Monitor $100.00\nKeyboard $30.00",
    "Monitor $100.00\nTax $5.00",
    "Total $30.00 $35.00",
    "Discount -$32.00",
    "Total: -$24.90",
])
def test_ambiguous_or_irrelevant_money_does_not_set_price(text):
    assert "price" not in receipt_ocr.parse_receipt_text(text)


def test_contact_information_is_not_product_evidence():
    fields = receipt_ocr.parse_receipt_text("Apple Store\nPhone: 123456\nDate: 02/03/2026")
    assert fields == {"retailer": "Apple Store", "purchase_date": "2026-03-02"}


def test_supported_turkish_warranty_and_single_item_price():
    fields = receipt_ocr.parse_receipt_text("Teknosa\nSamsung TV 2.399,00 TL\nGaranti: 2 yıl")
    assert fields["price"] == "2399.00"
    assert fields["warranty_months"] == 24


# A synthetic 1x1 grayscale PNG keeps request and storage tests independent
# of drawing libraries. Validation tests below exercise Pillow itself.
PNG = b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAAAAAA6fptVAAAACklEQVR4nGP4DwABAQEAsTj2FAAAAABJRU5ErkJggg=="
)
PURCHASE = {
    "csrf_token": TEST_CSRF_TOKEN, "name": "New Laptop", "category": "Electronics",
    "purchase_date": "2026-12-10", "warranty_months": "12", "price": "99.99",
}


def _scan(client, content=PNG, filename="receipt.png", mime="image/png", token=TEST_CSRF_TOKEN):
    return client.post("/items/scan-receipt", data={
        "csrf_token": token, "receipt_image": (io.BytesIO(content), filename, mime),
    })


def _assert_no_writes():
    assert database.list_purchases() == []
    with closing(database.get_connection()) as connection:
        assert connection.execute("SELECT count(*) FROM documents").fetchone()[0] == 0
    assert list(Path(app.config["UPLOAD_FOLDER"]).iterdir()) == []


@pytest.mark.parametrize("content, filename, mime, status", [
    (PNG, "fake.jpg", "image/jpeg", 415),
    (PNG, "receipt.png", "image/webp", 415),
    (PNG[:-18], "receipt.png", "image/png", 422),
    (b"%PDF-1.4", "receipt.png", "image/png", 422),
])
def test_scan_checks_file_contents_before_ocr(client, monkeypatch, content, filename, mime, status):
    monkeypatch.setattr(receipt_ocr, "extract_text_from_image", lambda _: pytest.fail("OCR called"))
    response = _scan(client, content, filename, mime)
    assert response.status_code == status
    assert response.get_json()["error"]
    _assert_no_writes()


@pytest.mark.parametrize("fmt, extension", [("PNG", "png"), ("JPEG", "jpg"), ("WEBP", "webp")])
def test_valid_receipt_formats_preserve_stream_position(fmt, extension):
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (30, 20), "white").save(buf, format=fmt)
    buf.seek(3)
    assert receipt_ocr.validate_receipt_image(FileStorage(buf, f"receipt.{extension}")) == buf.getvalue()
    assert buf.tell() == 3


@pytest.mark.parametrize("limit", ["side", "pixels", "warning", "bomb"])
def test_rejects_large_dimensions_and_pillow_bombs(client, monkeypatch, limit):
    from PIL import Image

    # A 10x10 photo and tiny local thresholds exercise both Pillow conditions.
    if limit == "side":
        monkeypatch.setattr(receipt_ocr, "MAX_IMAGE_SIDE", 9)
    elif limit == "pixels":
        monkeypatch.setattr(receipt_ocr, "MAX_IMAGE_PIXELS", 99)
    else:
        monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 80 if limit == "warning" else 40)
    response = _scan(client, _make_png_bytes(size=(10, 10)))
    assert response.status_code == 413
    assert "dimensions" in response.get_json()["error"]
    _assert_no_writes()


@pytest.mark.parametrize("width, height", [(1, 8192), (4000, 3000), (900, 360), (8192, 1)])
def test_preprocessing_caps_extreme_aspect_ratios_and_upscaling(width, height):
    w, h = receipt_ocr._ocr_size(width, height)
    assert 1 <= w <= 2 * width and 1 <= h <= 2 * height
    assert w * h <= receipt_ocr.MAX_OCR_PIXELS
    assert max(w, h) <= receipt_ocr.MAX_OCR_SIDE


def test_receipt_size_limits(client, monkeypatch):
    with pytest.raises(receipt_ocr.ReceiptOCRError) as exc:
        receipt_ocr.validate_receipt_image(FileStorage(io.BytesIO(PNG), "test.png"), max_bytes=32)
    assert exc.value.status_code == 413
    monkeypatch.setitem(app.config, "MAX_CONTENT_LENGTH", 1024)
    response = _scan(client, b"x" * 2048)
    assert response.status_code == 413 and "too large" in response.get_json()["error"]
    response = client.post("/items", data={
        **PURCHASE, "receipt_image": (io.BytesIO(b"x" * 2048), "big.png"),
    })
    assert response.status_code == 413 and b"smaller receipt" in response.data
    _assert_no_writes()


@pytest.mark.parametrize("failure, status, message", [
    (RuntimeError("Tesseract process timeout"), 504, "timed out"),
    (RuntimeError("internal engine details"), 503, "OCR failed"),
    (OSError("private file path"), 503, "OCR failed"),
])
def test_engine_failure_and_timeout_are_safe(failure, status, message):
    engine = Mock(TesseractNotFoundError=FileNotFoundError)
    engine.image_to_string.side_effect = failure
    with pytest.raises(receipt_ocr.ReceiptOCRError) as exc:
        receipt_ocr._recognize(object(), engine)
    assert engine.image_to_string.call_args.kwargs["timeout"] == 15
    assert exc.value.status_code == status
    assert message in str(exc.value) and str(failure) not in str(exc.value)


def test_scan_guards_run_before_ocr(client, monkeypatch):
    monkeypatch.setattr(receipt_ocr, "scan_receipt_file", lambda _: pytest.fail("OCR invoked"))
    assert _scan(client, token="wrong").status_code == 400
    with client.session_transaction() as session:
        session.pop("user_id")
    response = _scan(client)
    assert response.status_code == 303 and response.location.endswith("/login")
    _assert_no_writes()


def test_scan_alone_never_persists_and_reports_unrecognized_text(client, monkeypatch):
    monkeypatch.setattr(receipt_ocr, "extract_text_from_image", lambda _: "unrecognized text")
    response = _scan(client)
    assert response.status_code == 422
    assert "no purchase details" in response.get_json()["error"]
    monkeypatch.setattr(receipt_ocr, "extract_text_from_image", lambda _: "Total $22.00")
    response = _scan(client)
    assert response.status_code == 200
    assert response.get_json()["fields"] == {"price": "22.00"}
    assert response.cache_control.no_store
    _assert_no_writes()


def test_scanner_is_labeled_and_add_only(client):
    response = client.get("/items/new")
    assert b'for="receipt_image"' in response.data
    assert b'id="remove-receipt"' in response.data
    assert b'id="receipt-camera"' in response.data
    assert b'aria-live="polite"' in response.data
    created = client.post("/items", data=PURCHASE)
    edit = client.get(f"{created.location}/edit")
    assert edit.status_code == 200
    assert b"receipt_image" not in edit.data and b"multipart/form-data" not in edit.data
    assert b"<legend>Product Details</legend>" in edit.data
    assert b"<legend>Purchase and Warranty</legend>" in edit.data


@pytest.mark.parametrize("attach", ["0", "1"])
def test_invalid_purchase_preserves_fields_and_attachment_preference(client, monkeypatch, attach):
    monkeypatch.setattr("app.validate_receipt_image", lambda _: pytest.fail("premature validation"))
    response = client.post("/items", data={
        **PURCHASE, "warranty_months": "0", "attach_receipt": ["0", attach],
        "receipt_image": (io.BytesIO(PNG), "receipt.png"),
    })
    assert response.status_code == 400
    assert b'value="New Laptop"' in response.data and b'value="99.99"' in response.data
    checkbox = response.data.split(b'id="attach_receipt"', 1)[1].split(b">", 1)[0]
    assert (b"checked" in checkbox) == (attach == "1")
    assert b"Select the receipt again" in response.data
    _assert_no_writes()


def test_retry_requires_reselection_or_explicit_opt_out(client):
    data = {**PURCHASE, "attach_receipt": "1", "receipt_retry": "1"}
    assert client.post("/items", data=data).status_code == 400
    _assert_no_writes()
    response = client.post("/items", data={
        **data, "attach_receipt": "0", "receipt_image": (io.BytesIO(b"bad"), "invalid.png"),
    })
    assert response.status_code == 302
    assert len(database.list_purchases()) == 1
    assert database.list_documents(database.list_purchases()[0]["id"]) == []
    assert list(Path(app.config["UPLOAD_FOLDER"]).iterdir()) == []


def test_save_rejects_corrupt_receipt_without_prior_scan(client):
    response = client.post("/items", data={
        **PURCHASE, "receipt_image": (io.BytesIO(b"not an image"), "fake.png"),
    })
    assert response.status_code == 422 and b"Could not read" in response.data
    assert b'value="New Laptop"' in response.data and b"Select the receipt again" in response.data
    _assert_no_writes()


def test_receipt_is_owned_viewable_and_downloadable(client, login):
    other = app.test_client()
    other_id = login(other, "other@example.com")
    response = client.post("/items", data={
        **PURCHASE, "user_id": str(other_id), "purchase_id": "99",
        "receipt_image": (io.BytesIO(PNG), "../../example.png"),
    })
    assert response.status_code == 302
    purchase_id = int(response.location.rsplit("/", 1)[1])
    [doc] = database.list_documents(purchase_id)
    assert doc["original_filename"] == "example.png"
    assert database.get_document_for_user(doc["id"], other_id) is None
    assert other.get(f"/items/{purchase_id}/documents").status_code == 404
    for suffix, mode in [("", "inline"), ("?download=1", "attachment")]:
        path = f"/documents/{doc['id']}{suffix}"
        with client.get(path) as served:
            assert served.status_code == 200 and served.data == PNG
            assert served.headers["Content-Disposition"].startswith(mode)
            assert served.mimetype == "image/png"
        assert other.get(path).status_code == 404


@pytest.mark.parametrize("failure", ["partial_write", "document_insert", "collision"])
def test_storage_failure_reverts_only_new_work(client, monkeypatch, failure):
    # Isolate storage from decoding. The real validator is exercised separately.
    monkeypatch.setattr("app.validate_receipt_image", lambda upload: PNG)
    uploads = Path(app.config["UPLOAD_FOLDER"])
    original = client.post("/items", data={
        **PURCHASE, "receipt_image": (io.BytesIO(PNG), "first.png"),
    })
    assert original.status_code == 302
    [purchase] = database.list_purchases()
    [doc] = database.list_documents(purchase["id"])
    existing = uploads / doc["stored_filename"]
    if failure == "partial_write":
        def partial_write(self, output):
            output.write(b"partial")
            raise OSError("private disk error")

        monkeypatch.setattr(FileStorage, "save", partial_write)
    elif failure == "document_insert":
        # Fail only the second INSERT, after the file and purchase have been written.
        with closing(database.get_connection()) as connection:
            connection.execute("""
                CREATE TRIGGER fail_document BEFORE INSERT ON documents
                BEGIN SELECT RAISE(ABORT, 'private database error'); END
            """)
    else:
        monkeypatch.setattr("document_upload.uuid.uuid4", lambda: Mock(hex=existing.stem))

    response = client.post("/items", data={
        **PURCHASE, "name": "Second item", "receipt_image": (io.BytesIO(PNG), "second.png"),
    })
    assert response.status_code == 503
    assert b"private" not in response.data and b"Second item" in response.data
    assert b"Select the receipt again" in response.data
    assert database.list_purchases() == [purchase]
    assert database.list_documents(purchase["id"]) == [doc]
    with closing(database.get_connection()) as connection:
        assert connection.execute("SELECT count(*) FROM documents").fetchone()[0] == 1
    assert list(uploads.iterdir()) == [existing]
    assert existing.read_bytes() == PNG
