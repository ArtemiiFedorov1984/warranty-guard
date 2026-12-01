"""Tests for document listing, inline viewing, and downloading (SCRUM-19)."""

from flask import Flask
import pytest

import database
from document_view import document_view_bp


@pytest.fixture
def view_app(tmp_path, monkeypatch):
    """Create an isolated Flask test app with temporary SQLite DB and upload dir."""
    db_path = tmp_path / "test_view.sqlite3"
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()

    monkeypatch.setattr(database, "DATABASE_PATH", db_path)
    database.init_db()

    test_app = Flask(__name__)
    test_app.config["TESTING"] = True
    test_app.config["UPLOAD_FOLDER"] = str(upload_dir)
    test_app.register_blueprint(document_view_bp)
    return test_app, upload_dir


@pytest.fixture
def purchase_with_docs(view_app):
    """Create two purchases and attach sample stored files to the first."""
    _, upload_dir = view_app
    purchase_id = database.create_purchase(
        {
            "name": "4K Monitor",
            "category": "Displays",
            "purchase_date": "2026-05-10",
            "warranty_months": 36,
        }
    )
    other_id = database.create_purchase(
        {
            "name": "USB Hub",
            "category": "Accessories",
            "purchase_date": "2026-05-12",
            "warranty_months": 12,
        }
    )

    (upload_dir / "stored_receipt.pdf").write_bytes(b"%PDF-1.4 receipt bytes")
    (upload_dir / "stored_card.png").write_bytes(b"\x89PNG\r\n\x1a\npngbytes")

    doc1_id = database.create_document(
        {
            "purchase_id": purchase_id,
            "original_filename": "monitor_receipt.pdf",
            "stored_filename": "stored_receipt.pdf",
            "mime_type": "application/pdf",
        }
    )
    doc2_id = database.create_document(
        {
            "purchase_id": purchase_id,
            "original_filename": "warranty_card.png",
            "stored_filename": "stored_card.png",
            "mime_type": "image/png",
        }
    )
    return purchase_id, other_id, doc1_id, doc2_id


def test_list_documents_json_for_purchase(view_app, purchase_with_docs):
    test_app, _ = view_app
    purchase_id, other_id, doc1_id, doc2_id = purchase_with_docs
    client = test_app.test_client()

    response = client.get(f"/items/{purchase_id}/documents")
    assert response.status_code == 200
    body = response.get_json()
    assert body["purchase_id"] == purchase_id
    assert [doc["id"] for doc in body["documents"]] == [doc1_id, doc2_id]

    empty_resp = client.get(f"/items/{other_id}/documents")
    assert empty_resp.status_code == 200
    assert empty_resp.get_json()["documents"] == []


def test_list_documents_html_fragment(view_app, purchase_with_docs):
    test_app, _ = view_app
    purchase_id, other_id, doc1_id, _ = purchase_with_docs
    client = test_app.test_client()

    response = client.get(f"/items/{purchase_id}/documents?format=html")
    assert response.status_code == 200
    assert b"monitor_receipt.pdf" in response.data
    assert f"/documents/{doc1_id}".encode() in response.data

    empty_resp = client.get(f"/items/{other_id}/documents?format=html")
    assert empty_resp.status_code == 200
    assert b"No documents attached yet." in empty_resp.data


def test_list_documents_missing_purchase_returns_404(view_app):
    test_app, _ = view_app
    client = test_app.test_client()

    response = client.get("/items/9999/documents")
    assert response.status_code == 404


def test_view_document_inline_serves_file_and_mime_type(view_app, purchase_with_docs):
    test_app, _ = view_app
    _, _, doc1_id, _ = purchase_with_docs
    client = test_app.test_client()

    response = client.get(f"/documents/{doc1_id}")
    assert response.status_code == 200
    assert response.data == b"%PDF-1.4 receipt bytes"
    assert response.mimetype == "application/pdf"
    assert "inline" in response.headers.get("Content-Disposition", "")
    assert response.headers.get("X-Content-Type-Options") == "nosniff"


def test_download_document_sets_attachment_and_original_filename(view_app, purchase_with_docs):
    test_app, _ = view_app
    _, _, _, doc2_id = purchase_with_docs
    client = test_app.test_client()

    response = client.get(f"/documents/{doc2_id}?download=1")
    assert response.status_code == 200
    assert response.data == b"\x89PNG\r\n\x1a\npngbytes"
    assert response.mimetype == "image/png"
    disposition = response.headers.get("Content-Disposition", "")
    assert "attachment" in disposition
    assert "warranty_card.png" in disposition


def test_view_missing_document_record_returns_404(view_app):
    test_app, _ = view_app
    client = test_app.test_client()

    response = client.get("/documents/9999")
    assert response.status_code == 404


def test_view_document_missing_from_disk_returns_404(view_app, purchase_with_docs):
    test_app, upload_dir = view_app
    _, _, doc1_id, _ = purchase_with_docs
    (upload_dir / "stored_receipt.pdf").unlink()
    client = test_app.test_client()

    response = client.get(f"/documents/{doc1_id}")
    assert response.status_code == 404


def test_view_document_blocks_path_traversal(view_app, tmp_path):
    test_app, _ = view_app
    outside_file = tmp_path / "secret.txt"
    outside_file.write_text("top secret", encoding="utf-8")

    purchase_id = database.create_purchase(
        {
            "name": "Router",
            "category": "Networking",
            "purchase_date": "2026-05-01",
            "warranty_months": 12,
        }
    )
    evil_doc_id = database.create_document(
        {
            "purchase_id": purchase_id,
            "original_filename": "secret.txt",
            "stored_filename": "../secret.txt",
            "mime_type": "text/plain",
        }
    )

    client = test_app.test_client()
    response = client.get(f"/documents/{evil_doc_id}")
    assert response.status_code == 404
