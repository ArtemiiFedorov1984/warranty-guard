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
)
from warranty import calculate_expiration_date, get_warranty_status
from document_upload import document_upload_bp, format_size_limit, wants_json_response
from document_view import document_view_bp, list_purchase_documents
from auth import current_user_id, init_app as init_auth

ROOT = Path(__file__).resolve().parent

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
app.config["UPLOAD_FOLDER"] = str(ROOT / "uploads")
app.register_blueprint(document_upload_bp)
app.register_blueprint(document_view_bp)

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

    for item in purchases:
        expiration_date = calculate_expiration_date(
            item["purchase_date"],
            item["warranty_months"]
        )

        item["expiration_date"] = expiration_date.isoformat()
        item["status"] = get_warranty_status(expiration_date)
        item["days_remaining"] = (expiration_date - date.today()).days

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
    item["status"] = get_warranty_status(expiration_date)
    item["days_remaining"] = (expiration_date - date.today()).days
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


@app.post("/items")
def save_item():
    name = request.form.get("name", "").strip()
    category = request.form.get("category", "").strip()
    purchase_date = request.form.get("purchase_date", "").strip()
    warranty_raw = request.form.get("warranty_months", "").strip()
    price_raw = request.form.get("price", "").strip()

    allowed_categories = {
        "Electronics",
        "Home Appliances",
        "Computer Components",
        "Musical Instruments",
        "Other",
    }

    if not name or len(name) > 100:
        return invalid_form("Invalid product name")

    if category not in allowed_categories:
        return invalid_form("Invalid category")

    try:
        parsed_date = date.fromisoformat(purchase_date)
        warranty_months = int(warranty_raw)
    except ValueError:
        return invalid_form("Invalid purchase date or warranty duration")

    if warranty_months <= 0:
        return invalid_form("Warranty duration must be positive")

    if not warranty_end_is_representable(parsed_date, warranty_months):
        return invalid_form("Warranty duration is too long for this purchase date")

    price = None

    if price_raw:
        try:
            price_value = Decimal(price_raw)
        except InvalidOperation:
            return invalid_form("Invalid price")

        if not price_value.is_finite() or price_value < 0:
            return invalid_form("Invalid price")

        price = float(price_value)

        if not math.isfinite(price):
            return invalid_form("Invalid price")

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

    # Owner comes from the session only, never from submitted form fields.
    new_id = create_purchase(data, user_id=current_user_id())

    return redirect(f"/items/{new_id}")


if __name__ == "__main__":
    # Debug mode is never hard-coded on; use `flask --app app run --debug`
    # explicitly for local development only.
    app.run(debug=False)
