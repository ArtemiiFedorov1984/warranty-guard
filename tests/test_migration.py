"""Tests for the purchase ownership migration (SCRUM-13).

Every test uses temporary SQLite files, never instance/.
Run from the repository root:  python -m pytest -q
"""

import shutil
import sqlite3
from contextlib import closing

import pytest

import database
from app import app

# Frozen copy of the Sprint 1 schema (main @ 6534336, before user accounts),
# used to prove that existing databases upgrade without data loss.
SPRINT1_SCHEMA = """
CREATE TABLE IF NOT EXISTS purchases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    brand TEXT,
    model TEXT,
    purchase_date TEXT NOT NULL,
    warranty_months INTEGER NOT NULL
        CHECK (typeof(warranty_months) = 'integer' AND warranty_months > 0),
    retailer TEXT,
    price NUMERIC,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    purchase_id INTEGER NOT NULL
        REFERENCES purchases(id) ON DELETE CASCADE,
    original_filename TEXT NOT NULL,
    stored_filename TEXT NOT NULL UNIQUE,
    mime_type TEXT,
    uploaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

SAMPLE_PURCHASE = {
    "name": "Monitor",
    "category": "Electronics",
    "purchase_date": "2026-01-10",
    "warranty_months": 12,
}


def connect(path):
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    return connection


def rows(path, table):
    with closing(connect(path)) as connection:
        return [dict(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY id")]


def columns(path, table):
    with closing(connect(path)) as connection:
        return {row["name"]: dict(row) for row in connection.execute(f"PRAGMA table_info({table})")}


def schema_version(path):
    with closing(connect(path)) as connection:
        return connection.execute("PRAGMA user_version").fetchone()[0]


def indexes(path, table):
    with closing(connect(path)) as connection:
        return {row["name"] for row in connection.execute(f"PRAGMA index_list({table})")}


@pytest.fixture
def sprint1_db(tmp_path):
    """A synthetic Sprint 1 database with purchases and documents, no users."""
    path = tmp_path / "sprint1.sqlite3"
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.executescript(SPRINT1_SCHEMA)
        connection.execute(
            "INSERT INTO purchases (name, category, brand, model, purchase_date,"
            " warranty_months, retailer, price) VALUES"
            " ('Old laptop', 'Electronics', 'Lenovo', 'T14', '2025-01-01', 24,"
            "  'Example Store', 899.99)"
        )
        connection.execute(
            "INSERT INTO purchases (name, category, purchase_date, warranty_months)"
            " VALUES ('Fridge', 'Home Appliances', '2024-06-30', 36)"
        )
        connection.execute(
            "INSERT INTO documents (purchase_id, original_filename, stored_filename,"
            " mime_type) VALUES (1, 'receipt.pdf', 'aaa111.pdf', 'application/pdf')"
        )
        connection.commit()
    assert schema_version(path) == 0
    assert "user_id" not in columns(path, "purchases")
    return path


@pytest.fixture
def use_db(monkeypatch):
    def _use(path):
        monkeypatch.setattr(database, "DATABASE_PATH", path)
        database.init_db()
        return path
    return _use


# --- Fresh database --------------------------------------------------------

def test_fresh_database_has_owner_column_and_version(tmp_path, use_db):
    path = use_db(tmp_path / "fresh.sqlite3")

    owner = columns(path, "purchases")["user_id"]
    assert owner["type"] == "INTEGER"
    assert owner["notnull"] == 0  # legacy rows may stay unowned
    assert "idx_purchases_user_id" in indexes(path, "purchases")
    assert schema_version(path) == database.SCHEMA_VERSION == 3
    fields = columns(path, "documents")
    assert fields["document_type"]["notnull"] == 1
    assert fields["document_type"]["dflt_value"] == "'Other'"
    assert fields["display_name"]["notnull"] == 0
    deleted = columns(path, "purchases")["deleted_at"]
    assert deleted["type"] == "TEXT" and deleted["notnull"] == 0
    assert rows(path, "users") == []


def test_owner_column_references_users(tmp_path, use_db):
    path = use_db(tmp_path / "fresh.sqlite3")
    with closing(connect(path)) as connection:
        keys = [dict(row) for row in connection.execute("PRAGMA foreign_key_list(purchases)")]
    assert len(keys) == 1
    assert (keys[0]["table"], keys[0]["from"], keys[0]["to"]) == ("users", "user_id", "id")


def test_documents_have_no_owner_column(tmp_path, use_db):
    """Contract: a document's owner is the owner of its purchase."""
    path = use_db(tmp_path / "fresh.sqlite3")
    assert "user_id" not in columns(path, "documents")


# --- Upgrading a Sprint 1 database ----------------------------------------

def test_sprint1_database_upgrades_without_data_loss(sprint1_db, use_db):
    purchases_before = rows(sprint1_db, "purchases")
    documents_before = rows(sprint1_db, "documents")

    use_db(sprint1_db)

    purchases_after = rows(sprint1_db, "purchases")
    assert len(purchases_after) == len(purchases_before) == 2
    for before, after in zip(purchases_before, purchases_after):
        assert {key: after[key] for key in before} == before  # every old value kept
        assert after["user_id"] is None  # not assigned to anyone
        assert after["deleted_at"] is None
    assert rows(sprint1_db, "documents") == [
        {**doc, "document_type": "Other", "display_name": None} for doc in documents_before
    ]
    assert rows(sprint1_db, "users") == []
    assert schema_version(sprint1_db) == 3


def test_upgraded_database_passes_integrity_checks(sprint1_db, use_db):
    use_db(sprint1_db)
    with closing(connect(sprint1_db)) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_v2_upgrade_preserves_active_and_recycled_documents(tmp_path, monkeypatch):
    path = tmp_path / "v2.sqlite3"
    monkeypatch.setattr(database, "DATABASE_PATH", path)
    with closing(database.get_connection()) as db, db:
        db.executescript(database.SCHEMA_PATH.read_text(encoding="utf-8"))
        database._migrate_to_v1(db)
        database._migrate_to_v2(db)
        db.execute("PRAGMA user_version = 2")
        db.execute("INSERT INTO users (email, password_hash) VALUES ('a@example.com', 'synthetic')")
        for index, deleted in enumerate((None, "2025-01-01 12:00:00"), start=1):
            db.execute(
                """INSERT INTO purchases (name, category, purchase_date, warranty_months, user_id, deleted_at)
                   VALUES ('Monitor', 'Electronics', '2024-05-01', 12, 1, ?)""", (deleted,)
            )
            filename = f"old-{index}.pdf"
            db.execute(
                """INSERT INTO documents (purchase_id, original_filename, stored_filename, mime_type, uploaded_at)
                   VALUES (?, 'receipt.pdf', ?, 'application/pdf', '2024-05-02 21:05:03')""",
                (index, filename),
            )
            (tmp_path / filename).write_bytes(bytes([index]))
    token = database.create_transfer(1, 1)
    before = {table: rows(path, table) for table in ("users", "purchases", "transfers")}
    documents = rows(path, "documents")
    assert schema_version(path) == 2 and "document_type" not in documents[0]

    for _ in range(2):
        database.init_db()
        assert schema_version(path) == 3
        assert {table: rows(path, table) for table in before} == before
        assert database.get_transfer_offer(token)["purchase_id"] == 1
        assert rows(path, "documents") == [
            dict(doc, document_type="Other", display_name=None) for doc in documents
        ]
        assert database.list_documents_for_user(2, 1) is None
        for doc in documents:
            assert (tmp_path / doc["stored_filename"]).read_bytes() == bytes([doc["purchase_id"]])


def test_upgraded_database_still_works_with_existing_helpers(sprint1_db, use_db):
    use_db(sprint1_db)
    assert [p["name"] for p in database.list_purchases()] == ["Fridge", "Old laptop"]
    assert database.get_purchase(1)["price"] == 899.99
    assert database.list_documents(1)[0]["stored_filename"] == "aaa111.pdf"
    new_id = database.create_purchase(SAMPLE_PURCHASE)
    assert database.get_purchase(new_id)["user_id"] is None


def test_migrating_a_copy_leaves_the_original_untouched(sprint1_db, tmp_path, use_db):
    copy = tmp_path / "copy.sqlite3"
    shutil.copyfile(sprint1_db, copy)

    use_db(copy)

    assert schema_version(copy) == 3
    assert schema_version(sprint1_db) == 0
    assert "user_id" not in columns(sprint1_db, "purchases")
    assert len(rows(copy, "purchases")) == 2


# --- Repeatability and safety ---------------------------------------------

def test_init_db_is_repeatable(sprint1_db, use_db):
    use_db(sprint1_db)
    first = rows(sprint1_db, "purchases")
    database.init_db()
    database.init_db()

    assert rows(sprint1_db, "purchases") == first
    assert list(columns(sprint1_db, "purchases")).count("user_id") == 1
    assert schema_version(sprint1_db) == 3


def test_migration_tolerates_existing_owner_column(sprint1_db, use_db):
    """A database where the column was added by hand (version still 0)."""
    with closing(sqlite3.connect(sprint1_db)) as connection:
        connection.execute("ALTER TABLE purchases ADD COLUMN user_id INTEGER")
        connection.commit()

    use_db(sprint1_db)

    assert schema_version(sprint1_db) == 3
    assert "idx_purchases_user_id" in indexes(sprint1_db, "purchases")


def test_failed_migration_rolls_back_completely(sprint1_db, monkeypatch):
    def broken_migration(connection):
        database._migrate_to_v1(connection)
        raise RuntimeError("simulated failure")

    monkeypatch.setattr(database, "DATABASE_PATH", sprint1_db)
    monkeypatch.setitem(database.MIGRATIONS, 1, broken_migration)
    before = rows(sprint1_db, "purchases")

    with pytest.raises(RuntimeError):
        database.init_db()

    assert "user_id" not in columns(sprint1_db, "purchases")
    assert "idx_purchases_user_id" not in indexes(sprint1_db, "purchases")
    assert schema_version(sprint1_db) == 0
    assert rows(sprint1_db, "purchases") == before


def test_newer_schema_version_is_left_alone(tmp_path, use_db):
    path = use_db(tmp_path / "fresh.sqlite3")
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA user_version = 7")
        connection.commit()

    database.init_db()

    assert schema_version(path) == 7


# --- Ownership contract ----------------------------------------------------

def test_owner_must_be_an_existing_user(tmp_path, use_db):
    use_db(tmp_path / "fresh.sqlite3")
    with closing(database.get_connection()) as connection:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO purchases (name, category, purchase_date,"
                " warranty_months, user_id) VALUES ('X', 'Other', '2026-01-01', 1, 999)"
            )


def test_create_purchase_ignores_owner_in_data(tmp_path, use_db):
    """Owner is never taken from submitted data; SCRUM-14 sets it from the session."""
    use_db(tmp_path / "fresh.sqlite3")
    user_id = database.create_user("owner@example.com", "scrypt:fake-hash")

    purchase_id = database.create_purchase({**SAMPLE_PURCHASE, "user_id": user_id})

    assert database.get_purchase(purchase_id)["user_id"] is None


def test_add_item_form_cannot_set_owner(tmp_path, use_db, login):
    """A forged user_id field is ignored; the owner is the signed-in user."""
    use_db(tmp_path / "fresh.sqlite3")
    victim_id = database.create_user("victim@example.com", "scrypt:fake-hash")
    app.config["TESTING"] = True

    with app.test_client() as client:
        owner_id = login(client, "owner@example.com")
        response = client.post("/items", data={
            "name": "Laptop",
            "category": "Electronics",
            "purchase_date": "2026-05-15",
            "warranty_months": "24",
            "user_id": str(victim_id),
            "csrf_token": "test-csrf-token",
        })

    assert response.status_code == 302
    assert database.list_purchases()[0]["user_id"] == owner_id != victim_id
