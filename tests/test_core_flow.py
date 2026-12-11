"""Core-flow integration tests for Warranty Guard (SCRUM-30).

Tests the currently merged core components without modifying shared application
files owned by Developers 1-4. Uses isolated temporary SQLite files via
``monkeypatch`` so ``instance/`` is never touched.

Note: Full HTTP purchase-creation, detail-page, and warranty-calculation tests
can be added here once SCRUM-28 (purchase routes), SCRUM-20/21 (warranty.py),
and SCRUM-29 (integration/core-flow) are merged into ``main``.
"""

from contextlib import closing
import io
from pathlib import Path
import sqlite3

import pytest

from app import app
import database


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    """Point database helpers to a fresh temporary SQLite database."""
    db_path = tmp_path / "core_flow_test.sqlite3"
    monkeypatch.setattr(database, "DATABASE_PATH", db_path)
    database.init_db()
    return db_path


@pytest.fixture
def client(isolated_db, login):
    """Return a signed-in Flask test client backed by an isolated database."""
    app.config["TESTING"] = True
    with app.test_client() as test_client:
        test_client.user_id = login(test_client)  # SCRUM-14: login required
        yield test_client


def test_app_health_and_configuration(client):
    """Health check and upload limits match the shared app contract."""
    response = client.get("/health")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}

    assert app.config["MAX_CONTENT_LENGTH"] == 5 * 1024 * 1024
    assert Path(app.config["UPLOAD_FOLDER"]).name == "uploads"


def test_dashboard_route_renders_app_shell(client):
    """Dashboard endpoint responds 200 with Warranty Guard page content."""
    response = client.get("/")
    assert response.status_code == 200
    assert b"Warranty Guard" in response.data
    assert b"My Purchases" in response.data


def test_core_purchase_lifecycle(isolated_db):
    """Purchases can be created, listed newest-first, and fetched by id."""
    assert database.list_purchases() == []

    first_id = database.create_purchase(
        {
            "name": "Wireless Mouse",
            "category": "Electronics",
            "brand": "Logitech",
            "model": "MX Master 3S",
            "purchase_date": "2026-01-15",
            "warranty_months": 24,
            "retailer": "TechStore",
            "price": 99.99,
        }
    )
    second_id = database.create_purchase(
        {
            "name": "Coffee Grinder",
            "category": "Appliances",
            "purchase_date": "2026-06-01",
            "warranty_months": 12,
        }
    )

    purchases = database.list_purchases()
    assert [item["id"] for item in purchases] == [second_id, first_id]

    first = database.get_purchase(first_id)
    assert first is not None
    assert first["name"] == "Wireless Mouse"
    assert first["brand"] == "Logitech"
    assert first["price"] == 99.99

    second = database.get_purchase(second_id)
    assert second is not None
    assert second["brand"] is None
    assert second["price"] is None

    assert database.get_purchase(99999) is None


@pytest.mark.parametrize(
    "invalid_payload",
    [
        {"name": "Item", "category": "Tech", "purchase_date": "2026-01-01", "warranty_months": 0},
        {"name": "Item", "category": "Tech", "purchase_date": "2026-01-01", "warranty_months": -6},
        {"category": "Tech", "purchase_date": "2026-01-01", "warranty_months": 12},
        {"name": "Item", "purchase_date": "2026-01-01", "warranty_months": 12},
    ],
)
def test_core_purchase_rejects_invalid_records_atomically(isolated_db, invalid_payload):
    """Invalid purchases fail at the DB constraint layer without leaving rows."""
    with pytest.raises(sqlite3.IntegrityError):
        database.create_purchase(invalid_payload)
    assert database.list_purchases() == []


def test_core_purchase_and_document_cascade_flow(isolated_db):
    """Documents link to a purchase and are removed if the purchase is deleted."""
    purchase_id = database.create_purchase(
        {
            "name": "Laptop",
            "category": "Computers",
            "purchase_date": "2026-03-10",
            "warranty_months": 36,
        }
    )
    other_id = database.create_purchase(
        {
            "name": "Monitor",
            "category": "Computers",
            "purchase_date": "2026-03-11",
            "warranty_months": 24,
        }
    )

    doc1_id = database.create_document(
        {
            "purchase_id": purchase_id,
            "original_filename": "invoice.pdf",
            "stored_filename": "uuid1_invoice.pdf",
            "mime_type": "application/pdf",
        }
    )
    doc2_id = database.create_document(
        {
            "purchase_id": purchase_id,
            "original_filename": "warranty_card.png",
            "stored_filename": "uuid2_warranty_card.png",
            "mime_type": "image/png",
        }
    )
    other_doc_id = database.create_document(
        {
            "purchase_id": other_id,
            "original_filename": "monitor.pdf",
            "stored_filename": "uuid3_monitor.pdf",
            "mime_type": "application/pdf",
        }
    )

    docs = database.list_documents(purchase_id)
    assert [doc["id"] for doc in docs] == [doc1_id, doc2_id]
    assert database.get_document(doc1_id)["original_filename"] == "invoice.pdf"

    with closing(database.get_connection()) as conn:
        with conn:
            conn.execute("DELETE FROM purchases WHERE id = ?", (purchase_id,))

    assert database.list_documents(purchase_id) == []
    assert database.get_document(doc1_id) is None
    assert database.get_document(doc2_id) is None
    assert database.get_document(other_doc_id) is not None

def test_end_to_end_document_upload_view_and_download(client, tmp_path, monkeypatch):
    """Full HTTP flow: item details -> upload -> list -> inline view -> download."""
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER", str(upload_dir))

    purchase_id = database.create_purchase(
        {
            "name": "Monitor",
            "category": "Electronics",
            "purchase_date": "2026-02-01",
            "warranty_months": 24,
        },
        user_id=client.user_id,  # SCRUM-14: only the owner may open it
    )

    details_resp = client.get(f"/items/{purchase_id}")
    assert details_resp.status_code == 200
    assert b"No documents attached yet." in details_resp.data

    pdf_bytes = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF"
    upload_resp = client.post(
        f"/items/{purchase_id}/documents",
        data={
            "document": (io.BytesIO(pdf_bytes), "receipt.pdf"),
            "csrf_token": "test-csrf-token",  # SCRUM-14 CSRF protection
        },
        content_type="multipart/form-data",
    )
    assert upload_resp.status_code == 303
    assert upload_resp.headers["Location"].endswith(f"/items/{purchase_id}")

    docs = database.list_documents(purchase_id)
    assert len(docs) == 1
    doc_id = docs[0]["id"]

    updated_details_resp = client.get(f"/items/{purchase_id}")
    assert updated_details_resp.status_code == 200
    assert b"receipt.pdf" in updated_details_resp.data
    assert f"/documents/{doc_id}".encode() in updated_details_resp.data

    view_resp = client.get(f"/documents/{doc_id}")
    assert view_resp.status_code == 200
    assert view_resp.data == pdf_bytes
    assert view_resp.headers["X-Content-Type-Options"] == "nosniff"

    download_resp = client.get(f"/documents/{doc_id}?download=1")
    assert download_resp.status_code == 200
    assert download_resp.data == pdf_bytes
    assert "attachment" in download_resp.headers.get("Content-Disposition", "").lower()


def test_html_upload_rejects_invalid_empty_and_oversized_files_with_ui_error(
    client, tmp_path, monkeypatch
):
    """SCRUM-31: invalid HTML form uploads show a clear UI error and write nothing."""
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER", str(upload_dir))

    purchase_id = database.create_purchase(
        {
            "name": "Laptop",
            "category": "Electronics",
            "purchase_date": "2026-02-10",
            "warranty_months": 24,
        },
        user_id=client.user_id,
    )

    bad_type = client.post(
        f"/items/{purchase_id}/documents",
        data={
            "document": (io.BytesIO(b"plain text"), "notes.txt"),
            "csrf_token": "test-csrf-token",
        },
        content_type="multipart/form-data",
    )
    assert bad_type.status_code == 415
    bad_type_body = bad_type.get_data(as_text=True)
    assert 'role="alert"' in bad_type_body
    assert "Unsupported file type" in bad_type_body

    empty_file = client.post(
        f"/items/{purchase_id}/documents",
        data={
            "document": (io.BytesIO(b""), "empty.pdf"),
            "csrf_token": "test-csrf-token",
        },
        content_type="multipart/form-data",
    )
    assert empty_file.status_code == 400
    empty_body = empty_file.get_data(as_text=True)
    assert 'role="alert"' in empty_body
    assert "empty" in empty_body.lower()

    monkeypatch.setitem(app.config, "MAX_CONTENT_LENGTH", 64)
    oversized = client.post(
        f"/items/{purchase_id}/documents",
        data={
            "document": (io.BytesIO(b"x" * 256), "huge.pdf"),
            "csrf_token": "test-csrf-token",
        },
        content_type="multipart/form-data",
    )
    assert oversized.status_code == 413
    oversized_body = oversized.get_data(as_text=True)
    assert 'role="alert"' in oversized_body
    assert "too large" in oversized_body.lower()

    assert database.list_documents(purchase_id) == []
    assert list(upload_dir.iterdir()) == []


def test_oversized_upload_respects_auth_and_ownership(isolated_db, tmp_path, monkeypatch, login):
    """Oversized uploads cannot probe foreign IDs or bypass login."""
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER", str(upload_dir))
    monkeypatch.setitem(app.config, "MAX_CONTENT_LENGTH", 64)
    app.config["TESTING"] = True

    with app.test_client() as bob_client:
        bob_id = login(bob_client, "bob@example.com")
    bob_item = database.create_purchase(
        {
            "name": "Bob Tablet",
            "category": "Electronics",
            "purchase_date": "2026-02-10",
            "warranty_months": 12,
        },
        user_id=bob_id,
    )

    with app.test_client() as anonymous:
        anon_resp = anonymous.post(
            f"/items/{bob_item}/documents",
            data={"document": (io.BytesIO(b"x" * 256), "huge.pdf")},
            content_type="multipart/form-data",
        )
        assert anon_resp.status_code == 303
        assert anon_resp.headers["Location"].startswith("/login")

    with app.test_client() as alice_client:
        login(alice_client, "alice@example.com")
        foreign_resp = alice_client.post(
            f"/items/{bob_item}/documents",
            data={
                "document": (io.BytesIO(b"x" * 256), "huge.pdf"),
                "csrf_token": "test-csrf-token",
            },
            content_type="multipart/form-data",
        )
        assert foreign_resp.status_code == 404

    assert database.list_documents(bob_item) == []
    assert list(upload_dir.iterdir()) == []


def test_uploaded_document_remains_accessible_after_app_restart(
    isolated_db, tmp_path, monkeypatch, login
):
    """SCRUM-31: stored documents persist across DB re-init and new client sessions."""
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER", str(upload_dir))
    app.config["TESTING"] = True

    pdf_bytes = b"%PDF-1.4\n%persisted receipt\n%%EOF"
    with app.test_client() as first_session:
        owner_id = login(first_session, "owner@example.com")
        purchase_id = database.create_purchase(
            {
                "name": "Camera",
                "category": "Electronics",
                "purchase_date": "2026-04-01",
                "warranty_months": 12,
            },
            user_id=owner_id,
        )
        upload_resp = first_session.post(
            f"/items/{purchase_id}/documents",
            data={
                "document": (io.BytesIO(pdf_bytes), "warranty.pdf"),
                "csrf_token": "test-csrf-token",
            },
            content_type="multipart/form-data",
        )
        assert upload_resp.status_code == 303

    doc_id = database.list_documents(purchase_id)[0]["id"]

    # Simulate restart: re-run startup init_db() and open a fresh test client.
    database.init_db()
    with app.test_client() as restarted_session:
        login(restarted_session, "owner@example.com")
        details = restarted_session.get(f"/items/{purchase_id}")
        assert details.status_code == 200
        assert b"warranty.pdf" in details.data

        doc_resp = restarted_session.get(f"/documents/{doc_id}")
        assert doc_resp.status_code == 200
        assert doc_resp.data == pdf_bytes
