import math
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from flask import Flask, jsonify, render_template, request, redirect, url_for, abort
from werkzeug.exceptions import NotFound, RequestEntityTooLarge
from database import (
    init_db,
    create_purchase,
    get_purchase_for_user,
    list_purchases_for_user,
    update_purchase_for_user,
    delete_purchase_for_user,
)
from warranty import (
    calculate_expiration_date,
    get_days_remaining,
    get_warranty_status,
    sort_by_warranty_priority,
)
from document_upload import (
    DocumentUploadError,
    document_upload_bp,
    format_size_limit,
    save_uploaded_document,
    wants_json_response,
)
from receipt_ocr import receipt_ocr_bp
from document_view import document_view_bp, list_purchase_documents
from auth import current_user_id, init_app as init_auth

ROOT = Path(__file__).resolve().parent

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
app.config["UPLOAD_FOLDER"] = str(ROOT / "uploads")
app.register_blueprint(document_upload_bp)
app.register_blueprint(document_view_bp)
app.register_blueprint(receipt_ocr_bp)

(ROOT / "instance").mkdir(exist_ok=True)
(ROOT / "uploads").mkdir(exist_ok=True)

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


@app.get("/")
def dashboard():
    # Only the signed-in user's purchases; legacy (unowned) ones never match.
    purchases = list_purchases_for_user(current_user_id())
    today = date.today()

    for item in purchases:
        expiration_date = calculate_expiration_date(
            item["purchase_date"],
            item["warranty_months"]
        )

        item["expiration_date"] = expiration_date.isoformat()
        item["status"] = get_warranty_status(expiration_date, today)
        item["days_remaining"] = get_days_remaining(expiration_date, today)

    # SCRUM-22: Expiring Soon first, then Active, then Expired; earliest
    # expiration date first within each group.
    purchases = sort_by_warranty_priority(purchases, today)

    return render_template(
        "index.html",
        purchases=purchases
    )


def render_item_details(item_id: int, upload_error: str | None = None, status: int = 200):
    """Render the item details page, optionally showing a document upload error."""
    # Same 404 for missing, foreign and legacy purchases.
    item = get_purchase_for_user(item_id, current_user_id())

    if item is None:
        abort(404)

    expiration_date = calculate_expiration_date(
        item["purchase_date"],
        item["warranty_months"]
    )

    item["expiration_date"] = expiration_date.isoformat()
    today = date.today()
    item["status"] = get_warranty_status(expiration_date, today)
    item["days_remaining"] = get_days_remaining(expiration_date, today)
    documents = list_purchase_documents(item_id)

    return render_template(
        "item_details.html",
        item=item,
        documents=documents,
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
        return jsonify({"error": message}), 413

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


def invalid_form(message):
    """Show the add form again with the error and the submitted values."""
    return render_template(
        "add_item.html", error=message, form=request.form
    ), 400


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

    allowed_categories = {
        "Electronics",
        "Home Appliances",
        "Computer Components",
        "Musical Instruments",
        "Other",
    }

    if not name or len(name) > 100:
        return None, "Invalid product name"

    if category not in allowed_categories:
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
    new_id = create_purchase(data, user_id=user_id)

    receipt_file = request.files.get("receipt_image")
    attach_values = request.form.getlist("attach_receipt")
    attach_receipt = ("1" in attach_values) if attach_values else True
    if attach_receipt and receipt_file is not None and receipt_file.filename:
        try:
            save_uploaded_document(new_id, receipt_file)
        except DocumentUploadError as exc:
            delete_purchase_for_user(new_id, user_id)
            return render_template(
                "add_item.html", error=str(exc), form=request.form
            ), exc.status_code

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

@app.post("/items/<int:item_id>/delete")
def delete_item(item_id):
    if request.form.get("confirm_delete") != "yes":
        return render_template(
            "form_error.html",
            message="Purchase deletion must be confirmed.",
        ), 400

    filenames = delete_purchase_for_user(
        item_id,
        current_user_id(),
    )

    if filenames is None:
        abort(404)

    upload_dir = Path(app.config["UPLOAD_FOLDER"]).resolve()
    cleanup_failed = False

    for filename in filenames:
        try:
            file_path = upload_dir / filename

            if (
                Path(filename).name != filename
                or file_path.is_symlink()
                or file_path.resolve().parent != upload_dir
            ):
                raise ValueError("Unsafe document path")

            file_path.unlink(missing_ok=True)

        except (OSError, ValueError, RuntimeError):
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

    return redirect(url_for("dashboard"), code=303)

if __name__ == "__main__":
    # Debug mode is never hard-coded on; use `flask --app app run --debug`
    # explicitly for local development only.
    app.run(debug=False)
