"""Automated tests for SCRUM-37: Scan Purchase Receipt and Auto-Fill Purchase Details."""

from __future__ import annotations

import io
import shutil

from PIL import Image, ImageDraw, ImageFont
import pytesseract
import pytest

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
    app.config["TESTING"] = True

    c = app.test_client()
    login(c, "scanner@example.com")
    return c


def _make_png_bytes(lines: list[str] | None = None, size: tuple[int, int] = (700, 360)) -> bytes:
    """Create a synthetic PNG receipt image in memory."""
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
