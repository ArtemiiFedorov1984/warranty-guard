from flask import Flask, render_template

import database
from warranty import calculate_expiration_date, get_warranty_status

app = Flask(__name__)

@app.route("/")
def home():
    database.init_db()
    purchases = database.list_purchases()
    for purchase in purchases:
        expiration_date = calculate_expiration_date(
            purchase["purchase_date"], purchase["warranty_months"]
        )
        purchase["expiration_date"] = expiration_date.isoformat()
        purchase["warranty_status"] = get_warranty_status(expiration_date)
    return render_template("index.html", purchases=purchases)
