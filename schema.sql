-- Warranty Guard database schema (SCRUM-27).
-- Executed by database.init_db(). Safe to run repeatedly.
-- Expiration date and warranty status are NOT stored: they are calculated
-- from purchase_date and warranty_months by warranty.py (SCRUM-20/21).

CREATE TABLE IF NOT EXISTS purchases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    brand TEXT,
    model TEXT,
    purchase_date TEXT NOT NULL,          -- ISO 8601: YYYY-MM-DD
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

-- User accounts (SCRUM-13). Emails are stored lowercase and compared
-- case-insensitively. password_hash holds a Werkzeug scrypt hash; plaintext
-- is never stored.
-- purchases.user_id (owner) is added by database.migrate(), not here, so that
-- fresh and existing Sprint 1 databases go through the same migration path.
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE
        CHECK (length(email) BETWEEN 3 AND 254),
    password_hash TEXT NOT NULL CHECK (length(password_hash) > 0),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Ownership transfers (SCRUM-23/24). Only a SHA-256 hash of the random
-- transfer token is stored; the token itself exists only in the QR code/link
-- shown once to the owner. status: pending -> accepted | cancelled.
-- At most one pending transfer per purchase (reissue cancels the old one).
-- Install the table and index together on both new and existing databases.
BEGIN;
CREATE TABLE IF NOT EXISTS transfers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    purchase_id INTEGER NOT NULL
        REFERENCES purchases(id) ON DELETE CASCADE,
    from_user_id INTEGER NOT NULL REFERENCES users(id),
    token_hash TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'accepted', 'cancelled')),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    accepted_by_user_id INTEGER REFERENCES users(id),
    accepted_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_transfers_one_pending
    ON transfers(purchase_id) WHERE status = 'pending';
COMMIT;
