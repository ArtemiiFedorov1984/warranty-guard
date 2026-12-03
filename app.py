from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from flask import Flask, render_template, request, redirect, url_for, abort
from database import create_purchase, list_purchases, get_purchase
ROOT = Path(__file__).resolve().parent

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024
app.config["UPLOAD_FOLDER"] = str(ROOT / "uploads")

(ROOT / "instance").mkdir(exist_ok=True)
(ROOT / "uploads").mkdir(exist_ok=True)


@app.get("/health")
def health():
    return {"status": "ok"}, 200


@app.get("/")
def dashboard():
    purchases = list_purchases()

    return render_template(
        "index.html",
        purchases=purchases
    )

@app.get("/items/<int:item_id>")
def item_details(item_id):
    item = get_purchase(item_id)

    if item is None:
        abort(404)

    return render_template(
        "item_details.html",
        item=item
    )

@app.get("/items/new")
def add_item():
    return render_template("add_item.html")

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
        return "Invalid product name", 400

    if category not in allowed_categories:
        return "Invalid category", 400

    try:
        date.fromisoformat(purchase_date)
        warranty_months = int(warranty_raw)
    except ValueError:
        return "Invalid purchase date or warranty duration", 400

    if warranty_months <= 0:
        return "Warranty duration must be positive", 400

    price = None

    if price_raw:
        try:
            price_value = Decimal(price_raw)
        except InvalidOperation:
            return "Invalid price", 400

        if not price_value.is_finite() or price_value < 0:
            return "Invalid price", 400

        price = float(price_value)

    data = {
        "name": name,
        "category": category,
        "brand": request.form.get("brand", "").strip() or None,
        "model": request.form.get("model", "").strip() or None,
        "purchase_date": purchase_date,
        "warranty_months": warranty_months,
        "retailer": request.form.get("retailer", "").strip() or None,
        "price": price,
    }

    create_purchase(data)

    return redirect(url_for("dashboard"))



if __name__ == "__main__":
    app.run(debug=True)
