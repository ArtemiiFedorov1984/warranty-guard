"""Tests for document upload validation, storage, and route (SCRUM-18)."""

import io
from pathlib import Path

from flask import Flask
import pytest

import database
from document_upload import document_upload_bp


@pytest.fixture
def upload_app(tmp_path, monkeypatch):
    """Create an isolated Flask test app with temporary SQLite DB and upload dir."""
    db_path = tmp_path / "test_upload.sqlite3"
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()

    monkeypatch.setattr(database, "DATABASE_PATH", db_path)
    database.init_db()

    test_app = Flask(__name__)
    test_app.config["TESTING"] = True
    test_app.config["UPLOAD_FOLDER"] = str(upload_dir)
    test_app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
    test_app.register_blueprint(document_upload_bp)
    return test_app, upload_dir


@pytest.fixture
def purchase_id(upload_app):
    """Insert a sample purchase and return its id."""
    return database.create_purchase(
        {
            "name": "Mechanical Keyboard",
            "category": "Peripherals",
            "purchase_date": "2026-04-01",
            "warranty_months": 24,
        }
    )


def test_upload_valid_pdf_json_response(upload_app, purchase_id):
    test_app, upload_dir = upload_app
    client = test_app.test_client()

    payload = {"document": (io.BytesIO(b"%PDF-1.4 sample receipt"), "receipt.pdf", "application/pdf")}
    response = client.post(
        f"/items/{purchase_id}/documents",
        data=payload,
        content_type="multipart/form-data",
        headers={"Accept": "application/json"},
    )

    assert response.status_code == 201
    body = response.get_json()
    assert body["purchase_id"] == purchase_id
    assert body["original_filename"] == "receipt.pdf"
    assert body["mime_type"] == "application/pdf"
    assert body["stored_filename"].endswith(".pdf")

    saved_file = upload_dir / body["stored_filename"]
    assert saved_file.is_file()
    assert saved_file.read_bytes() == b"%PDF-1.4 sample receipt"

    stored_docs = database.list_documents(purchase_id)
    assert len(stored_docs) == 1
    assert stored_docs[0]["id"] == body["id"]


def test_upload_html_form_redirects_to_item_detail(upload_app, purchase_id):
    test_app, upload_dir = upload_app
    client = test_app.test_client()

    payload = {"document": (io.BytesIO(b"\x89PNG\r\n\x1a\npngdata"), "warranty.png", "image/png")}
    response = client.post(
        f"/items/{purchase_id}/documents",
        data=payload,
        content_type="multipart/form-data",
    )

    assert response.status_code == 303
    assert response.headers["Location"].endswith(f"/items/{purchase_id}")

    docs = database.list_documents(purchase_id)
    assert len(docs) == 1
    assert (upload_dir / docs[0]["stored_filename"]).is_file()


def test_upload_missing_purchase_returns_404_and_writes_no_file(upload_app):
    test_app, upload_dir = upload_app
    client = test_app.test_client()

    payload = {"document": (io.BytesIO(b"%PDF-1.4"), "receipt.pdf", "application/pdf")}
    response = client.post(
        "/items/9999/documents",
        data=payload,
        content_type="multipart/form-data",
        headers={"Accept": "application/json"},
    )

    assert response.status_code == 404
    assert list(upload_dir.iterdir()) == []


def test_upload_without_file_returns_400(upload_app, purchase_id):
    test_app, upload_dir = upload_app
    client = test_app.test_client()

    response = client.post(
        f"/items/{purchase_id}/documents",
        data={},
        content_type="multipart/form-data",
        headers={"Accept": "application/json"},
    )

    assert response.status_code == 400
    assert database.list_documents(purchase_id) == []
    assert list(upload_dir.iterdir()) == []


@pytest.mark.parametrize("filename", ["malware.exe", "notes.txt", "page.html", "noextension"])
def test_upload_disallowed_extension_returns_415(upload_app, purchase_id, filename):
    test_app, upload_dir = upload_app
    client = test_app.test_client()

    payload = {"document": (io.BytesIO(b"some content"), filename)}
    response = client.post(
        f"/items/{purchase_id}/documents",
        data=payload,
        content_type="multipart/form-data",
        headers={"Accept": "application/json"},
    )

    assert response.status_code == 415
    assert database.list_documents(purchase_id) == []
    assert list(upload_dir.iterdir()) == []


def test_upload_mismatched_mime_type_returns_415(upload_app, purchase_id):
    test_app, upload_dir = upload_app
    client = test_app.test_client()

    payload = {"document": (io.BytesIO(b"<html>bad</html>"), "receipt.pdf", "text/html")}
    response = client.post(
        f"/items/{purchase_id}/documents",
        data=payload,
        content_type="multipart/form-data",
        headers={"Accept": "application/json"},
    )

    assert response.status_code == 415
    assert database.list_documents(purchase_id) == []
    assert list(upload_dir.iterdir()) == []


def test_upload_empty_file_returns_400(upload_app, purchase_id):
    test_app, upload_dir = upload_app
    client = test_app.test_client()

    payload = {"document": (io.BytesIO(b""), "empty.pdf", "application/pdf")}
    response = client.post(
        f"/items/{purchase_id}/documents",
        data=payload,
        content_type="multipart/form-data",
        headers={"Accept": "application/json"},
    )

    assert response.status_code == 400
    assert database.list_documents(purchase_id) == []
    assert list(upload_dir.iterdir()) == []


def test_upload_oversized_file_returns_413(upload_app, purchase_id):
    test_app, upload_dir = upload_app
    test_app.config["MAX_CONTENT_LENGTH"] = 32
    client = test_app.test_client()

    payload = {"document": (io.BytesIO(b"x" * 128), "big.pdf", "application/pdf")}
    response = client.post(
        f"/items/{purchase_id}/documents",
        data=payload,
        content_type="multipart/form-data",
        headers={"Accept": "application/json"},
    )

    assert response.status_code == 413
    assert database.list_documents(purchase_id) == []
    assert list(upload_dir.iterdir()) == []


def test_upload_sanitizes_path_traversal_filename(upload_app, purchase_id):
    test_app, upload_dir = upload_app
    client = test_app.test_client()

    payload = {"document": (io.BytesIO(b"jpegbytes"), "../../secret/photo.jpeg", "image/jpeg")}
    response = client.post(
        f"/items/{purchase_id}/documents",
        data=payload,
        content_type="multipart/form-data",
        headers={"Accept": "application/json"},
    )

    assert response.status_code == 201
    body = response.get_json()
    assert "/" not in body["original_filename"]
    assert "\\" not in body["original_filename"]
    saved = Path(upload_dir / body["stored_filename"]).resolve()
    assert saved.parent == upload_dir.resolve()


def test_upload_cleans_up_disk_file_if_db_insert_fails(upload_app, purchase_id, monkeypatch):
    test_app, upload_dir = upload_app
    client = test_app.test_client()

    def failing_insert(_data):
        raise RuntimeError("Simulated DB failure")

    monkeypatch.setattr(database, "create_document", failing_insert)

    payload = {"document": (io.BytesIO(b"%PDF-1.4"), "receipt.pdf", "application/pdf")}
    with pytest.raises(RuntimeError, match="Simulated DB failure"):
        client.post(
            f"/items/{purchase_id}/documents",
            data=payload,
            content_type="multipart/form-data",
            headers={"Accept": "application/json"},
        )

    assert list(upload_dir.iterdir()) == []


def test_upload_duplicate_original_filenames_do_not_overwrite(upload_app, purchase_id):
    test_app, upload_dir = upload_app
    client = test_app.test_client()

    first_resp = client.post(
        f"/items/{purchase_id}/documents",
        data={"document": (io.BytesIO(b"%PDF-1.4 first"), "receipt.pdf", "application/pdf")},
        content_type="multipart/form-data",
        headers={"Accept": "application/json"},
    )
    second_resp = client.post(
        f"/items/{purchase_id}/documents",
        data={"document": (io.BytesIO(b"%PDF-1.4 second"), "receipt.pdf", "application/pdf")},
        content_type="multipart/form-data",
        headers={"Accept": "application/json"},
    )

    assert first_resp.status_code == 201
    assert second_resp.status_code == 201
    first_doc = first_resp.get_json()
    second_doc = second_resp.get_json()

    assert first_doc["original_filename"] == "receipt.pdf"
    assert second_doc["original_filename"] == "receipt.pdf"
    assert first_doc["stored_filename"] != second_doc["stored_filename"]
    assert (upload_dir / first_doc["stored_filename"]).read_bytes() == b"%PDF-1.4 first"
    assert (upload_dir / second_doc["stored_filename"]).read_bytes() == b"%PDF-1.4 second"
    assert len(database.list_documents(purchase_id)) == 2
