"""User accounts and access control (SCRUM-13 registration, SCRUM-14 login).

SCRUM-13: registration, CSRF tokens, secret key configuration.
SCRUM-14: login/logout, session identity and three central request guards
that run before every view (deny by default):

1. CSRF guard: every state-changing request (POST/PUT/PATCH/DELETE) must
   carry the session's CSRF token, on every route.
2. Login guard: every endpoint not listed in PUBLIC_ENDPOINTS requires a
   signed-in user that still exists.
3. Ownership guard: every private endpoint must have an explicit entry in
   ACCESS_POLICY saying which URL arguments are purchase or document IDs.
   Each listed ID must belong to the signed-in user; endpoints without an
   entry, or with URL arguments the entry does not declare, return 404
   (fail closed). Foreign, legacy (unowned) and missing records all give the
   same 404, so IDs cannot be probed.

Security notes:
- Passwords are hashed with Werkzeug scrypt and are never stored, logged,
  or echoed back into a page.
- Wrong email and wrong password give the same message and status.
- The Flask secret key comes from the WARRANTY_GUARD_SECRET_KEY environment
  variable; a random per-process key is used only as a local fallback.
"""

from __future__ import annotations

import hmac
import logging
import os
import re
import secrets
import sqlite3
from urllib.parse import urlsplit

from flask import (
    Blueprint,
    Flask,
    abort,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

import database

SECRET_KEY_ENV = "WARRANTY_GUARD_SECRET_KEY"
SECURE_COOKIES_ENV = "WARRANTY_GUARD_SECURE_COOKIES"

EMAIL_MAX_LENGTH = 254
PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 128  # also bounds the cost of hashing untrusted input
PASSWORD_HASH_METHOD = "scrypt"

# local@domain.tld: no whitespace, exactly one "@", local part up to 64
# characters, dot-separated domain labels (no empty labels).
EMAIL_PATTERN = re.compile(r"^[^@\s]{1,64}@[^@\s.]+(\.[^@\s.]+)+$")

CSRF_SESSION_KEY = "_csrf_token"
CSRF_FORM_FIELD = "csrf_token"
USER_SESSION_KEY = "user_id"

INVALID_LOGIN_MESSAGE = "Invalid email or password."
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# Endpoints reachable without signing in. Everything else needs login.
PUBLIC_ENDPOINTS = frozenset({
    "static",
    "health",
    "auth.register",
    "auth.register_submit",
    "auth.register_success",
    "auth.login",
    "auth.login_submit",
    "auth.logout",
})

# Every private endpoint must be listed here with the URL arguments that
# identify owned records: (argument name, "purchase" | "deleted_purchase" | "document").
# New routes (e.g. SCRUM-17 edit/delete) must be added, otherwise they 404.
ACCESS_POLICY: dict[str, tuple[tuple[str, str], ...]] = {
    "dashboard": (),
    "purchase_suggestions": (),
    "add_item": (),
    "save_item": (),
    "receipt_ocr.scan_receipt": (),
    "item_details": (("item_id", "purchase"),),
    "edit_item": (("item_id", "purchase"),),
    "delete_item": (("item_id", "purchase"),),
    "recycle_bin": (),
    "restore_item": (("item_id", "deleted_purchase"),),
    "permanently_delete_item": (("item_id", "deleted_purchase"),),
    # SCRUM-23/24: only the owner issues/cancels; accepting uses a token in the
    # query string / form (the recipient is not the owner yet), validated and
    # authorised inside database.accept_transfer().
    "create_transfer": (("item_id", "purchase"),),
    "cancel_transfer": (("item_id", "purchase"),),
    "transfer_offer": (),
    "accept_transfer": (),
    "document_upload.upload_document": (("purchase_id", "purchase"),),
    "document_view.list_documents_for_item": (("purchase_id", "purchase"),),
    "document_view.view_document": (("doc_id", "document"),),
    "edit_document": (("purchase_id", "purchase"), ("doc_id", "document")),
    "delete_document": (("purchase_id", "purchase"), ("doc_id", "document")),
}

_OWNERSHIP_CHECKS = {
    "purchase": lambda record_id, user_id: database.get_purchase_for_user(record_id, user_id),
    "deleted_purchase": lambda record_id, user_id: database.get_deleted_purchase_for_user(record_id, user_id),
    "document": lambda record_id, user_id: database.get_document_for_user(record_id, user_id),
}

# Used to spend comparable time when the email is unknown (no user oracle
# via response timing). Generated once per process from random input.
_DUMMY_PASSWORD_HASH = generate_password_hash(
    secrets.token_urlsafe(16), method=PASSWORD_HASH_METHOD
)

auth_bp = Blueprint("auth", __name__)


# --- App wiring ------------------------------------------------------------

def _redact_invitation_query(record: logging.LogRecord) -> bool:
    """Keep transfer tokens and login return URLs out of Werkzeug access logs."""
    message = record.getMessage()
    redacted = re.sub(r"(/transfer/accept|/login)\?\S+", r"\1?[redacted]", message)
    if redacted != message:
        record.msg, record.args = redacted, ()
    return True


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
    if os.environ.get(SECURE_COOKIES_ENV) == "1":
        # Enable when served over HTTPS; local http://127.0.0.1 needs it off.
        app.config["SESSION_COOKIE_SECURE"] = True


def init_app(app: Flask) -> None:
    """Configure secrets, template helpers, request guards and auth routes."""
    configure_secret_key(app)
    logging.getLogger("werkzeug").addFilter(_redact_invitation_query)
    app.jinja_env.globals["csrf_token"] = get_csrf_token
    app.context_processor(lambda: {"current_user": current_user()})
    app.before_request(enforce_csrf)
    app.before_request(enforce_login_and_ownership)
    app.after_request(prevent_caching_private_pages)
    app.register_blueprint(auth_bp)


# --- Session identity ------------------------------------------------------

def current_user() -> dict | None:
    """The signed-in user, or None. A session pointing at a deleted user is
    treated as signed out."""
    if "current_user" not in g:
        user = None
        user_id = session.get(USER_SESSION_KEY)
        if user_id is not None:
            user = database.get_user(user_id)
            if user is None:
                session.clear()
        g.current_user = user
    return g.current_user


def current_user_id() -> int | None:
    user = current_user()
    return user["id"] if user else None


def _start_session(user_id: int) -> None:
    """Replace the whole session on login (no fixation, fresh CSRF token)."""
    session.clear()
    session[USER_SESSION_KEY] = user_id
    g.pop("current_user", None)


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


# --- Request guards --------------------------------------------------------

def enforce_csrf():
    """Reject any state-changing request without a valid CSRF token."""
    if request.method in SAFE_METHODS:
        return None
    if csrf_token_is_valid():
        return None
    return render_template(
        "form_error.html",
        message="Your form session expired. Please go back, reload the page and try again.",
    ), 400


def enforce_login_and_ownership():
    """Require login for private endpoints and check record ownership."""
    endpoint = request.endpoint
    if endpoint is None or endpoint in PUBLIC_ENDPOINTS:
        return None  # unknown URL (Flask returns 404/405) or public page

    user_id = current_user_id()
    if user_id is None:
        if request.method == "GET":
            return redirect(url_for("auth.login", next=_request_path()))
        return redirect(url_for("auth.login"), code=303)

    rules = ACCESS_POLICY.get(endpoint)
    if rules is None:
        abort(404)  # private endpoint without a declared policy: fail closed

    view_args = request.view_args or {}
    declared = {argument for argument, _ in rules}
    if set(view_args) != declared:
        abort(404)  # undeclared URL argument: fail closed

    for argument, kind in rules:
        record = _OWNERSHIP_CHECKS[kind](view_args[argument], user_id)
        if record is None:
            abort(404)  # foreign, legacy or missing: indistinguishable
        if (kind == "document" and "purchase_id" in view_args
                and record["purchase_id"] != view_args["purchase_id"]):
            abort(404)
    return None


def prevent_caching_private_pages(response):
    """Private pages must not be served from the browser cache after logout."""
    # Login pages and redirects can carry the invitation in the next parameter.
    sensitive = request.endpoint in {
        "create_transfer", "cancel_transfer", "transfer_offer", "accept_transfer",
        "auth.login", "auth.login_submit",
    }
    if sensitive:
        response.headers["Referrer-Policy"] = "no-referrer"
    if sensitive or request.endpoint not in PUBLIC_ENDPOINTS:
        response.headers["Cache-Control"] = "no-store"
    return response


def _request_path() -> str:
    path = request.full_path
    return path[:-1] if path.endswith("?") else path


def is_safe_redirect_target(target: str | None) -> bool:
    """Allow only same-site relative paths such as "/items/3"."""
    if not target or not isinstance(target, str):
        return False
    if not target.startswith("/") or target.startswith("//"):
        return False
    if any(char in target for char in "\\\r\n\t") or any(ord(char) < 32 for char in target):
        return False
    parts = urlsplit(target)
    return not parts.scheme and not parts.netloc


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


# --- Registration routes (SCRUM-13) ----------------------------------------

def _form_error(message: str, email: str, status: int = 400):
    """Re-show the form with an error. Only the email is kept, never passwords."""
    return render_template("register.html", error=message, email=email), status


@auth_bp.get("/register")
def register():
    return render_template("register.html", email="")


@auth_bp.post("/register")
def register_submit():
    # CSRF is checked by enforce_csrf() before this view runs.
    email = normalize_email(request.form.get("email"))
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


# --- Login / logout routes (SCRUM-14) --------------------------------------

def _login_page(email: str = "", next_target: str = "", error: str | None = None,
                status: int = 200):
    if not is_safe_redirect_target(next_target):
        next_target = ""
    return render_template(
        "login.html", email=email, next=next_target, error=error
    ), status


@auth_bp.get("/login")
def login():
    if current_user_id() is not None:
        return redirect(url_for("dashboard"))
    return _login_page(next_target=request.args.get("next", ""))


@auth_bp.post("/login")
def login_submit():
    # CSRF is checked by enforce_csrf() before this view runs.
    email = normalize_email(request.form.get("email"))
    password = request.form.get("password", "")
    next_target = request.form.get("next", "")

    user = None
    if email and password and len(password) <= PASSWORD_MAX_LENGTH:
        user = database.get_user_by_email(email)
        if user is None:
            check_password_hash(_DUMMY_PASSWORD_HASH, password)  # timing only
        elif not check_password_hash(user["password_hash"], password):
            user = None

    if user is None:
        return _login_page(email, next_target, INVALID_LOGIN_MESSAGE, status=401)

    _start_session(user["id"])
    destination = next_target if is_safe_redirect_target(next_target) else url_for("dashboard")
    return redirect(destination, code=303)


@auth_bp.post("/logout")
def logout():
    # CSRF is checked by enforce_csrf(); logout is never a GET link.
    session.clear()
    g.pop("current_user", None)
    return redirect(url_for("auth.login"), code=303)
