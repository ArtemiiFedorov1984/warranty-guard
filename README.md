# Warranty Guard

Warranty Guard is a local, server-rendered Flask + SQLite web application for managing important purchases, warranty expiration dates, and supporting receipt documents.

> **Scope Notice:** This university prototype supports separate accounts and purchase transfers. Use synthetic data for testing. Do not expose the development server publicly or store sensitive personal documents.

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
- **Database migration** runs on startup. `init_db()` creates the transfers table and pending invitation index if absent. Version 1 adds `purchases.user_id` and its index. Version 2 adds the nullable UTC timestamp `purchases.deleted_at`. Existing purchases start with a null timestamp and keep their owners, document links and invitations. Legacy purchases remain unassigned. Subsequent starts preserve the Recycle Bin.
- **Tests** use temporary database and upload paths set by `conftest.py` before the app loads.

## Managing documents on Item Details (SCRUM-47)

In **Documents**, choose a file and a document type, then select **Upload
Document**. The five choices are **Receipt**, **Warranty Certificate**,
**Invoice**, **Manual** and **Other**. A regular upload defaults to **Other**
when the type is omitted. An empty, unknown or repeated type is rejected.
On Add Item, saving a checked receipt attachment defaults to **Receipt**.
Scanning alone or saving with the box unchecked creates no attachment.

Startup migration v3 adds `documents.document_type` (default `Other`) and
nullable `documents.display_name`. Existing documents, including those in the
Recycle Bin, keep their original names and start as **Other** regardless of
their filenames. The migration keeps the existing UTC `uploaded_at` timestamps,
IDs, ownership, transfers and files in place. It runs once on fresh installs
and upgrades. A missing display name falls back to `original_filename`.

- **Sort** by displayed name, type or upload date in either direction.
  Names and types ignore case. Dates use the stored UTC timestamp. Ties
  keep ascending document ID. Item Details and `GET /items/<id>/documents`
  accept `sort=name|type|date` and `direction=asc|desc` (ascending if omitted).
  No sort, invalid values or duplicate parameters keep the original order
  by ascending ID. The list endpoint returns JSON by default and an HTML
  fragment with `format=html`.
- **View** opens the file in a new tab. **Download** uses the original safe
  upload name. **Edit** changes the type or display name for any document.
  Edit only the stem, up to 120 Unicode characters. Surrounding whitespace
  is trimmed. Empty names, path components, separators, colons and control
  characters are rejected. The original extension stays fixed. A legacy
  name without an extension has no suffix. Labels never change the stored
  path, file contents, MIME type or response filename.
- **Delete** shows the exact name. Choose **Cancel** to close the warning
  or **Delete Document Permanently** to remove just this document. This
  cannot be undone. The purchase and any other attachments remain. There
  is no document bin. You can upload again after removing the last file.

Only the signed-in owner of an active purchase can access its documents.
Changes require a CSRF-protected POST. The app checks ownership again at
write time. Transfers preserve documents and give access to the new owner.
Moving a purchase to the Recycle Bin hides its documents and blocks changes.
Restore preserves labels and types. Permanently deleting the purchase
removes all remaining documents.

For individual deletion, SQLite commits before file cleanup. A failed
transaction leaves the document and file in place (HTTP 503). Cleanup uses
only the stored filename and checks the upload directory, symbolic links
and remaining references. An already absent file counts as removed. After a
cleanup failure the app logs the problem and reports HTTP 500. The document
is already gone from the list. A failed cleanup or process crash can leave
an orphan file because SQLite and storage cannot commit together. **R07
remains open** and there is no automatic retry.

Run the focused and full checks from the repository root in PowerShell.
Use the interpreter that matches the installed Pillow extension. Tests
redirect database and upload paths before application initialization.

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q tests/test_document_management.py tests/test_migration.py --tb=line -rfEs
.\.venv\Scripts\python.exe -B -m pytest -q test_smoke_skeleton.py tests --tb=line -rfEs
node --test tests/test_receipt_scanner.js tests/test_purchase_search.js
node --check static/js/main.js
node --check static/js/purchase_search.js
```

On desktop and mobile, try a long name, both sort directions, keyboard
navigation, Cancel, deleting the last document and uploading again.

## Finding purchases on the Dashboard (SCRUM-46)

Search your own **product names, brands, models and retailers**. Press Enter or
select **Search** for all results. The GET form also works without JavaScript.
**Clear search** keeps the filters and sort order. **Reset All** restores the
full collection and default order. Summary cards count all your purchases
outside the Recycle Bin. The count below the controls shows how many match.

- Search accepts up to 100 characters. It ignores case and extra whitespace
  and compares Unicode text without changing saved values or correcting your
  query. A whole field ranks above a substring, which ranks above a typo.
  For example, `Logitec` is already a substring of `Logitech`.
- For queries with at least four letters, a single word can match a word in a
  longer field. A phrase is compared with a complete field. Fuzzy comparisons
  accept only letters and spaces, so numbers and mixed model codes need an
  exact match or substring. Python's `SequenceMatcher` must score at least
  0.88 for 4–5 characters, 0.83 for 6–7 and 0.875 for 8 or more. This allows
  an extra or missing letter in short words such as `Sonny` for `Sony`, while
  substitutions and adjacent swaps need longer words. At most one such edit
  is allowed. Search runs in memory over the signed-in user's purchases.
- Combine category, warranty status and either or both **expiration** dates.
  All conditions must match, including the boundary dates. Expiring Soon
  includes today through day 30. Earlier dates are Expired and later dates
  are Active. Correct invalid or reversed dates before applying the filters.
- **Warranty Priority** orders each relevance tier by Expiring Soon, Active,
  then Expired, with the earliest expiration first in each group. An empty
  query uses this warranty order alone. Sorting by product name, purchase date
  or warranty expiration in either direction overrides relevance across all
  matches. Equal keys keep the newest purchase ID first.
- With JavaScript, typing at least two characters and pausing for 300 ms shows
  up to five suggestions using the current filters and relevance order, even
  when the results have a different sort order. Click, tap or focus a link
  with Tab or the arrow keys and press Enter to open Item Details. Escape
  closes the suggestions.

Run the focused checks from the repository root with the virtual environment active.
The Node.js tests simulate browser behavior. Check layout, focus and touch
interaction separately on desktop and mobile.

```powershell
python -m pytest -q tests/test_purchase_search.py --tb=line -rfEs
node --check static/js/purchase_search.js
node --test tests/test_purchase_search.js
```

## Transferring a purchase (SCRUM-23 and SCRUM-24)

Install the dependencies in the project virtual environment with
`python -m pip install -r requirements.txt`. Segno generates the QR locally.
If Segno is missing, the page reports it and still displays the private link.

1. **Sender.** Open Item Details and choose **Create Transfer QR**.
   Share the code or link privately. Anyone with it can sign in to another
   account and claim the purchase. The invitation is shown once, expires
   after 24 hours and can be accepted only once.
2. **Recipient.** Scan with the phone's camera or open the link, then sign
   in to the intended account. Check the purchase and account, select the
   confirmation box and choose **Accept Transfer**. Opening the link alone
   never transfers ownership.
3. **Before acceptance.** The sender can use **Cancel Pending Transfer** on
   Item Details. **Create New Transfer QR** invalidates the previous link.
4. **After acceptance.** The purchase and all attached documents become
   available to the recipient. The sender loses access. Files stay in place.
   Copies that someone already downloaded cannot be revoked.

### Testing with a phone

The default origin is `http://127.0.0.1:5000`. Both `localhost` and
`127.0.0.1` refer to the device opening the link. A phone needs an address
that reaches the computer running Flask. Set `WARRANTY_GUARD_TRANSFER_ORIGIN`
to the trusted origin, including the port when needed, before starting Flask.
Generate a fresh invitation after changing it.

For a short test, use a disposable project copy with synthetic accounts and
files on a trusted private network. Replace the example IP with the computer's
LAN address. Bind only that interface, keep debug mode off and restrict
firewall access to the test device. Stop the server after testing.

```powershell
$env:WARRANTY_GUARD_TRANSFER_ORIGIN = "http://192.168.1.20:5000"
python -m flask --app app --no-debug run --host 192.168.1.20 --port 5000
```

Plain HTTP exposes credentials and links to network observers. Use HTTPS
outside a controlled test. Invitation URLs may remain in browser history.
Keep query strings out of proxy and server logs, including login return URLs.
The application redacts these queries in Werkzeug access logs.

Run the transfer and upload race tests from the repository root.

```powershell
python -m pytest -q tests/test_transfer.py -rs
python -m pytest -q tests/test_document_ownership.py
```

Verify scanning on a real phone separately. Document storage risk R07 remains open.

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

## Editing and recovering purchases (SCRUM-45)

### Editing Purchases

- Users can edit their own purchased items.
- The same validation rules apply to creating and editing purchases.
- Warranty expiration dates and statuses are recalculated
  when relevant purchase information changes.
- Associated documents remain unchanged when a purchase is edited.

### Move to the Recycle Bin

Open **Item Details**, expand **Move to Recycle Bin**, check the confirmation
box and submit. The purchase disappears from My Purchases, warranty counts,
search, suggestions and filters. A pending transfer invitation is cancelled
in the same transaction. Old links and QR codes stop working.

Open **Recycle Bin** in the navigation bar to see your deleted purchases,
most recently deleted first. Each entry shows the deletion time in UTC and
the number of attached document records. There is **no automatic deletion**
or fixed retention period. Only the current owner can move, restore or
permanently delete a purchase. Each action requires a signed-in session
and a CSRF-protected POST.

### Restore a purchase

Choose **Restore**, then **Back to My Purchases**. The app clears the deletion
timestamp. The purchase ID, purchase details, warranty period, document IDs,
filenames and stored files stay in place throughout. Warranty time keeps
running while the purchase is in the bin. Editing, document access and
transfers become available again. Create a new invitation to transfer the
purchase. Restoration cannot recreate a file already missing from storage.

### Delete permanently

In **Recycle Bin**, expand **Delete Permanently** for one purchase, read the
warning, check the confirmation box and submit. **The purchase and its
documents cannot be recovered through the app after this step.**

1. SQLite deletes the purchase and cascades the deletion to its document
   and transfer records. If the transaction fails, it rolls back and file
   cleanup does not start. Reload the bin to check the entry before retrying.
2. After commit, the app removes only the stored filenames recorded for
   that purchase. It checks paths inside the configured upload directory
   and rejects symbolic links. A missing file does not block deletion.
3. If a path is unsafe or a file cannot be removed, the app logs the error,
   tries the remaining files and reports a cleanup failure (HTTP 500).
   The database records stay deleted. A failed cleanup or process crash can
   leave unreferenced files. There is no automatic retry. SQLite and the
   filesystem cannot commit together. **Storage risk R07 remains open.**

### Recycle Bin checks

Run these from the repository root with the project environment active.
The second command covers the related migration, cleanup, authorization,
layout, upload and ownership transfer scenarios.

```powershell
python -m pytest -q tests/test_recycle_bin.py --tb=line -rfEs
python -m pytest -q tests/test_edit_delete_purchases.py tests/test_migration.py tests/test_document_ownership.py tests/test_transfer.py tests/test_shared_layout.py tests/test_access_control.py tests/test_dashboard.py tests/test_purchase_search.py --tb=line -rfEs
```
