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

## Receipt scanning on Add Item (SCRUM-37)

Scanning runs locally on the Flask server. Install the Python packages from
`requirements.txt` (including Pillow and pytesseract). The Tesseract executable
and its English language data are a separate installation.

### Windows setup and checks

1. Activate the project virtual environment and run `python -m pip install -r requirements.txt`.
2. Install Tesseract OCR with English language data using a trusted installer.
   Add the directory containing `tesseract.exe` to your user PATH, then reopen
   PowerShell and restart Flask. For the current PowerShell session only, use
   the following example, adjusting the directory to your installation.

   ```powershell
   $env:Path = "C:\Program Files\Tesseract-OCR;$env:Path"
   Get-Command tesseract
   tesseract --version
   tesseract --list-langs
   python -c "import PIL, pytesseract; print(PIL.__version__, pytesseract.__version__, pytesseract.get_tesseract_version())"
   ```

   Check that the language list includes `eng`. Run Flask from the same environment.

### Scan, review and save

Sign in, open **Add Item** and choose one still PNG, JPEG (.jpg or .jpeg) or
WebP receipt. On supported devices, **Take photo** requests the rear camera.
Check the preview, replace or remove the image if necessary, then select
**Scan & Auto-Fill**. Scanning requires JavaScript and creates no purchase or
saved document. A rescan can refresh untouched suggestions. Missing results
and failed scans leave existing values in place. Replacing or removing a photo
clears only its untouched suggestions. Manual entries, corrections and fields
you cleared stay protected on the current page. Review all details and supply
missing information before selecting **Save Item**.

The attachment box starts checked. Preview, scanning and attachment use the
same file, even if OCR fails. If the page reports an optimized JPEG, that copy
is attached. Otherwise the original is attached. View or download it from
Item Details. Uncheck the box to save without a document.
After a server-side form error, select the file again because browsers cannot
restore file inputs. You can also turn off attachment and continue manually.

### Limits and recognition quality

- The browser checks at most 512 KiB of image headers before decoding and
  processes one photo at a time. Input limits are 20 MiB, 25 million pixels
  and 10,000 pixels per side. Use a still PNG, JPEG or WebP with matching
  contents, filename and type. For HEIC, unusually large headers or a failed
  conversion, choose a smaller supported photo or remove it and enter details
  manually.
- The server accepts images up to 16 million pixels and 8192 pixels per side.
  The browser reserves 1 MiB of the 5 MiB request limit for multipart data
  and form fields. Photos within 4 MiB and the server dimensions stay unchanged.
  Larger photos are fitted within 6 million pixels and 4096 pixels per side
  without cropping or enlarging. The browser applies orientation where supported
  and tries up to three JPEG quality settings (0.92, 0.82, 0.72). Attaching
  the optimized file requires browser support for the `formdata` event.
- The server still checks the entire request and validates the submitted file.
  If the server rejects the whole request, it cannot recover the form fields.
  The OCR copy is grayscale, up to 4 million pixels and 4096 pixels per side.
  Enlargement is capped at 2×. Tesseract has a 15-second timeout per scan.
- Use a clear, evenly lit photo of one purchase. OCR uses the default English
  model. Some Turkish labels and US, European and Turkish prices are recognized
  heuristically. There is no currency conversion. Final totals take precedence
  over payments. A payment alone needs evidence such as a zero balance or a
  paid-in-full statement. Conflicting totals can leave the price blank.
  Ambiguous numeric dates use day/month/year. Verify dates
  when the receipt contains several dates or uses month/day/year. Missing
  warranty periods must be entered manually.
- If Tesseract is missing, times out, or cannot recognize the receipt, the page
  reports the problem and manual entry remains available. Image attachments
  still require Pillow. Without it, remove the file or disable attachment.
- **R07 remains open.** Purchase and document rows commit together in SQLite.
  The application attempts to remove its newly created file on write or
  transaction failure. SQLite and the filesystem cannot commit atomically.
  A process crash or failed cleanup can still leave an unreferenced file.

### Automated checks

From the repository root with the virtual environment active, run

```powershell
python -m pytest -q tests/test_receipt_ocr.py -rs
python -m pytest -q test_smoke_skeleton.py tests --tb=line -rfEs
node --check static/js/main.js
node --test tests/test_receipt_scanner.js
```

The real-engine test uses a synthetic receipt and is skipped if Tesseract is
absent from PATH. Other tests exercise parsing, validation, simulated failures,
access control and temporary storage. JavaScript checks use a recent Node.js
with File and FormData. They simulate the camera, DOM, decoding and Canvas.
On a phone, check the preview orientation and text, then save and download
the optimized image to confirm the actual browser upload. Flask runs without Node.js.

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