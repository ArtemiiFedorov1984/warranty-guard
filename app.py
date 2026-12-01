from pathlib import Path
from flask import Flask, render_template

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
    return render_template("index.html", purchases=[])


if __name__ == "__main__":
    app.run(debug=True)
