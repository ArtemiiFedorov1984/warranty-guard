# Warranty Guard

Warranty Guard is a local, server-rendered Flask + SQLite web application for managing important purchases, warranty expiration dates, and supporting receipt documents.

> **Scope Notice:** This Sprint 1 release is a local single-user prototype without user authentication. Do not deploy publicly or store sensitive personal documents.

## Tech Stack
- **Backend:** Python 3, Flask, Jinja2
- **Database:** SQLite (`instance/warranty_guard.sqlite3`, auto-created locally at runtime)
- **Frontend:** Server-rendered HTML5, responsive CSS (`static/css/style.css`), minimal JavaScript
- **Testing:** `pytest`

## Prerequisites
- Python 3.10+ installed locally
- Git access to `https://github.com/ArtemiiFedorov1984/warranty-guard`

## Quick Start (Clean Setup)

1. **Clone the repository and enter the project folder:**
   ```bash
   git clone https://github.com/ArtemiiFedorov1984/warranty-guard.git
   cd warranty-guard
   ```

2. **Create and activate a virtual environment:**
   - **macOS / Linux:**
     ```bash
     python3 -m venv .venv
     source .venv/bin/activate
     ```
   - **Windows (PowerShell):**
     ```powershell
     py -m venv .venv
     .venv\Scripts\Activate.ps1
     ```

3. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

4. **Run the automated checks:**
   ```bash
   python -m pytest -q
   ```

5. **Start the Flask development server:**
   ```bash
   flask --app app run
   ```

6. **Verify in your browser or terminal:**
   - Dashboard: `http://127.0.0.1:5000/`
   - Health check: `http://127.0.0.1:5000/health` (returns `{"status": "ok"}`)

## Accounts & Secret Key (Sprint 2)
- **Register:** `http://127.0.0.1:5000/register` (email + password, 8-128 characters). Passwords are stored only as Werkzeug scrypt hashes.
- **Secret key:** set `WARRANTY_GUARD_SECRET_KEY` to a long random value before starting the server. Never commit it. Without it, a random key is generated at startup (fine for local use; sessions reset on restart).
  - macOS / Linux: `export WARRANTY_GUARD_SECRET_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"`
  - Windows (PowerShell): `$env:WARRANTY_GUARD_SECRET_KEY = python -c "import secrets; print(secrets.token_hex(32))"`
- **Database migration:** on startup `init_db()` upgrades an existing Sprint 1 database in place (adds `purchases.user_id`, tracked with `PRAGMA user_version`). It only adds a column and an index; existing purchases and documents are kept and are not assigned to any account. Copy `instance/warranty_guard.sqlite3` first if you want a backup.
- **Tests** never use `instance/`: `conftest.py` points the database at a temporary file.

## Shared Architecture & Team Workflow
- **Team Blueprint & Contracts:** See `Technical Architecture/Warranty_Guard_Team_Blueprint_EN.pdf` and `Tasks/Warranty_Guard_12_Task_Developer_Handbook.pdf` in the team delivery pack.
- **Git & PR Rules:** See [`docs/TEAM_WORKFLOW.md`](docs/TEAM_WORKFLOW.md). Never commit `.venv/`, `instance/`, `uploads/`, `*.sqlite3`, `*.db`, or secrets.

## Purchase Editing and Deletion Policy

### Editing Purchases

- Users can edit their own purchased items.
- The same validation rules apply to creating and editing purchases.
- Warranty expiration dates and statuses are recalculated
  when relevant purchase information changes.
- Associated documents remain unchanged when a purchase is edited.

### Deleting Purchases

- Users can only delete purchases that belong to their accounts.
- Explicit confirmation is required before deletion.
- Deleting a purchase permanently removes its database record
  and all associated document records.
- Associated physical files are also removed from the upload directory.
- Missing physical files do not prevent purchase deletion.
- Other purchases and their documents remain unaffected.
- Edit and delete requests are protected by access control
  and CSRF validation.

### Known Limitations

- Deleted purchases and documents cannot currently be restored.
- If physical file removal fails, the purchase and its document
  records remain deleted. The application reports the error
  and logs the cleanup failure.
- Automatic recovery and file cleanup retries are not currently
  supported.
- A recycle bin and document recovery may be introduced
  in a future version.