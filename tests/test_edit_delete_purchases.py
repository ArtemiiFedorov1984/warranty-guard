"""Tests for editing and deleting purchases (SCRUM-17)."""

import io
import re
from contextlib import closing
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

import database
from app import app


TOKEN = "test-csrf-token"

VALID_FORM = {
    "name": "Test Laptop",
    "category": "Electronics",
    "brand": "Lenovo",
    "model": "ThinkPad",
    "purchase_date": "2026-01-10",
    "warranty_months": "24",
    "retailer": "Test Store",
    "price": "1000.50",
    "csrf_token": TOKEN,
}


@pytest.fixture
def env(tmp_path, monkeypatch, login):
    monkeypatch.setattr(
        database, "DATABASE_PATH", tmp_path / "test.sqlite3"
    )
    database.init_db()

    uploads = tmp_path / "uploads"
    uploads.mkdir()

    monkeypatch.setitem(app.config, "UPLOAD_FOLDER", str(uploads))
    monkeypatch.setitem(app.config, "TESTING", True)

    client = app.test_client()
    user_id = login(client)

    response = client.post("/items", data=VALID_FORM)
    assert response.status_code == 302

    item_id = int(response.headers["Location"].split("/")[-1])

    return {
        "client": client,
        "user_id": user_id,
        "item_id": item_id,
        "uploads": uploads,
    }


# --- Edit Purchase ---


def test_edit_form_displays_existing_values(env):
    response = env["client"].get(
        f"/items/{env['item_id']}/edit"
    )

    assert response.status_code == 200

    body = response.get_data(as_text=True)

    assert "Edit Purchased Item" in body
    assert "Save Changes" in body
    assert f'action="/items/{env["item_id"]}/edit"' in body

    for field in (
    "name",
    "brand",
    "model",
    "purchase_date",
    "warranty_months",
    "retailer",
    ):
        assert f'value="{VALID_FORM[field]}"' in body

    price_input = re.search(
        r'<input\b[^>]*\bname="price"[^>]*>',
        body,
    )
    assert price_input is not None

    price_value = re.search(
        r'\bvalue="([^"]*)"',
        price_input.group(0),
    )
    assert price_value is not None

    assert Decimal(price_value.group(1)) == Decimal(VALID_FORM["price"])

    assert '<option value="Electronics" selected>' in body


def test_valid_edit_updates_purchase(env):
    updated_form = {
        **VALID_FORM,
        "name": "Updated Monitor",
        "category": "Computer Components",
        "brand": "Samsung",
        "model": "Test Monitor",
        "purchase_date": "2026-06-15",
        "warranty_months": "36",
        "retailer": "New Store",
        "price": "750.25",
    }

    response = env["client"].post(
        f"/items/{env['item_id']}/edit",
        data=updated_form,
    )

    assert response.status_code == 302
    assert response.headers["Location"] == f"/items/{env['item_id']}"

    saved = database.get_purchase_for_user(
        env["item_id"], env["user_id"]
    )

    assert saved["name"] == "Updated Monitor"
    assert saved["category"] == "Computer Components"
    assert saved["brand"] == "Samsung"
    assert saved["model"] == "Test Monitor"
    assert saved["purchase_date"] == "2026-06-15"
    assert saved["warranty_months"] == 36
    assert saved["retailer"] == "New Store"
    assert saved["price"] == 750.25
    assert saved["user_id"] == env["user_id"]

    assert len(database.list_purchases()) == 1

    dashboard = env["client"].get("/")

    assert b"Updated Monitor" in dashboard.data
    assert b"Test Laptop" not in dashboard.data


@pytest.mark.parametrize(
    "changes",
    [
        {"name": ""},
        {"category": "Invalid Category"},
        {"purchase_date": "2026-02-30"},
        {"warranty_months": "0"},
        {"warranty_months": "-12"},
        {"price": "-100"},
        {"price": "NaN"},
        {"price": "Infinity"},
    ],
)
def test_invalid_edit_does_not_change_purchase(env, changes):
    before = database.get_purchase_for_user(
        env["item_id"], env["user_id"]
    )

    response = env["client"].post(
        f"/items/{env['item_id']}/edit",
        data={**VALID_FORM, **changes},
    )

    assert response.status_code == 400
    assert b'role="alert"' in response.data

    after = database.get_purchase_for_user(
        env["item_id"], env["user_id"]
    )

    assert after == before


def test_edit_recalculates_warranty(env):
    client = env["client"]
    item_id = env["item_id"]
    year = date.today().year

    response = client.post(
        f"/items/{item_id}/edit",
        data={
            **VALID_FORM,
            "purchase_date": f"{year - 2}-01-10",
            "warranty_months": "12",
        },
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert f"{year - 1}-01-10".encode() in response.data
    assert b"Expired" in response.data

    response = client.post(
        f"/items/{item_id}/edit",
        data={
            **VALID_FORM,
            "purchase_date": f"{year}-01-10",
            "warranty_months": "36",
        },
        follow_redirects=True,
    )

    assert response.status_code == 200
    assert f"{year + 3}-01-10".encode() in response.data
    assert b"Active" in response.data


def test_edit_nonexistent_purchase_returns_404(env):
    client = env["client"]

    assert client.get("/items/999999/edit").status_code == 404

    response = client.post(
        "/items/999999/edit",
        data=VALID_FORM,
    )

    assert response.status_code == 404

# --- Document Test Helper ---


def upload_test_document(env, item_id, filename):
    response = env["client"].post(
        f"/items/{item_id}/documents",
        data={
            "csrf_token": TOKEN,
            "document": (
                io.BytesIO(b"%PDF-1.4 test document"),
                filename,
                "application/pdf",
            ),
        },
        content_type="multipart/form-data",
        headers={"Accept": "application/json"},
    )

    assert response.status_code == 201

    document = response.get_json()
    file_path = env["uploads"] / document["stored_filename"]

    assert file_path.is_file()

    return document, file_path


# --- Edit and Document Preservation ---


def test_edit_preserves_associated_documents(env):
    item_id = env["item_id"]

    document, file_path = upload_test_document(
        env, item_id, "receipt.pdf"
    )

    original_content = file_path.read_bytes()

    response = env["client"].post(
        f"/items/{item_id}/edit",
        data={**VALID_FORM, "name": "Edited Laptop"},
    )

    assert response.status_code == 302

    assert database.get_document(document["id"]) is not None
    assert len(database.list_documents(item_id)) == 1

    assert file_path.is_file()
    assert file_path.read_bytes() == original_content


# --- Delete Purchase ---


def permanently_delete(env):
    item_id = env["item_id"]
    moved = env["client"].post(
        f"/items/{item_id}/delete",
        data={"csrf_token": TOKEN, "confirm_delete": "yes"},
    )
    assert moved.status_code == 303
    assert database.get_deleted_purchase_for_user(item_id, env["user_id"])
    return env["client"].post(
        f"/recycle-bin/{item_id}/delete",
        data={"csrf_token": TOKEN, "confirm_permanent_delete": "yes"},
    )


def test_delete_purchase_without_documents(env):
    client = env["client"]
    item_id = env["item_id"]

    response = client.post(
        f"/items/{item_id}/delete",
        data={
            "csrf_token": TOKEN,
            "confirm_delete": "yes",
        },
    )

    assert response.status_code == 303
    assert response.headers["Location"] == "/"

    assert database.get_purchase(item_id)["deleted_at"] is not None
    assert client.get(f"/items/{item_id}").status_code == 404

    dashboard = client.get("/")
    assert b"Test Laptop" not in dashboard.data
    assert b"Purchase moved to the Recycle Bin" in dashboard.data
    assert b"Test Laptop" in client.get("/recycle-bin").data
    removed = client.post(
        f"/recycle-bin/{item_id}/delete",
        data={"csrf_token": TOKEN, "confirm_permanent_delete": "yes"},
    )
    assert removed.status_code == 303
    assert database.get_purchase(item_id) is None


@pytest.mark.parametrize("confirmation", [None, "", "no"])
def test_delete_requires_confirmation(env, confirmation):
    data = {"csrf_token": TOKEN}

    if confirmation is not None:
        data["confirm_delete"] = confirmation

    response = env["client"].post(
        f"/items/{env['item_id']}/delete",
        data=data,
    )

    assert response.status_code == 400

    assert database.get_purchase(env["item_id"])["deleted_at"] is None


def test_get_request_cannot_delete_purchase(env):
    response = env["client"].get(
        f"/items/{env['item_id']}/delete"
    )

    assert response.status_code == 405
    assert database.get_purchase(env["item_id"])["deleted_at"] is None


def test_delete_nonexistent_purchase_returns_404(env):
    response = env["client"].post(
        "/items/999999/delete",
        data={
            "csrf_token": TOKEN,
            "confirm_delete": "yes",
        },
    )

    assert response.status_code == 404
    assert database.get_purchase(env["item_id"])["deleted_at"] is None


def test_delete_removes_only_associated_documents(env):
    client = env["client"]
    item_id = env["item_id"]

    document1, file1 = upload_test_document(
        env, item_id, "receipt.pdf"
    )

    document2, file2 = upload_test_document(
        env, item_id, "warranty.pdf"
    )

    response = client.post(
        "/items",
        data={**VALID_FORM, "name": "Control Purchase"},
    )

    assert response.status_code == 302

    other_id = int(
        response.headers["Location"].split("/")[-1]
    )

    other_document, other_file = upload_test_document(
        env, other_id, "control.pdf"
    )

    response = permanently_delete(env)
    assert response.status_code == 303

    assert database.get_purchase(item_id) is None
    assert database.list_documents(item_id) == []

    assert database.get_document(document1["id"]) is None
    assert database.get_document(document2["id"]) is None

    assert not file1.exists()
    assert not file2.exists()

    assert database.get_purchase(other_id) is not None

    assert database.get_document(
        other_document["id"]
    ) is not None

    assert other_file.is_file()

    dashboard = client.get("/")

    assert b"Control Purchase" in dashboard.data
    assert b"Test Laptop" not in dashboard.data


def test_delete_purchase_with_missing_document_file(env):
    item_id = env["item_id"]

    document, file_path = upload_test_document(
        env, item_id, "missing.pdf"
    )

    file_path.unlink()

    response = permanently_delete(env)
    assert response.status_code == 303

    assert database.get_purchase(item_id) is None
    assert database.get_document(document["id"]) is None

    assert database.list_documents(item_id) == []


# --- Security and Access Control ---


def test_other_user_cannot_edit_or_delete_purchase(env, login):
    item_id = env["item_id"]

    document, file_path = upload_test_document(
        env, item_id, "private.pdf"
    )

    before = database.get_purchase(item_id)

    other_client = app.test_client()

    other_user_id = login(
        other_client, email="other@example.com"
    )

    assert other_user_id != env["user_id"]

    response = other_client.get(f"/items/{item_id}/edit")
    assert response.status_code == 404

    response = other_client.post(
        f"/items/{item_id}/edit",
        data={**VALID_FORM, "name": "Unauthorized Edit"},
    )

    assert response.status_code == 404

    response = other_client.post(
        f"/items/{item_id}/delete",
        data={
            "csrf_token": TOKEN,
            "confirm_delete": "yes",
        },
    )

    assert response.status_code == 404

    assert database.get_purchase(item_id) == before
    assert database.get_document(document["id"]) is not None
    assert file_path.is_file()


@pytest.mark.parametrize("action", ["edit", "delete"])
@pytest.mark.parametrize("token", [None, "invalid-token"])
def test_edit_and_delete_require_valid_csrf(env, action, token):
    item_id = env["item_id"]
    before = database.get_purchase(item_id)

    data = {
        **VALID_FORM,
        "name": "Unauthorized Change",
        "confirm_delete": "yes",
    }

    if token is None:
        data.pop("csrf_token")
    else:
        data["csrf_token"] = token

    response = env["client"].post(
        f"/items/{item_id}/{action}",
        data=data,
    )

    assert response.status_code == 400
    assert database.get_purchase(item_id) == before


# --- File Cleanup Edge Cases ---


def test_delete_handles_file_cleanup_failure(env, monkeypatch, caplog):
    item_id = env["item_id"]

    document, file_path = upload_test_document(
        env, item_id, "protected.pdf"
    )
    second, second_path = upload_test_document(env, item_id, "other.pdf")

    original_unlink = Path.unlink

    def failing_unlink(self, *args, **kwargs):
        if self == file_path.resolve():
            raise PermissionError("Simulated file access error")

        return original_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", failing_unlink)

    response = permanently_delete(env)
    assert response.status_code == 500

    assert database.get_purchase(item_id) is None
    assert database.get_document(document["id"]) is None
    assert file_path.is_file()
    assert database.get_document(second["id"]) is None
    assert not second_path.exists()
    assert f"Failed to remove document for purchase {item_id}" in caplog.text

    assert b"some document files could not be removed" in response.data


def test_delete_rejects_unsafe_document_path(env):
    item_id = env["item_id"]

    document, file_path = upload_test_document(
        env, item_id, "receipt.pdf"
    )

    outside_file = env["uploads"].parent / "protected.txt"
    outside_file.write_text("Protected content", encoding="utf-8")

    with closing(database.get_connection()) as connection:
        with connection:
            connection.execute(
                """
                UPDATE documents
                SET stored_filename = ?
                WHERE id = ?
                """,
                ("../protected.txt", document["id"]),
            )

    response = permanently_delete(env)
    assert response.status_code == 500

    assert outside_file.is_file()
    assert outside_file.read_text(
        encoding="utf-8"
    ) == "Protected content"

    assert file_path.is_file()

def test_item_details_displays_delete_form(env):
    item_id = env["item_id"]

    response = env["client"].get(f"/items/{item_id}")

    assert response.status_code == 200

    body = response.get_data(as_text=True)

    assert "Move to Recycle Bin" in body
    assert "You can restore" in body and "and its documents" in body
    assert "cancels any pending transfer invitation" in body
    assert "Permanently Delete Item" not in body

    assert f'action="/items/{item_id}/delete"' in body

    checkbox = re.search(
        r'<input\b[^>]*\bname="confirm_delete"[^>]*>',
        body,
    )

    assert checkbox is not None
    assert 'type="checkbox"' in checkbox.group(0)
    assert 'value="yes"' in checkbox.group(0)
    assert re.search(r"\brequired\b", checkbox.group(0))
