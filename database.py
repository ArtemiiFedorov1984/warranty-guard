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


def get_connection() -> sqlite3.Connection:
    """Open a connection with foreign keys enabled and dict-like rows."""
    path = Path(DATABASE_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def init_db() -> None:
    """Create the tables if they do not exist yet."""
    schema = SCHEMA_PATH.read_text(encoding="utf-8")
    with closing(get_connection()) as connection:
        connection.executescript(schema)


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
