import math
import os
import sqlite3
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, jsonify, render_template, request, redirect, url_for, abort, flash
from werkzeug.exceptions import NotFound, RequestEntityTooLarge
from database import (
    init_db,
    create_purchase,
    get_purchase_for_user,
    list_purchases_for_user,
    update_purchase_for_user,
    move_purchase_to_bin,
    list_deleted_purchases_for_user,
    restore_purchase_for_user,
    delete_purchase_for_user,
    update_document_for_user,
    delete_document_for_user,
    document_file_is_referenced,
    create_transfer as create_transfer_record,
    get_pending_transfer_for_user,
    cancel_transfer_for_user,
    get_transfer_offer,
    accept_transfer as accept_transfer_record,
)
from warranty import (
    STATUS_PRIORITY,
    calculate_expiration_date,
    get_days_remaining,
    get_warranty_coverage_percent,
    get_warranty_status,
)
from purchase_search import MAX_QUERY_LENGTH, SORT_OPTIONS, PurchaseSearch
from document_metadata import DocumentMetadataError
from document_upload import (
    DEFAULT_UPLOAD_FOLDER,
    DocumentUploadError,
    document_upload_bp,
    format_size_limit,
    store_document_file,
    submitted_document_type,
    wants_json_response,
)
from receipt_ocr import ALLOWED_CATEGORIES, ReceiptOCRError, receipt_ocr_bp, validate_receipt_image
from document_view import DocumentNotFoundError, display_date, document_listing, document_view_bp
from auth import current_user_id, init_app as init_auth

app = Flask(__name__)
app.jinja_env.globals["purchase_categories"] = ALLOWED_CATEGORIES
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
app.config["UPLOAD_FOLDER"] = str(DEFAULT_UPLOAD_FOLDER)
app.config["TRANSFER_ORIGIN"] = os.environ.get(
    "WARRANTY_GUARD_TRANSFER_ORIGIN", "http://127.0.0.1:5000"
)
app.register_blueprint(document_upload_bp)
app.register_blueprint(document_view_bp)
app.register_blueprint(receipt_ocr_bp)

DEFAULT_UPLOAD_FOLDER.mkdir(exist_ok=True)

# Create the tables on startup so a fresh clone works. Safe to repeat
# (CREATE TABLE IF NOT EXISTS). Tests point database.DATABASE_PATH at a
# temporary file and call init_db() themselves.
init_db()

# User accounts (SCRUM-13): secret key from the environment, CSRF helper and
# the /register routes.
init_auth(app)


@app.get("/health")
def health():
    return {"status": "ok"}, 200


def add_warranty_details(item: dict, today: date) -> None:
    """Prepare the same warranty values for the dashboard and item details."""
    purchase_date = date.fromisoformat(item["purchase_date"])
    expiration_date = calculate_expiration_date(purchase_date, item["warranty_months"])
    item["expiration_date"] = expiration_date.isoformat()
    item["status"] = get_warranty_status(expiration_date, today)
    item["days_remaining"] = get_days_remaining(expiration_date, today)
    item["coverage_percent"] = get_warranty_coverage_percent(
        purchase_date, expiration_date, item["days_remaining"]
    )


def dashboard_purchases(today: date) -> list[dict]:
    """Scope the collection before computing any counts or search results."""
    purchases = list_purchases_for_user(current_user_id())
    for item in purchases:
        add_warranty_details(item, today)
    return purchases


@app.get("/")
def dashboard():
    if request.args.get("clear") == "1":
        keep = ("category", "status", "expires_from", "expires_to", "sort")
        filters = {key: request.args[key] for key in keep if request.args.get(key)}
        return redirect(url_for("dashboard", **filters))

    search = PurchaseSearch.from_args(request.args, ALLOWED_CATEGORIES)
    today = date.today()
    purchases = dashboard_purchases(today)
    return render_template(
        "index.html",
        purchases=search.results(purchases, today),
        total_purchases=len(purchases),
        status_counts=Counter(item["status"] for item in purchases),
        search=search,
        max_query_length=MAX_QUERY_LENGTH,
        warranty_statuses=STATUS_PRIORITY,
        sort_options=SORT_OPTIONS,
    )


@app.get("/purchases/suggestions")
def purchase_suggestions():
    search = PurchaseSearch.from_args(request.args, ALLOWED_CATEGORIES)
    if search.error or len(search.q.strip()) < 2:
        return jsonify([])

    today = date.today()
    matches = search.results(dashboard_purchases(today), today, suggestions=True)
    return jsonify([
        {
            "name": item["name"],
            "purchased": display_date(item["purchase_date"]),
            "url": url_for("item_details", item_id=item["id"]),
        }
        for item in matches[:5]
    ])


def render_item_details(item_id: int, upload_error: str | None = None, status: int = 200):
    """Render the item details page, optionally showing a document upload error."""
    # Same 404 for missing, foreign and legacy purchases.
    item = get_purchase_for_user(item_id, current_user_id())

    if item is None:
        abort(404)

    add_warranty_details(item, date.today())
    try:
        listing = document_listing(item_id)
    except DocumentNotFoundError:
        abort(404)

    return render_template(
        "item_details.html",
        item=item,
        **listing,
        pending_transfer=get_pending_transfer_for_user(item_id, current_user_id()),
        upload_error=upload_error,
    ), status


app.config["RENDER_ITEM_UPLOAD_ERROR"] = render_item_details


@app.errorhandler(RequestEntityTooLarge)
def handle_request_too_large(_exc):
    """Show a clear error when an upload exceeds MAX_CONTENT_LENGTH without leaking IDs."""
    if current_user_id() is None:
        return redirect(url_for("auth.login"), code=303)

    limit = app.config.get("MAX_CONTENT_LENGTH") or (5 * 1024 * 1024)
    size_label = format_size_limit(limit) if isinstance(limit, int) and limit > 0 else "5 MB"
    message = f"Document is too large. Maximum allowed file size is {size_label}."

    if request.endpoint == "receipt_ocr.scan_receipt":
        return jsonify({"error": f"Receipt upload is too large. Keep the request under {size_label}."}), 413

    if request.endpoint == "save_item":
        return render_template(
            "form_error.html",
            message=f"Upload exceeds {size_label}. Go back and choose a smaller receipt or save without it.",
        ), 413

    if request.endpoint == "document_upload.upload_document":
        purchase_id = (request.view_args or {}).get("purchase_id")
        if not isinstance(purchase_id, int) or get_purchase_for_user(purchase_id, current_user_id()) is None:
            return NotFound().get_response(request.environ)
        if wants_json_response():
            return jsonify({"error": message}), 413
        return render_item_details(purchase_id, upload_error=message, status=413)

    return render_template("form_error.html", message=message), 413


@app.get("/items/<int:item_id>")
def item_details(item_id):
    return render_item_details(item_id)


@app.get("/items/new")
def add_item():
    return render_template("add_item.html")


def wants_receipt():
    values = request.form.getlist("attach_receipt")
    return not values or "1" in values


def invalid_form(message, status=400):
    """Show the add form again with the error and the submitted values."""
    retry = bool(request.files.get("receipt_image")) or request.form.get("receipt_retry") == "1"
    return render_template(
        "add_item.html", error=message, form=request.form,
        attach_receipt=wants_receipt(), receipt_retry=retry,
    ), status


def warranty_end_is_representable(start, months):
    """False if start + months would pass the last supported date (9999-12)."""
    end_month_index = start.year * 12 + (start.month - 1) + months
    return end_month_index <= date.max.year * 12 + 11


def validate_purchase_form(form):
    """Validate purchase fields for both creation and editing."""
    name = form.get("name", "").strip()
    category = form.get("category", "").strip()
    purchase_date = form.get("purchase_date", "").strip()
    warranty_raw = form.get("warranty_months", "").strip()
    price_raw = form.get("price", "").strip()

    if not name or len(name) > 100:
        return None, "Invalid product name"

    if category not in ALLOWED_CATEGORIES:
        return None, "Invalid category"

    try:
        parsed_date = date.fromisoformat(purchase_date)
        warranty_months = int(warranty_raw)
    except ValueError:
        return None, "Invalid purchase date or warranty duration"

    if warranty_months <= 0:
        return None, "Warranty duration must be positive"

    if not warranty_end_is_representable(parsed_date, warranty_months):
        return None, "Warranty duration is too long for this purchase date"

    price = None

    if price_raw:
        try:
            price_value = Decimal(price_raw)
        except InvalidOperation:
            return None, "Invalid price"

        if not price_value.is_finite() or price_value < 0:
            return None, "Invalid price"

        price = float(price_value)

        if not math.isfinite(price):
            return None, "Invalid price"

    data = {
        "name": name,
        "category": category,
        "brand": request.form.get("brand", "").strip() or None,
        "model": request.form.get("model", "").strip() or None,
        "purchase_date": parsed_date.isoformat(),
        "warranty_months": warranty_months,
        "retailer": request.form.get("retailer", "").strip() or None,
        "price": price,
    }

    return data, None


@app.post("/items")
def save_item():
    data, error = validate_purchase_form(request.form)

    if error is not None:
        return invalid_form(error)

    user_id = current_user_id()
    attach = wants_receipt()
    receipt = request.files.get("receipt_image") if attach else None
    try:
        document_type = submitted_document_type("Receipt")
        if receipt:
            validate_receipt_image(receipt)
            with store_document_file(receipt) as metadata:
                metadata["document_type"] = document_type
                new_id = create_purchase(data, user_id=user_id, receipt=metadata)
        elif attach and request.form.get("receipt_retry") == "1":
            return invalid_form("The receipt is missing. Select it again or turn off attachment.")
        else:
            new_id = create_purchase(data, user_id=user_id)
    except (ReceiptOCRError, DocumentUploadError) as exc:
        return invalid_form(str(exc), exc.status_code)
    except (OSError, sqlite3.Error):
        app.logger.exception("Failed to save purchase or receipt")
        return invalid_form("Could not save the purchase. Please try again.", 503)

    return redirect(f"/items/{new_id}")


@app.route("/items/<int:item_id>/edit", methods=["GET", "POST"])
def edit_item(item_id):
    user_id = current_user_id()
    item = get_purchase_for_user(item_id, user_id)

    if item is None:
        abort(404)

    if request.method == "POST":
        data, error = validate_purchase_form(request.form)

        if error is not None:
            return render_template(
                "add_item.html",
                form=request.form,
                error=error,
                edit_mode=True,
                item_id=item_id,
            ), 400

        if not update_purchase_for_user(item_id, user_id, data):
            abort(404)

        return redirect(url_for("item_details", item_id=item_id))

    form = {
        key: value if value is not None else ""
        for key, value in item.items()
    }

    return render_template(
        "add_item.html",
        form=form,
        edit_mode=True,
        item_id=item_id,
    )


# --- Recycle Bin (SCRUM-45) ------------------------------------------------

def _recycle_bin_error(item_id):
    app.logger.exception("Failed to change recycle bin state for purchase %s", item_id)
    return render_template(
        "form_error.html",
        message="Could not update the purchase. Please reload the page and try again.",
    ), 503


@app.post("/items/<int:item_id>/delete")
def delete_item(item_id):
    if request.form.getlist("confirm_delete") != ["yes"]:
        return render_template(
            "form_error.html",
            message="Confirm that you want to move this purchase to the Recycle Bin.",
        ), 400

    try:
        moved = move_purchase_to_bin(item_id, current_user_id())
    except sqlite3.Error:
        return _recycle_bin_error(item_id)
    if not moved:
        abort(404)
    flash("Purchase moved to the Recycle Bin. You can restore it with its documents.", "success")
    return redirect(url_for("dashboard"), code=303)


@app.get("/recycle-bin")
def recycle_bin():
    return render_template(
        "recycle_bin.html", purchases=list_deleted_purchases_for_user(current_user_id())
    )


@app.post("/recycle-bin/<int:item_id>/restore")
def restore_item(item_id):
    try:
        restored = restore_purchase_for_user(item_id, current_user_id())
    except sqlite3.Error:
        return _recycle_bin_error(item_id)
    if not restored:
        abort(404)
    flash("Purchase and its documents restored to My Purchases.", "success")
    return redirect(url_for("recycle_bin"), code=303)


def _remove_document_file(filename: str) -> None:
    """Only remove a direct child of the configured storage directory."""
    if (not isinstance(filename, str) or not filename or filename.endswith((".", " "))
            or any(char in filename for char in "/\\:") or Path(filename).name != filename):
        raise ValueError("Unsafe document filename")
    upload_dir = Path(app.config["UPLOAD_FOLDER"]).resolve()
    file_path = upload_dir / filename
    if file_path.is_symlink() or file_path.resolve().parts != file_path.parts:
        raise ValueError("Unsafe document path")
    if document_file_is_referenced(filename):
        raise ValueError("Document file is still referenced")
    file_path.unlink(missing_ok=True)


@app.post("/recycle-bin/<int:item_id>/delete")
def permanently_delete_item(item_id):
    if request.form.getlist("confirm_permanent_delete") != ["yes"]:
        return render_template(
            "form_error.html", message="Permanent deletion must be confirmed."
        ), 400

    try:
        filenames = delete_purchase_for_user(item_id, current_user_id())
    except sqlite3.Error:
        return _recycle_bin_error(item_id)
    if filenames is None:
        abort(404)

    # SQLite has committed. Log failures and still try every other file.
    cleanup_failed = False
    for filename in filenames:
        try:
            _remove_document_file(filename)
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            cleanup_failed = True
            app.logger.exception(
                "Failed to remove document for purchase %s",
                item_id,
            )

    if cleanup_failed:
        return render_template(
            "form_error.html",
            message=(
                "The purchase was deleted, but some document "
                "files could not be removed."
            ),
        ), 500

    flash("Purchase permanently deleted.", "success")
    return redirect(url_for("recycle_bin"), code=303)


# --- Document management (SCRUM-47) ---------------------------------------

def _document_error(message: str, status: int):
    if wants_json_response():
        return jsonify(error=message), status
    return render_template("form_error.html", message=message), status


def _document_success(purchase_id: int, message: str):
    if wants_json_response():
        return jsonify(message=message)
    flash(message, "success")
    return redirect(url_for("item_details", item_id=purchase_id, _anchor="documents-heading"), code=303)


@app.post("/items/<int:purchase_id>/documents/<int:doc_id>/edit")
def edit_document(purchase_id: int, doc_id: int):
    names = request.form.getlist("display_stem")
    types = request.form.getlist("document_type")
    if len(names) != 1 or len(types) != 1:
        return _document_error("Enter one document name and choose one type.", 400)
    try:
        updated = update_document_for_user(purchase_id, doc_id, current_user_id(), names[0], types[0])
    except DocumentMetadataError as exc:
        return _document_error(str(exc), 400)
    except sqlite3.Error:
        app.logger.error("Failed to update document %s", doc_id)
        return _document_error("Could not update the document. Please try again.", 503)
    if not updated:
        abort(404)
    return _document_success(purchase_id, "Document updated.")


@app.post("/items/<int:purchase_id>/documents/<int:doc_id>/delete")
def delete_document(purchase_id: int, doc_id: int):
    confirmation = "confirm_document_delete"
    if (request.form.getlist(confirmation) != ["yes"]
            or confirmation in request.args or confirmation in request.files):
        return _document_error("Confirm permanent deletion of this document.", 400)
    try:
        filename = delete_document_for_user(purchase_id, doc_id, current_user_id())
    except sqlite3.Error:
        app.logger.error("Failed to delete document %s", doc_id)
        return _document_error("Could not delete the document. Please try again.", 503)
    if filename is None:
        abort(404)
    try:
        _remove_document_file(filename)
    except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
        app.logger.error("File cleanup failed for document %s (%s)", doc_id, type(exc).__name__)
        return _document_error(
            "The document was removed from the list, but its file could not be removed.", 500
        )
    return _document_success(purchase_id, "Document permanently deleted.")


# --- Ownership transfer (SCRUM-23 issue, SCRUM-24 accept) ------------------

def _transfer_origin() -> str | None:
    """Build invitations only for the configured origin, never the request Host."""
    origin = app.config["TRANSFER_ORIGIN"]
    if not origin or len(origin) > 300 or "\\" in origin or any(c.isspace() for c in origin):
        return None
    try:
        parts = urlsplit(origin)
        if (parts.scheme not in ("http", "https") or not parts.hostname or parts.port == 0
                or parts.username is not None or parts.path not in ("", "/")
                or "?" in origin or "#" in origin):
            return None
    except ValueError:
        return None
    return f"{parts.scheme}://{parts.netloc}"


def _transfer_message(message: str, status: int):
    return render_template("form_error.html", message=message), status


@app.post("/items/<int:item_id>/transfer")
def create_transfer(item_id):
    """Owner issues (or re-issues) a transfer invitation and sees its QR once."""
    origin = _transfer_origin()
    if not origin:
        return _transfer_message("The transfer site address is not configured correctly.", 503)
    token = create_transfer_record(item_id, current_user_id())
    if token is None:
        abort(404)
    # A concurrent cancellation or reissue may have replaced this exact invitation.
    offer = get_transfer_offer(token)
    if offer is None:
        return _transfer_message("This invitation is no longer available. Check the purchase.", 409)
    link = origin + url_for("transfer_offer", token=token, _external=False)
    try:
        import segno
    except ImportError:
        # The private link remains usable if the local QR dependency is missing.
        qr_svg = None
    else:
        qr_svg = segno.make(link, error="m").svg_inline(scale=6, border=4, omitsize=True)
    return render_template("transfer_created.html", offer=offer, link=link, qr_svg=qr_svg)


@app.post("/items/<int:item_id>/transfer/cancel")
def cancel_transfer(item_id):
    cancel_transfer_for_user(item_id, current_user_id())
    return redirect(url_for("item_details", item_id=item_id), code=303)


@app.get("/transfer/accept")
def transfer_offer():
    """Confirmation page. A GET (e.g. scanning the QR) never changes anything."""
    tokens = request.args.getlist("token")
    token = tokens[0] if len(tokens) == 1 else ""
    offer = get_transfer_offer(token)
    if offer is None:
        return _transfer_message(
            "This transfer link is invalid, expired or has already been used.", 404
        )
    if offer["from_user_id"] == current_user_id():
        return _transfer_message("You already own this purchase.", 400)
    return render_template("transfer_accept.html", offer=offer, token=token)


@app.post("/transfer/accept")
def accept_transfer():
    """Recipient confirms. CSRF and login are enforced by auth.py guards."""
    if request.form.getlist("confirm_transfer") != ["yes"]:
        return _transfer_message("Accepting a transfer must be confirmed.", 400)
    tokens = request.form.getlist("token")
    result = accept_transfer_record(tokens[0] if len(tokens) == 1 else "", current_user_id())
    if result == "self":
        return _transfer_message("You already own this purchase.", 400)
    if result != "ok":
        return _transfer_message(
            "This transfer link is invalid, expired or has already been used.", 404
        )
    return redirect(url_for("dashboard"), code=303)


if __name__ == "__main__":
    # Debug mode is never hard-coded on; use `flask --app app run --debug`
    # explicitly for local development only.
    app.run(debug=False)
