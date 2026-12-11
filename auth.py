"""User registration blueprint (SCRUM-13).

Scope: create accounts only. The purchase ownership column is added by the
migration in database.py (also SCRUM-13). Login, logout, route protection and
owner filtering of purchases and documents belong to SCRUM-14. Nothing here
changes existing purchases or documents.

Security notes:
- Passwords are hashed with Werkzeug scrypt and are never stored, logged,
  or echoed back into a page.
- Every POST is checked against a per-session CSRF token.
- The Flask secret key comes from the WARRANTY_GUARD_SECRET_KEY environment
  variable; a random per-process key is used only as a local fallback.
"""

from __future__ import annotations

import hmac
import os
import re
import secrets
import sqlite3

from flask import Blueprint, Flask, redirect, render_template, request, session, url_for
from werkzeug.security import generate_password_hash

import database

SECRET_KEY_ENV = "WARRANTY_GUARD_SECRET_KEY"

EMAIL_MAX_LENGTH = 254
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 128  # also bounds the cost of hashing untrusted input
PASSWORD_HASH_METHOD = "scrypt"

# local@domain.tld: no whitespace, exactly one "@", local part up to 64
# characters, dot-separated domain labels (no empty labels).
EMAIL_PATTERN = re.compile(r"^[^@\s]{1,64}@[^@\s.]+(\.[^@\s.]+)+$")

CSRF_SESSION_KEY = "_csrf_token"
CSRF_FORM_FIELD = "csrf_token"

auth_bp = Blueprint("auth", __name__)


# --- App wiring ------------------------------------------------------------

def configure_secret_key(app: Flask) -> None:
    """Load SECRET_KEY from the environment, never from committed files."""
    if not app.config.get("SECRET_KEY"):
        key = os.environ.get(SECRET_KEY_ENV, "").strip()
        if not key:
            # Local-development fallback: sessions reset when the server restarts.
            key = secrets.token_hex(32)
        app.config["SECRET_KEY"] = key
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = app.config.get("SESSION_COOKIE_SAMESITE") or "Lax"


def init_app(app: Flask) -> None:
    """Configure the secret key, expose csrf_token() to templates, add routes."""
    configure_secret_key(app)
    app.jinja_env.globals["csrf_token"] = get_csrf_token
    app.register_blueprint(auth_bp)


# --- CSRF ------------------------------------------------------------------

def get_csrf_token() -> str:
    """Return this session's CSRF token, creating it on first use."""
    token = session.get(CSRF_SESSION_KEY)
    if not token:
        token = secrets.token_urlsafe(32)
        session[CSRF_SESSION_KEY] = token
    return token


def csrf_token_is_valid() -> bool:
    """True if the submitted form token matches the session token."""
    expected = session.get(CSRF_SESSION_KEY)
    submitted = request.form.get(CSRF_FORM_FIELD, "")
    if not isinstance(expected, str) or not expected or not submitted:
        return False
    # Compare bytes: hmac.compare_digest raises TypeError for str values with
    # non-ASCII characters, which would turn a forged token into a 500 error.
    # "surrogatepass" makes encoding total, so any submitted string is safe.
    return hmac.compare_digest(
        expected.encode("utf-8", "surrogatepass"),
        submitted.encode("utf-8", "surrogatepass"),
    )


# --- Validation ------------------------------------------------------------

def normalize_email(raw: str | None) -> str:
    """Trim surrounding whitespace and lowercase the address."""
    return (raw or "").strip().lower()


def validate_registration(email: str, password: str, confirm: str) -> str | None:
    """Return a user-facing error message, or None if the input is valid."""
    if not email:
        return "Email is required."
    if len(email) > EMAIL_MAX_LENGTH or not EMAIL_PATTERN.fullmatch(email):
        return "Enter a valid email address."
    if not password:
        return "Password is required."
    if not PASSWORD_MIN_LENGTH <= len(password) <= PASSWORD_MAX_LENGTH:
        return (
            f"Password must be {PASSWORD_MIN_LENGTH} to "
            f"{PASSWORD_MAX_LENGTH} characters."
        )
    if password != confirm:
        return "Passwords do not match."
    return None


# --- Routes ----------------------------------------------------------------

def _form_error(message: str, email: str, status: int = 400):
    """Re-show the form with an error. Only the email is kept, never passwords."""
    return render_template("register.html", error=message, email=email), status


@auth_bp.get("/register")
def register():
    return render_template("register.html", email="")


@auth_bp.post("/register")
def register_submit():
    email = normalize_email(request.form.get("email"))

    if not csrf_token_is_valid():
        return _form_error("Your form session expired. Please try again.", email)

    password = request.form.get("password", "")
    confirm = request.form.get("confirm_password", "")

    error = validate_registration(email, password, confirm)
    if error:
        return _form_error(error, email)

    duplicate_message = "An account with this email already exists."
    if database.get_user_by_email(email) is not None:
        return _form_error(duplicate_message, email, status=409)

    password_hash = generate_password_hash(password, method=PASSWORD_HASH_METHOD)
    try:
        database.create_user(email, password_hash)
    except sqlite3.IntegrityError:
        # Another request registered the same email between check and insert.
        return _form_error(duplicate_message, email, status=409)

    return redirect(url_for("auth.register_success"), code=303)


@auth_bp.get("/register/success")
def register_success():
    return render_template("register_success.html")
