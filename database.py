"""SQLite persistence helpers for Warranty Guard (SCRUM-27).

The database file lives at instance/warranty_guard.sqlite3 and is never
committed to Git. All queries use SQL parameters; user input is never
inserted into SQL text.

Input validation (required fields, date format, positive months) is the
responsibility of the Flask routes (SCRUM-28). The schema constraints here
are a safety net: invalid rows raise sqlite3.IntegrityError.
"""

import hashlib
import re
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from document_metadata import validate_document_type, validated_display_name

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
    "document_type",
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
    """Create missing tables (including transfers), then migrate existing columns."""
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
#   version 2: purchases.deleted_at (UTC timestamp, NULL while active)
#   version 3: documents.document_type and optional display_name
#
# Ownership contract: purchases.user_id references users.id. Existing
# (legacy) purchases keep user_id = NULL and are NOT assigned to any account;
# how they may be claimed is a Product Owner decision. Documents have no owner
# column: a document belongs to the owner of its purchase.

SCHEMA_VERSION = 3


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


def _migrate_to_v2(connection: sqlite3.Connection) -> None:
    if "deleted_at" not in _column_names(connection, "purchases"):
        connection.execute("ALTER TABLE purchases ADD COLUMN deleted_at TEXT")


def _migrate_to_v3(connection: sqlite3.Connection) -> None:
    columns = _column_names(connection, "documents")
    if "document_type" not in columns:
        connection.execute("ALTER TABLE documents ADD COLUMN document_type TEXT NOT NULL DEFAULT 'Other'")
    if "display_name" not in columns:
        connection.execute("ALTER TABLE documents ADD COLUMN display_name TEXT")


MIGRATIONS = {1: _migrate_to_v1, 2: _migrate_to_v2, 3: _migrate_to_v3}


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

def create_purchase(
    data: dict, user_id: int | None = None, *, receipt: dict | None = None
) -> int:
    """Insert a purchase and optional receipt metadata in one transaction.

    The owner comes only from ``user_id`` (the signed-in user, SCRUM-14);
    any "user_id" key inside ``data`` is ignored, so form input can never
    choose the owner.
    """
    values = {field: data.get(field) for field in PURCHASE_FIELDS}
    values["user_id"] = user_id
    with closing(get_connection()) as connection, connection:
        purchase_id = connection.execute(
            """
            INSERT INTO purchases
                (name, category, brand, model, purchase_date,
                 warranty_months, retailer, price, user_id)
            VALUES
                (:name, :category, :brand, :model, :purchase_date,
                 :warranty_months, :retailer, :price, :user_id)
            """,
            values,
        ).lastrowid
        if receipt is not None:
            connection.execute(INSERT_DOCUMENT, {
                **_document_values(receipt, default_type="Receipt"), "purchase_id": purchase_id,
            })
    return purchase_id


def list_purchases() -> list[dict]:
    """Return ALL purchases, newest first. Internal use only: routes must use
    list_purchases_for_user()."""
    return _fetch_all("SELECT * FROM purchases ORDER BY id DESC")


def get_purchase(item_id: int) -> dict | None:
    """Return one purchase regardless of owner or state. Internal use only: routes must
    use get_purchase_for_user()."""
    return _fetch_one("SELECT * FROM purchases WHERE id = ?", (item_id,))


# --- Owner-aware access (SCRUM-14) ----------------------------------------
# Legacy purchases (user_id IS NULL) never match: "user_id = ?" is never true
# for NULL, so they stay invisible to every account (Product Owner decision).

def _valid_user_id(user_id) -> bool:
    return isinstance(user_id, int) and not isinstance(user_id, bool)


def list_purchases_for_user(user_id: int) -> list[dict]:
    """Return active purchases owned by user_id, newest first."""
    if not _valid_user_id(user_id):
        return []
    return _fetch_all(
        "SELECT * FROM purchases WHERE user_id = ? AND deleted_at IS NULL ORDER BY id DESC",
        (user_id,),
    )


def get_purchase_for_user(purchase_id: int, user_id: int) -> dict | None:
    """Return the active purchase only if user_id owns it, else None."""
    if not _valid_user_id(user_id):
        return None
    return _fetch_one(
        "SELECT * FROM purchases WHERE id = ? AND user_id = ? AND deleted_at IS NULL",
        (purchase_id, user_id),
    )


def _owns_active_purchase(connection, purchase_id: int, user_id: int) -> bool:
    """Recheck eligibility under the caller's write lock."""
    return connection.execute(
        "SELECT 1 FROM purchases WHERE id = ? AND user_id = ? AND deleted_at IS NULL",
        (purchase_id, user_id),
    ).fetchone() is not None


def update_purchase_for_user(
    purchase_id: int,
    user_id: int,
    data: dict,
) -> bool:
    """Update a purchase only if it belongs to the given user."""
    if not _valid_user_id(user_id):
        return False

    values = {
        field: data[field]
        for field in PURCHASE_FIELDS
    }

    values["purchase_id"] = purchase_id
    values["user_id"] = user_id

    with closing(get_connection()) as connection:
        with connection:
            cursor = connection.execute(
                """
                UPDATE purchases
                SET
                    name = :name,
                    category = :category,
                    brand = :brand,
                    model = :model,
                    purchase_date = :purchase_date,
                    warranty_months = :warranty_months,
                    retailer = :retailer,
                    price = :price
                WHERE id = :purchase_id
                  AND user_id = :user_id
                  AND deleted_at IS NULL
                """,
                values,
            )

        return cursor.rowcount == 1


# --- Recycle Bin (SCRUM-45) ------------------------------------------------

def list_deleted_purchases_for_user(user_id: int) -> list[dict]:
    if not _valid_user_id(user_id):
        return []
    return _fetch_all(
        """
        SELECT p.id, p.name, p.category, p.purchase_date, p.deleted_at,
               COUNT(d.id) AS document_count
        FROM purchases AS p LEFT JOIN documents AS d ON d.purchase_id = p.id
        WHERE p.user_id = ? AND p.deleted_at IS NOT NULL
        GROUP BY p.id
        ORDER BY p.deleted_at DESC, p.id DESC
        """,
        (user_id,),
    )


def get_deleted_purchase_for_user(purchase_id: int, user_id: int) -> dict | None:
    if not _valid_user_id(user_id):
        return None
    return _fetch_one(
        "SELECT * FROM purchases WHERE id = ? AND user_id = ? AND deleted_at IS NOT NULL",
        (purchase_id, user_id),
    )


def _cancel_pending_transfers(connection, purchase_id: int) -> None:
    connection.execute(
        "UPDATE transfers SET status = 'cancelled' WHERE purchase_id = ? AND status = 'pending'",
        (purchase_id,),
    )


def move_purchase_to_bin(purchase_id: int, user_id: int) -> bool:
    """The conditional write and invitation cancellation commit together."""
    if not _valid_user_id(user_id):
        return False
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        moved = connection.execute(
            "UPDATE purchases SET deleted_at = CURRENT_TIMESTAMP "
            "WHERE id = ? AND user_id = ? AND deleted_at IS NULL",
            (purchase_id, user_id),
        )
        if moved.rowcount != 1:
            return False
        _cancel_pending_transfers(connection, purchase_id)
    return True


def restore_purchase_for_user(purchase_id: int, user_id: int) -> bool:
    if not _valid_user_id(user_id):
        return False
    with closing(get_connection()) as connection, connection:
        restored = connection.execute(
            "UPDATE purchases SET deleted_at = NULL "
            "WHERE id = ? AND user_id = ? AND deleted_at IS NOT NULL",
            (purchase_id, user_id),
        )
    return restored.rowcount == 1


def delete_purchase_for_user(purchase_id: int, user_id: int) -> list[str] | None:
    """Permanently delete a bin entry. Release filenames only after commit."""
    if not _valid_user_id(user_id):
        return None
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        documents = connection.execute(
            """SELECT d.stored_filename FROM documents AS d
               JOIN purchases AS p ON p.id = d.purchase_id
               WHERE p.id = ? AND p.user_id = ? AND p.deleted_at IS NOT NULL""",
            (purchase_id, user_id),
        ).fetchall()
        deleted = connection.execute(
            "DELETE FROM purchases WHERE id = ? AND user_id = ? AND deleted_at IS NOT NULL",
            (purchase_id, user_id),
        )
        if deleted.rowcount != 1:
            return None
    return [row["stored_filename"] for row in documents]


def get_document_for_user(doc_id: int, user_id: int) -> dict | None:
    """Return metadata only for an active purchase owned by user_id."""
    if not _valid_user_id(user_id):
        return None
    return _fetch_one(
        """
        SELECT documents.* FROM documents
        JOIN purchases ON purchases.id = documents.purchase_id
        WHERE documents.id = ? AND purchases.user_id = ?
          AND purchases.deleted_at IS NULL
        """,
        (doc_id, user_id),
    )


# --- Documents (used by SCRUM-18/19) --------------------------------------

INSERT_DOCUMENT = """
    INSERT INTO documents
        (purchase_id, original_filename, stored_filename, mime_type, document_type)
    VALUES
        (:purchase_id, :original_filename, :stored_filename, :mime_type, :document_type)
"""


def _document_values(data: dict, default_type: str = "Other") -> dict:
    document_type = validate_document_type(data.get("document_type", default_type))
    return {**data, "document_type": document_type}


def create_document(data: dict) -> int:
    """Insert document metadata and return its new id."""
    return _insert(INSERT_DOCUMENT, DOCUMENT_FIELDS, _document_values(data))


def create_document_for_user(purchase_id: int, user_id: int, metadata: dict) -> dict | None:
    """Recheck owner and active state under the write lock after saving the file."""
    if not _valid_user_id(user_id):
        return None
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        if not _owns_active_purchase(connection, purchase_id, user_id):
            return None
        doc_id = connection.execute(
            INSERT_DOCUMENT, {**_document_values(metadata), "purchase_id": purchase_id}
        ).lastrowid
        return dict(connection.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone())


def list_documents(purchase_id: int) -> list[dict]:
    """Return the documents attached to one purchase, oldest first."""
    return _fetch_all(
        "SELECT * FROM documents WHERE purchase_id = ? ORDER BY id",
        (purchase_id,),
    )


def list_documents_for_user(purchase_id: int, user_id: int) -> list[dict] | None:
    """Read owner and documents in one snapshot. None means no owned purchase."""
    if not _valid_user_id(user_id):
        return None
    rows = _fetch_all(
        """SELECT documents.* FROM purchases
           LEFT JOIN documents ON documents.purchase_id = purchases.id
           WHERE purchases.id = ? AND purchases.user_id = ? AND purchases.deleted_at IS NULL
           ORDER BY documents.id""",
        (purchase_id, user_id),
    )
    if not rows:
        return None
    return rows if rows[0]["id"] is not None else []


def get_document(doc_id: int) -> dict | None:
    """Return one document's metadata, or None if it does not exist."""
    return _fetch_one("SELECT * FROM documents WHERE id = ?", (doc_id,))


def _owned_document(connection, purchase_id: int, doc_id: int, user_id: int):
    """Read the exact pair under the caller's write lock, even after a stale POST."""
    if not _valid_user_id(user_id):
        return None
    return connection.execute(
        """SELECT d.* FROM documents AS d JOIN purchases AS p ON p.id = d.purchase_id
           WHERE d.id = ? AND p.id = ? AND p.user_id = ? AND p.deleted_at IS NULL""",
        (doc_id, purchase_id, user_id),
    ).fetchone()


def update_document_for_user(purchase_id: int, doc_id: int, user_id: int,
                             stem: str, document_type: str) -> bool:
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        document = _owned_document(connection, purchase_id, doc_id, user_id)
        if document is None:
            return False
        label = validated_display_name(document, stem)
        updated = connection.execute(
            "UPDATE documents SET display_name = ?, document_type = ? WHERE id = ? AND purchase_id = ?",
            (label, validate_document_type(document_type), doc_id, purchase_id),
        )
    return updated.rowcount == 1


def delete_document_for_user(purchase_id: int, doc_id: int, user_id: int) -> str | None:
    """Release the trusted storage reference only after the deletion commits."""
    with closing(get_connection()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        document = _owned_document(connection, purchase_id, doc_id, user_id)
        if document is None:
            return None
        deleted = connection.execute(
            "DELETE FROM documents WHERE id = ? AND purchase_id = ?", (doc_id, purchase_id)
        )
        if deleted.rowcount != 1:
            return None
    return document["stored_filename"]


def document_file_is_referenced(filename: str) -> bool:
    # UNIQUE is case-sensitive, while Windows storage can alias ASCII filenames.
    return _fetch_one(
        "SELECT 1 FROM documents WHERE stored_filename = ? COLLATE NOCASE LIMIT 1", (filename,)
    ) is not None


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


def get_user(user_id: int) -> dict | None:
    """Return one user by id, or None."""
    if not _valid_user_id(user_id):
        return None
    return _fetch_one("SELECT * FROM users WHERE id = ?", (user_id,))


# --- Ownership transfers (SCRUM-23/24) --------------------------------------
# The raw token is never stored: only its SHA-256 hash. Timestamps are UTC
# strings "YYYY-MM-DD HH:MM:SS" so they compare correctly as text.
# Documents have no owner column, so they follow the purchase automatically.

TRANSFER_TTL = timedelta(hours=24)
_TS_FORMAT = "%Y-%m-%d %H:%M:%S"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _ts(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime(_TS_FORMAT)


def hash_transfer_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()


def create_transfer(purchase_id: int, user_id: int, now: datetime | None = None) -> str | None:
    """Issue a new transfer token for a purchase owned by user_id.

    Any earlier pending transfer for the purchase is cancelled in the same
    transaction (reissue). Returns the raw token (show it once, never store
    it), or None if user_id does not own the purchase.
    """
    if not _valid_user_id(user_id):
        return None
    token = secrets.token_urlsafe(32)
    with closing(get_connection()) as connection:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            if not _owns_active_purchase(connection, purchase_id, user_id):
                return None
            now = now or _utc_now()
            _cancel_pending_transfers(connection, purchase_id)
            connection.execute(
                "INSERT INTO transfers "
                "(purchase_id, from_user_id, token_hash, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (purchase_id, user_id, hash_transfer_token(token),
                 _ts(now), _ts(now + TRANSFER_TTL)),
            )
    return token


def get_pending_transfer_for_user(purchase_id: int, user_id: int,
                                  now: datetime | None = None) -> dict | None:
    """The unexpired pending transfer of a purchase owned by user_id, if any."""
    if not _valid_user_id(user_id):
        return None
    return _fetch_one(
        "SELECT transfers.* FROM transfers JOIN purchases ON purchases.id = transfers.purchase_id "
        "WHERE purchase_id = ? AND from_user_id = ? AND purchases.user_id = from_user_id "
        "AND purchases.deleted_at IS NULL AND status = 'pending' AND expires_at > ?",
        (purchase_id, user_id, _ts(now or _utc_now())),
    )


def cancel_transfer_for_user(purchase_id: int, user_id: int) -> bool:
    """Cancel the pending transfer of a purchase owned by user_id."""
    if not _valid_user_id(user_id):
        return False
    with closing(get_connection()) as connection, connection:
        cursor = connection.execute(
            "UPDATE transfers SET status = 'cancelled' "
            "WHERE purchase_id = ? AND from_user_id = ? AND status = 'pending' "
            "AND EXISTS (SELECT 1 FROM purchases WHERE id = transfers.purchase_id "
            "AND user_id = transfers.from_user_id AND deleted_at IS NULL)",
            (purchase_id, user_id),
        )
    return cursor.rowcount > 0


def _find_transfer(connection, token: str, now: datetime) -> dict | None:
    """The pending, unexpired transfer whose purchase is still owned by its
    sender, joined with the purchase name. None for anything else."""
    # secrets.token_urlsafe(32) produces 43 unpadded base64url characters.
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return None
    row = connection.execute(
        """
        SELECT transfers.*, purchases.name AS purchase_name,
               purchases.category AS purchase_category
        FROM transfers JOIN purchases ON purchases.id = transfers.purchase_id
        WHERE transfers.token_hash = ? AND transfers.status = 'pending'
          AND transfers.expires_at > ?
          AND purchases.user_id = transfers.from_user_id
          AND purchases.deleted_at IS NULL
        """,
        (hash_transfer_token(token), _ts(now)),
    ).fetchone()
    return dict(row) if row is not None else None


def get_transfer_offer(token: str, now: datetime | None = None) -> dict | None:
    """Read-only lookup used to show the confirmation page (changes nothing)."""
    if not isinstance(token, str) or not token:
        return None
    with closing(get_connection()) as connection:
        return _find_transfer(connection, token, now or _utc_now())


def accept_transfer(token: str, user_id: int, now: datetime | None = None) -> str:
    """Accept a transfer for user_id. Returns "ok", "self" or "invalid".

    Validation, the ownership change and consuming the token happen in one
    BEGIN IMMEDIATE transaction, so two simultaneous acceptances cannot both
    succeed. The new owner is always the signed-in user_id, never form input.
    """
    if not _valid_user_id(user_id) or not isinstance(token, str) or not token:
        return "invalid"
    with closing(get_connection()) as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            # A competing writer may have held the lock past the expiry time.
            now = now or _utc_now()
            transfer = _find_transfer(connection, token, now)
            if transfer is None:
                connection.rollback()
                return "invalid"
            if transfer["from_user_id"] == user_id:
                connection.rollback()
                return "self"
            moved = connection.execute(
                "UPDATE purchases SET user_id = ? WHERE id = ? AND user_id = ? AND deleted_at IS NULL",
                (user_id, transfer["purchase_id"], transfer["from_user_id"]),
            ).rowcount
            used = connection.execute(
                "UPDATE transfers SET status = 'accepted', "
                "accepted_by_user_id = ?, accepted_at = ? "
                "WHERE id = ? AND status = 'pending'",
                (user_id, _ts(now), transfer["id"]),
            ).rowcount
            if moved != 1 or used != 1:
                connection.rollback()
                return "invalid"
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    return "ok"
