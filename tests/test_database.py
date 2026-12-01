"""Tests for database.py (SCRUM-27).

Every test uses a fresh temporary SQLite file, never instance/.
Run from the repository root:  python -m pytest -q
"""

import sqlite3
from contextlib import closing

import pytest

import database

SAMPLE_PURCHASE = {
    "name": "Laptop RAM 16 GB",
    "category": "Computer Components",
    "purchase_date": "2026-05-15",
    "warranty_months": 24,
}


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "test.sqlite3"
    monkeypatch.setattr(database, "DATABASE_PATH", path)
    database.init_db()
    return path


def make_document(purchase_id, stored_filename="a1b2c3.pdf"):
    return {
        "purchase_id": purchase_id,
        "original_filename": "receipt.pdf",
        "stored_filename": stored_filename,
        "mime_type": "application/pdf",
    }


# --- Initialization --------------------------------------------------------

def test_database_file_created_only_by_init(tmp_path, monkeypatch):
    path = tmp_path / "instance" / "warranty_guard.sqlite3"
    monkeypatch.setattr(database, "DATABASE_PATH", path)
    assert not path.exists()
    database.init_db()
    assert path.exists()


def test_init_db_is_repeatable_and_keeps_data(db_path):
    item_id = database.create_purchase(SAMPLE_PURCHASE)
    database.init_db()
    assert database.get_purchase(item_id) is not None


def test_default_path_is_inside_instance_folder():
    assert database.DATABASE_PATH.parent.name == "instance"
    assert database.DATABASE_PATH.name == "warranty_guard.sqlite3"


# --- Purchases -------------------------------------------------------------

def test_create_and_get_purchase(db_path):
    item_id = database.create_purchase(SAMPLE_PURCHASE)
    assert isinstance(item_id, int)

    purchase = database.get_purchase(item_id)
    assert isinstance(purchase, dict)
    assert purchase["id"] == item_id
    for key, value in SAMPLE_PURCHASE.items():
        assert purchase[key] == value
    assert purchase["created_at"]


def test_optional_fields_default_to_none(db_path):
    purchase = database.get_purchase(database.create_purchase(SAMPLE_PURCHASE))
    for key in ("brand", "model", "retailer", "price"):
        assert purchase[key] is None


def test_optional_fields_are_saved(db_path):
    data = {**SAMPLE_PURCHASE, "brand": "Kingston", "model": "Fury",
            "retailer": "Example Store", "price": 49.99}
    purchase = database.get_purchase(database.create_purchase(data))
    assert purchase["brand"] == "Kingston"
    assert purchase["model"] == "Fury"
    assert purchase["retailer"] == "Example Store"
    assert purchase["price"] == 49.99


def test_unknown_keys_are_ignored(db_path):
    item_id = database.create_purchase({**SAMPLE_PURCHASE, "is_admin": 1})
    assert "is_admin" not in database.get_purchase(item_id)


def test_list_purchases_empty(db_path):
    assert database.list_purchases() == []


def test_list_purchases_newest_first(db_path):
    first = database.create_purchase(SAMPLE_PURCHASE)
    second = database.create_purchase({**SAMPLE_PURCHASE, "name": "Monitor"})
    purchases = database.list_purchases()
    assert [p["id"] for p in purchases] == [second, first]
    assert all(isinstance(p, dict) for p in purchases)


def test_get_missing_purchase_returns_none(db_path):
    assert database.get_purchase(9999) is None


def test_purchase_persists_across_new_connection(db_path):
    item_id = database.create_purchase(SAMPLE_PURCHASE)
    with closing(sqlite3.connect(db_path)) as fresh:
        row = fresh.execute(
            "SELECT name FROM purchases WHERE id = ?", (item_id,)
        ).fetchone()
    assert row == ("Laptop RAM 16 GB",)


@pytest.mark.parametrize("months", [0, -1, -24])
def test_non_positive_warranty_months_rejected(db_path, months):
    with pytest.raises(sqlite3.IntegrityError):
        database.create_purchase({**SAMPLE_PURCHASE, "warranty_months": months})
    assert database.list_purchases() == []


@pytest.mark.parametrize("months", ["abc", 2.5, "12.5"])
def test_non_integer_warranty_months_rejected(db_path, months):
    with pytest.raises(sqlite3.IntegrityError):
        database.create_purchase({**SAMPLE_PURCHASE, "warranty_months": months})
    assert database.list_purchases() == []


def test_numeric_string_warranty_months_stored_as_integer(db_path):
    item_id = database.create_purchase({**SAMPLE_PURCHASE, "warranty_months": "24"})
    assert database.get_purchase(item_id)["warranty_months"] == 24


@pytest.mark.parametrize(
    "field", ["name", "category", "purchase_date", "warranty_months"]
)
def test_missing_required_field_rejected(db_path, field):
    data = {k: v for k, v in SAMPLE_PURCHASE.items() if k != field}
    with pytest.raises(sqlite3.IntegrityError):
        database.create_purchase(data)
    assert database.list_purchases() == []


def test_sql_injection_text_stored_as_plain_text(db_path):
    malicious = "x'); DROP TABLE purchases; --"
    item_id = database.create_purchase({**SAMPLE_PURCHASE, "name": malicious})
    assert database.get_purchase(item_id)["name"] == malicious
    assert len(database.list_purchases()) == 1


# --- Documents -------------------------------------------------------------

def test_create_get_and_list_documents(db_path):
    item_id = database.create_purchase(SAMPLE_PURCHASE)
    doc_id = database.create_document(make_document(item_id))

    document = database.get_document(doc_id)
    assert document["purchase_id"] == item_id
    assert document["original_filename"] == "receipt.pdf"
    assert document["stored_filename"] == "a1b2c3.pdf"
    assert document["mime_type"] == "application/pdf"
    assert document["uploaded_at"]

    assert [d["id"] for d in database.list_documents(item_id)] == [doc_id]


def test_documents_listed_only_for_their_purchase(db_path):
    first = database.create_purchase(SAMPLE_PURCHASE)
    second = database.create_purchase({**SAMPLE_PURCHASE, "name": "Monitor"})
    database.create_document(make_document(first, "one.pdf"))
    database.create_document(make_document(second, "two.pdf"))

    assert [d["stored_filename"] for d in database.list_documents(first)] == ["one.pdf"]
    assert [d["stored_filename"] for d in database.list_documents(second)] == ["two.pdf"]


def test_get_missing_document_returns_none(db_path):
    assert database.get_document(9999) is None


def test_document_for_missing_purchase_rejected(db_path):
    with pytest.raises(sqlite3.IntegrityError):
        database.create_document(make_document(9999))


def test_duplicate_stored_filename_rejected(db_path):
    item_id = database.create_purchase(SAMPLE_PURCHASE)
    database.create_document(make_document(item_id, "same.pdf"))
    with pytest.raises(sqlite3.IntegrityError):
        database.create_document(make_document(item_id, "same.pdf"))


def test_deleting_purchase_deletes_its_documents(db_path):
    item_id = database.create_purchase(SAMPLE_PURCHASE)
    doc_id = database.create_document(make_document(item_id))
    with closing(database.get_connection()) as connection:
        with connection:
            connection.execute("DELETE FROM purchases WHERE id = ?", (item_id,))
    assert database.get_document(doc_id) is None
