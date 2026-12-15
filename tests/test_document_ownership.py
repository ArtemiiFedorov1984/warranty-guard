"""Ownership must still hold when an uploaded document is committed."""

import io

import pytest
from werkzeug.datastructures import FileStorage

import database
from app import app
from conftest import TEST_CSRF_TOKEN


@pytest.mark.parametrize("change", ["transfer", "move_to_bin", "delete"])
def test_upload_rechecks_owner_after_file_write(tmp_path, monkeypatch, login, change):
    monkeypatch.setattr(database, "DATABASE_PATH", tmp_path / "race.sqlite3")
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER", str(uploads))
    monkeypatch.setitem(app.config, "TESTING", True)
    database.init_db()
    client = app.test_client()
    owner = login(client)
    other = database.create_user("recipient@example.com", "synthetic")
    item_id = database.create_purchase({
        "name": "Camera", "category": "Electronics",
        "purchase_date": "2026-01-01", "warranty_months": 12,
    }, user_id=owner)
    token = database.create_transfer(item_id, owner)

    # The guard has already authorized the request. Commit the other writer's
    # change through a second connection while the file is being saved.
    save = FileStorage.save

    def save_and_change_owner(file, output):
        save(file, output)
        if change in ("move_to_bin", "delete"):
            assert database.move_purchase_to_bin(item_id, owner)
            if change == "delete":
                assert database.delete_purchase_for_user(item_id, owner) == []
        else:
            assert database.accept_transfer(token, other) == "ok"

    monkeypatch.setattr(FileStorage, "save", save_and_change_owner)
    response = client.post(f"/items/{item_id}/documents?format=json", data={
        "csrf_token": TEST_CSRF_TOKEN, "user_id": str(other),
        "document": (io.BytesIO(b"%PDF-1.4\nsynthetic\n%%EOF"), "invoice.pdf"),
    })
    assert response.status_code == 404
    assert database.get_purchase_for_user(item_id, owner) is None
    assert bool(database.get_purchase_for_user(item_id, other)) == (change == "transfer")
    assert bool(database.get_deleted_purchase_for_user(item_id, owner)) == (change == "move_to_bin")
    assert database.list_documents(item_id) == []
    assert list(uploads.iterdir()) == []
