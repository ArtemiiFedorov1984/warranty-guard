"""Tests for user registration (SCRUM-13).

Every test uses a fresh temporary SQLite file, never instance/.
Run from the repository root:  python -m pytest -q
"""

import logging
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
from flask import Flask
from werkzeug.security import check_password_hash

import auth
import database
from app import app

PASSWORD = "correct horse battery"


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "test.sqlite3"
    monkeypatch.setattr(database, "DATABASE_PATH", path)
    database.init_db()
    return path


@pytest.fixture
def client(db_path):
    app.config["TESTING"] = True
    with app.test_client() as test_client:
        yield test_client


def csrf_token(client):
    """Load the form once so the session holds a CSRF token, then return it."""
    client.get("/register")
    with client.session_transaction() as session:
        return session[auth.CSRF_SESSION_KEY]


def register(client, **overrides):
    form = {
        "csrf_token": csrf_token(client),
        "email": "user@example.com",
        "password": PASSWORD,
        "confirm_password": PASSWORD,
    }
    form.update(overrides)
    form = {key: value for key, value in form.items() if value is not None}
    return client.post("/register", data=form)


def all_users(db_path):
    with closing(sqlite3.connect(db_path)) as connection:
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute("SELECT * FROM users")]


# --- Registration page -----------------------------------------------------

def test_register_page_renders_form(client):
    response = client.get("/register")
    body = response.get_data(as_text=True)

    assert response.status_code == 200
    assert 'action="/register"' in body
    assert 'method="POST"' in body
    for field in ("email", "password", "confirm_password", "csrf_token"):
        assert f'name="{field}"' in body
    assert 'type="password"' in body
    assert 'role="alert"' not in body


def test_register_link_is_in_navigation(client):
    # Signed-out visitors see Register and Log In (the dashboard needs login).
    body = client.get("/login").get_data(as_text=True)
    assert 'href="/register"' in body


def test_register_page_puts_csrf_token_in_form(client):
    body = client.get("/register").get_data(as_text=True)
    with client.session_transaction() as session:
        token = session[auth.CSRF_SESSION_KEY]
    assert f'value="{token}"' in body


# --- Successful registration -----------------------------------------------

def test_valid_registration_creates_user_and_redirects(client, db_path):
    response = register(client)

    assert response.status_code == 303
    assert response.headers["Location"] == "/register/success"
    users = all_users(db_path)
    assert len(users) == 1
    assert users[0]["email"] == "user@example.com"
    assert users[0]["created_at"]


def test_success_page_renders(client):
    response = register(client)
    page = client.get(response.headers["Location"])
    assert page.status_code == 200
    assert "Account created" in page.get_data(as_text=True)


def test_email_is_trimmed_and_lowercased(client, db_path):
    register(client, email="  User.Name@Example.COM  ")
    assert all_users(db_path)[0]["email"] == "user.name@example.com"


def test_password_is_stored_as_scrypt_hash(client, db_path):
    register(client)
    stored = all_users(db_path)[0]

    assert stored["password_hash"] != PASSWORD
    assert stored["password_hash"].startswith("scrypt:")
    assert check_password_hash(stored["password_hash"], PASSWORD)
    assert not check_password_hash(stored["password_hash"], "wrong password")
    assert "password" not in stored  # no plaintext column exists
    assert all(PASSWORD not in str(value) for value in stored.values())


def test_same_password_gets_different_hashes(client, db_path):
    register(client, email="a@example.com")
    register(client, email="b@example.com")
    first, second = all_users(db_path)
    assert first["password_hash"] != second["password_hash"]  # salted


@pytest.mark.parametrize("length", [8, 128])
def test_password_length_boundaries_are_accepted(client, db_path, length):
    password = "p" * length
    response = register(client, password=password, confirm_password=password)
    assert response.status_code == 303
    assert len(all_users(db_path)) == 1


def test_password_is_not_trimmed(client, db_path):
    password = "  spaced password  "
    register(client, password=password, confirm_password=password)
    assert check_password_hash(all_users(db_path)[0]["password_hash"], password)


def test_unicode_password_is_accepted(client, db_path):
    password = "şifre-güvenli-ğüı"
    response = register(client, password=password, confirm_password=password)
    assert response.status_code == 303
    assert check_password_hash(all_users(db_path)[0]["password_hash"], password)


# --- Invalid input ---------------------------------------------------------

def assert_rejected(response, db_path, message, status=400):
    body = response.get_data(as_text=True)
    assert response.status_code == status
    assert 'role="alert"' in body
    assert message in body
    assert all_users(db_path) == []


@pytest.mark.parametrize("email", [None, "", "   "])
def test_missing_email_is_rejected(client, db_path, email):
    assert_rejected(register(client, email=email), db_path, "Email is required.")


@pytest.mark.parametrize(
    "email",
    [
        "plainaddress",
        "@example.com",
        "user@",
        "user@example",
        "user@@example.com",
        "user@exa@mple.com",
        "us er@example.com",
        "user@example..com",
        "user@.example.com",
        "user@example.com.",
        "a" * 65 + "@example.com",
        "user@" + "d" * 250 + ".com",
    ],
)
def test_invalid_email_is_rejected(client, db_path, email):
    assert_rejected(
        register(client, email=email), db_path, "Enter a valid email address."
    )


@pytest.mark.parametrize("password", [None, ""])
def test_missing_password_is_rejected(client, db_path, password):
    assert_rejected(
        register(client, password=password), db_path, "Password is required."
    )


@pytest.mark.parametrize("length", [1, 7, 129, 1000])
def test_password_outside_length_limits_is_rejected(client, db_path, length):
    password = "p" * length
    assert_rejected(
        register(client, password=password, confirm_password=password),
        db_path,
        "Password must be 8 to 128 characters.",
    )


@pytest.mark.parametrize("confirm", [None, "", PASSWORD + "x", PASSWORD.upper()])
def test_mismatched_confirmation_is_rejected(client, db_path, confirm):
    assert_rejected(
        register(client, confirm_password=confirm), db_path, "Passwords do not match."
    )


def test_error_page_keeps_email_but_not_passwords(client):
    response = register(
        client,
        email="keep.me@example.com",
        password="secret-value-1",
        confirm_password="secret-value-2",
    )
    body = response.get_data(as_text=True)

    assert response.status_code == 400
    assert 'value="keep.me@example.com"' in body
    assert "secret-value-1" not in body
    assert "secret-value-2" not in body


def test_submitted_email_is_html_escaped(client):
    response = register(client, email='"><script>alert(1)</script>')
    body = response.get_data(as_text=True)
    assert "<script>alert(1)</script>" not in body
    assert "&lt;script&gt;" in body


# --- Duplicate accounts ----------------------------------------------------

@pytest.mark.parametrize(
    "second_email",
    ["user@example.com", "USER@EXAMPLE.COM", "  User@Example.com  "],
)
def test_duplicate_email_is_rejected(client, db_path, second_email):
    assert register(client).status_code == 303

    response = register(client, email=second_email, password="another-password",
                        confirm_password="another-password")

    body = response.get_data(as_text=True)
    assert response.status_code == 409
    assert "An account with this email already exists." in body
    users = all_users(db_path)
    assert len(users) == 1
    assert check_password_hash(users[0]["password_hash"], PASSWORD)  # unchanged


def test_duplicate_caught_by_database_if_check_is_raced(client, db_path, monkeypatch):
    register(client)
    # Simulate a second request that passed the pre-check before the first insert.
    monkeypatch.setattr(database, "get_user_by_email", lambda email: None)

    response = register(client)

    assert response.status_code == 409
    assert "An account with this email already exists." in response.get_data(as_text=True)
    assert len(all_users(db_path)) == 1


# --- CSRF ------------------------------------------------------------------

def test_missing_csrf_token_is_rejected(client, db_path):
    client.get("/register")
    response = client.post("/register", data={
        "email": "user@example.com",
        "password": PASSWORD,
        "confirm_password": PASSWORD,
    })
    assert_rejected(response, db_path, "Your form session expired.")


def test_wrong_csrf_token_is_rejected(client, db_path):
    assert_rejected(
        register(client, csrf_token="forged-token"), db_path, "Your form session expired."
    )


@pytest.mark.parametrize(
    "token",
    [
        "é",
        "şifre-token",
        "токен",
        "🔑",
        "ascii-prefix-ğüı",
        " ",  # non-breaking space
    ],
)
def test_non_ascii_csrf_token_is_rejected_not_server_error(client, db_path, token):
    """Regression (PR #11 review): non-ASCII tokens used to raise a 500."""
    assert_rejected(
        register(client, csrf_token=token), db_path, "Your form session expired."
    )


def test_valid_token_with_non_ascii_suffix_is_rejected(client, db_path):
    token = csrf_token(client)
    assert_rejected(
        register(client, csrf_token=token + "ş"), db_path, "Your form session expired."
    )


def test_invalid_utf8_bytes_in_csrf_token_are_rejected(client, db_path):
    client.get("/register")
    response = client.post(
        "/register",
        data=(
            "csrf_token=%FF%FE%80&email=user%40example.com"
            "&password=correct+horse+battery&confirm_password=correct+horse+battery"
        ),
        content_type="application/x-www-form-urlencoded",
    )
    assert_rejected(response, db_path, "Your form session expired.")


def test_csrf_check_handles_lone_surrogate_without_error(monkeypatch):
    # A lone surrogate cannot be sent over HTTP, but the check must stay total.
    monkeypatch.setattr(auth, "session", {auth.CSRF_SESSION_KEY: "expected-token"})
    monkeypatch.setattr(auth, "request", SimpleNamespace(form={"csrf_token": "\ud800"}))
    assert auth.csrf_token_is_valid() is False


def test_csrf_check_rejects_non_string_session_value(monkeypatch):
    monkeypatch.setattr(auth, "session", {auth.CSRF_SESSION_KEY: 12345})
    monkeypatch.setattr(auth, "request", SimpleNamespace(form={"csrf_token": "12345"}))
    assert auth.csrf_token_is_valid() is False


def test_valid_csrf_token_still_accepted_after_fix(client, db_path):
    assert register(client).status_code == 303
    assert len(all_users(db_path)) == 1


def test_csrf_token_without_session_is_rejected(db_path):
    app.config["TESTING"] = True
    with app.test_client() as first:
        token = csrf_token(first)
    with app.test_client() as attacker:  # fresh session, no token stored
        response = attacker.post("/register", data={
            "csrf_token": token,
            "email": "user@example.com",
            "password": PASSWORD,
            "confirm_password": PASSWORD,
        })
    assert_rejected(response, db_path, "Your form session expired.")


# --- Plaintext never logged ------------------------------------------------

def test_password_is_not_logged(client, caplog):
    with caplog.at_level(logging.DEBUG):
        register(client)
        register(client)  # duplicate path
        register(client, confirm_password="mismatch")  # validation path
    assert PASSWORD not in caplog.text


# --- Existing data is preserved -------------------------------------------

def test_registration_does_not_touch_purchases_or_documents(client, db_path):
    purchase_id = database.create_purchase({
        "name": "Monitor",
        "category": "Electronics",
        "purchase_date": "2026-01-10",
        "warranty_months": 12,
    })
    database.create_document({
        "purchase_id": purchase_id,
        "original_filename": "receipt.pdf",
        "stored_filename": "abc123.pdf",
        "mime_type": "application/pdf",
    })
    before = (database.list_purchases(), database.list_documents(purchase_id))

    register(client)

    assert (database.list_purchases(), database.list_documents(purchase_id)) == before
    # Legacy purchase is never assigned to the newly registered account.
    assert database.list_purchases()[0]["user_id"] is None


# --- Database helpers ------------------------------------------------------

def test_create_and_get_user(db_path):
    user_id = database.create_user("user@example.com", "scrypt:fake-hash")
    user = database.get_user_by_email("user@example.com")
    assert user["id"] == user_id
    assert user["password_hash"] == "scrypt:fake-hash"


def test_get_user_by_email_is_case_insensitive(db_path):
    database.create_user("user@example.com", "scrypt:fake-hash")
    assert database.get_user_by_email("USER@Example.com") is not None
    assert database.get_user_by_email("other@example.com") is None


def test_database_rejects_case_insensitive_duplicate(db_path):
    database.create_user("user@example.com", "scrypt:fake-hash")
    with pytest.raises(sqlite3.IntegrityError):
        database.create_user("USER@EXAMPLE.COM", "scrypt:other-hash")


def test_database_rejects_empty_password_hash(db_path):
    with pytest.raises(sqlite3.IntegrityError):
        database.create_user("user@example.com", "")


# --- Secret key configuration ---------------------------------------------

def test_secret_key_is_read_from_environment(monkeypatch):
    monkeypatch.setenv(auth.SECRET_KEY_ENV, "from-env-value")
    test_app = Flask(__name__)
    auth.configure_secret_key(test_app)
    assert test_app.config["SECRET_KEY"] == "from-env-value"


def test_secret_key_falls_back_to_random_value(monkeypatch):
    monkeypatch.delenv(auth.SECRET_KEY_ENV, raising=False)
    first, second = Flask(__name__), Flask(__name__)
    auth.configure_secret_key(first)
    auth.configure_secret_key(second)
    assert len(first.config["SECRET_KEY"]) >= 32
    assert first.config["SECRET_KEY"] != second.config["SECRET_KEY"]


def test_existing_secret_key_is_not_overridden(monkeypatch):
    monkeypatch.setenv(auth.SECRET_KEY_ENV, "from-env-value")
    test_app = Flask(__name__)
    test_app.config["SECRET_KEY"] = "already-set"
    auth.configure_secret_key(test_app)
    assert test_app.config["SECRET_KEY"] == "already-set"


def test_app_session_cookie_settings():
    assert app.config["SECRET_KEY"]
    assert app.config["SESSION_COOKIE_HTTPONLY"] is True
    assert app.config["SESSION_COOKIE_SAMESITE"] == "Lax"
