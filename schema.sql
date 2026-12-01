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
