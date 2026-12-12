import math
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from flask import Flask, render_template, request, redirect, url_for, abort
from database import (
    init_db,
    create_purchase,
    get_purchase_for_user,
    list_purchases_for_user,
    update_purchase_for_user,
    delete_purchase_for_user,
)
from warranty import calculate_expiration_date, get_warranty_status
from document_upload import document_upload_bp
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


@app.get("/items/<int:item_id>")
def item_details(item_id):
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
    )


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

    new_id = create_purchase(data, user_id=current_user_id())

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
