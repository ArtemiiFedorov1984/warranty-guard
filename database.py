"""SQLite persistence helpers for Warranty Guard (SCRUM-27).

The database file lives at instance/warranty_guard.sqlite3 and is never
committed to Git. All queries use SQL parameters; user input is never
inserted into SQL text.

Input validation (required fields, date format, positive months) is the
responsibility of the Flask routes (SCRUM-28). The schema constraints here
are a safety net: invalid rows raise sqlite3.IntegrityError.
"""

import sqlite3
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCHEMA_PATH = ROOT / "schema.sql"
DATABASE_PATH = ROOT / "instance" / "warranty_guard.sqlite3"

PURCHASE_FIELDS = (
    "name",
    "category",
    "brand",
    "model",
    "purchase_date",
    "warranty_months",
    "retailer",
    "price",
)
DOCUMENT_FIELDS = (
    "purchase_id",
    "original_filename",
    "stored_filename",
    "mime_type",
)
USER_FIELDS = ("email", "password_hash")


def get_connection() -> sqlite3.Connection:
    """Open a connection with foreign keys enabled and dict-like rows."""
    path = Path(DATABASE_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def init_db() -> None:
    """Create missing tables, then apply pending migrations. Safe to repeat."""
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    with closing(get_connection()) as connection:
        connection.executescript(schema)
        migrate(connection)


# --- Migrations (SCRUM-13) -------------------------------------------------
#
# CREATE TABLE IF NOT EXISTS cannot add columns to tables that already exist,
# so schema changes to existing tables are versioned with PRAGMA user_version.
# Every step is additive (no DROP, no data rewrite) and runs in one
# transaction, so a failure leaves the database exactly as it was.
#
#   version 0: Sprint 1 schema (purchases, documents)
#   version 1: purchases.user_id (nullable owner) + index
#
# Ownership contract: purchases.user_id references users.id. Existing
# (legacy) purchases keep user_id = NULL and are NOT assigned to any account;
# how they may be claimed is a Product Owner decision. Documents have no owner
# column: a document belongs to the owner of its purchase.

SCHEMA_VERSION = 1


def _column_names(connection: sqlite3.Connection, table: str) -> set[str]:
    # table is always a constant from this module, never user input.
    return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}


def _migrate_to_v1(connection: sqlite3.Connection) -> None:
    if "user_id" not in _column_names(connection, "purchases"):
        connection.execute(
            "ALTER TABLE purchases ADD COLUMN user_id INTEGER REFERENCES users(id)"
        )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_purchases_user_id ON purchases(user_id)"
    )


MIGRATIONS = {1: _migrate_to_v1}


def get_schema_version(connection: sqlite3.Connection) -> int:
    return connection.execute("PRAGMA user_version").fetchone()[0]


def migrate(connection: sqlite3.Connection) -> None:
    """Apply each pending migration atomically; already-applied ones are skipped."""
    for version in sorted(MIGRATIONS):
        if get_schema_version(connection) >= version:
            continue
        connection.execute("BEGIN")
        try:
            MIGRATIONS[version](connection)
            connection.execute(f"PRAGMA user_version = {int(version)}")
        except Exception:
            connection.rollback()
            raise
        connection.commit()


def _insert(sql: str, fields: tuple, data: dict) -> int:
    # Only known fields are read from data; missing optional fields become NULL.
    values = {field: data.get(field) for field in fields}
    with closing(get_connection()) as connection:
        with connection:  # commits on success, rolls back on error
            cursor = connection.execute(sql, values)
        return cursor.lastrowid


def _fetch_one(sql: str, params: tuple) -> dict | None:
    with closing(get_connection()) as connection:
        row = connection.execute(sql, params).fetchone()
    return dict(row) if row is not None else None


def _fetch_all(sql: str, params: tuple = ()) -> list[dict]:
    with closing(get_connection()) as connection:
        rows = connection.execute(sql, params).fetchall()
    return [dict(row) for row in rows]


# --- Purchases -------------------------------------------------------------

def create_purchase(data: dict) -> int:
    """Insert a purchase and return its new id."""
    return _insert(
        """
        INSERT INTO purchases
            (name, category, brand, model, purchase_date,
             warranty_months, retailer, price)
        VALUES
            (:name, :category, :brand, :model, :purchase_date,
             :warranty_months, :retailer, :price)
        """,
        PURCHASE_FIELDS,
        data,
    )


def list_purchases() -> list[dict]:
    """Return all purchases, newest first."""
    return _fetch_all("SELECT * FROM purchases ORDER BY id DESC")


def get_purchase(item_id: int) -> dict | None:
    """Return one purchase, or None if it does not exist."""
    return _fetch_one("SELECT * FROM purchases WHERE id = ?", (item_id,))


# --- Documents (used by SCRUM-18/19) --------------------------------------

def create_document(data: dict) -> int:
    """Insert document metadata and return its new id."""
    return _insert(
        """
        INSERT INTO documents
            (purchase_id, original_filename, stored_filename, mime_type)
        VALUES
            (:purchase_id, :original_filename, :stored_filename, :mime_type)
        """,
        DOCUMENT_FIELDS,
        data,
    )


def list_documents(purchase_id: int) -> list[dict]:
    """Return the documents attached to one purchase, oldest first."""
    return _fetch_all(
        "SELECT * FROM documents WHERE purchase_id = ? ORDER BY id",
        (purchase_id,),
    )


def get_document(doc_id: int) -> dict | None:
    """Return one document's metadata, or None if it does not exist."""
    return _fetch_one("SELECT * FROM documents WHERE id = ?", (doc_id,))


# --- Users (SCRUM-13) -----------------------------------------------------

def create_user(email: str, password_hash: str) -> int:
    """Insert a user and return its new id.

    Expects an already normalised email and a password *hash*, never a
    plaintext password. A duplicate email (any letter case) raises
    sqlite3.IntegrityError.
    """
    return _insert(
        "INSERT INTO users (email, password_hash) VALUES (:email, :password_hash)",
        USER_FIELDS,
        {"email": email, "password_hash": password_hash},
    )


def get_user_by_email(email: str) -> dict | None:
    """Return one user by email (case-insensitive), or None."""
    return _fetch_one("SELECT * FROM users WHERE email = ?", (email,))
