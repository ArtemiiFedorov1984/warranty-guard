"""Tests for login, logout and session handling (SCRUM-14).

Every test uses a fresh temporary SQLite file, never instance/.
Run from the repository root:  python -m pytest -q
"""

import logging

import pytest
from werkzeug.security import generate_password_hash

import auth
import database
from app import app

EMAIL = "owner@example.com"
PASSWORD = "correct horse battery"


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "test.sqlite3"
    monkeypatch.setattr(database, "DATABASE_PATH", path)
    database.init_db()
    return path


@pytest.fixture
def user_id(db_path):
    return database.create_user(EMAIL, generate_password_hash(PASSWORD, method="scrypt"))


@pytest.fixture
def client(db_path):
    app.config["TESTING"] = True
    with app.test_client() as test_client:
        yield test_client


def csrf_token(client, path="/login"):
    client.get(path)
    with client.session_transaction() as session:
        return session[auth.CSRF_SESSION_KEY]


def login(client, email=EMAIL, password=PASSWORD, **extra):
    form = {"csrf_token": csrf_token(client), "email": email, "password": password}
    form.update(extra)
    return client.post("/login", data=form)


def session_user(client):
    with client.session_transaction() as session:
        return session.get(auth.USER_SESSION_KEY)


# --- Login page --------------------------------------------------------------

def test_login_page_renders_form(client):
    response = client.get("/login")
    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert 'action="/login"' in body
    for field in ("email", "password", "csrf_token", "next"):
        assert f'name="{field}"' in body
    assert 'role="alert"' not in body


def test_login_page_redirects_when_already_signed_in(client, user_id):
    login(client)
    response = client.get("/login")
    assert response.status_code == 302
    assert response.headers["Location"] == "/"


# --- Successful login --------------------------------------------------------

def test_valid_login_sets_session_and_redirects_to_dashboard(client, user_id):
    response = login(client)

    assert response.status_code == 303
    assert response.headers["Location"] == "/"
    assert session_user(client) == user_id
    dashboard = client.get("/")
    assert dashboard.status_code == 200
    assert EMAIL in dashboard.get_data(as_text=True)  # shown in the nav


def test_login_email_is_case_and_space_insensitive(client, user_id):
    response = login(client, email="  OWNER@Example.COM ")
    assert response.status_code == 303
    assert session_user(client) == user_id


def test_login_replaces_the_whole_session(client, user_id):
    old_token = csrf_token(client)
    with client.session_transaction() as session:
        session["planted"] = "attacker-value"

    login(client)

    with client.session_transaction() as session:
        assert "planted" not in session
        assert session.get(auth.CSRF_SESSION_KEY) != old_token
        assert session[auth.USER_SESSION_KEY] == user_id


# --- Failed login: generic message, nothing leaked ---------------------------

def assert_login_failed(response, client):
    body = response.get_data(as_text=True)
    assert response.status_code == 401
    assert auth.INVALID_LOGIN_MESSAGE in body
    assert session_user(client) is None
    for leak in ("not found", "no account", "does not exist", "wrong password",
                 "incorrect password", "not registered"):
        assert leak not in body.lower()


def test_wrong_password_fails_generically(client, user_id):
    assert_login_failed(login(client, password="wrong password!"), client)


def test_unknown_email_fails_generically(client, user_id):
    assert_login_failed(login(client, email="nobody@example.com"), client)


def test_wrong_password_and_unknown_email_look_the_same(client, user_id):
    wrong_password = login(client, password="wrong password!")
    unknown_email = login(client, email="nobody@example.com")

    assert wrong_password.status_code == unknown_email.status_code == 401
    strip = lambda response, email: response.get_data(as_text=True).replace(email, "")
    assert strip(wrong_password, EMAIL) == strip(unknown_email, "nobody@example.com")


@pytest.mark.parametrize(
    "email, password",
    [("", PASSWORD), (EMAIL, ""), ("", ""), (EMAIL, "p" * 129), (EMAIL, PASSWORD.upper())],
)
def test_invalid_login_inputs_fail_generically(client, user_id, email, password):
    assert_login_failed(login(client, email=email, password=password), client)


def test_failed_login_keeps_email_but_never_password(client, user_id):
    body = login(client, password="secret-attempt-1").get_data(as_text=True)
    assert f'value="{EMAIL}"' in body
    assert "secret-attempt-1" not in body


def test_password_is_not_logged_on_login(client, user_id, caplog):
    with caplog.at_level(logging.DEBUG):
        login(client)
        with client.session_transaction() as session:
            session.clear()  # sign out so /login renders a fresh form
        login(client, password="another-secret-1")
    assert PASSWORD not in caplog.text
    assert "another-secret-1" not in caplog.text


@pytest.mark.parametrize("token", [None, "forged", "şifre"])
def test_login_requires_csrf_token(client, user_id, token):
    client.get("/login")
    form = {"email": EMAIL, "password": PASSWORD}
    if token is not None:
        form["csrf_token"] = token
    response = client.post("/login", data=form)
    assert response.status_code == 400
    assert session_user(client) is None


# --- Safe redirects ------------------------------------------------------------

def test_anonymous_request_redirects_to_login_with_next(client, user_id):
    response = client.get("/items/new")
    assert response.status_code == 302
    assert response.headers["Location"] == "/login?next=/items/new"


def test_login_follows_safe_next(client, user_id):
    response = login(client, next="/items/new")
    assert response.headers["Location"] == "/items/new"


def test_next_keeps_query_string(client, user_id):
    response = login(client, next="/items/new?from=nav")
    assert response.headers["Location"] == "/items/new?from=nav"


@pytest.mark.parametrize(
    "target",
    [
        "//evil.example",
        "https://evil.example/",
        "http:/evil.example",
        "/\\evil.example",
        "\\\\evil.example",
        "javascript:alert(1)",
        "evil.example",
        "/items\r\nSet-Cookie: x=1",
        "",
    ],
)
def test_login_ignores_unsafe_next(client, user_id, target):
    response = login(client, next=target)
    assert response.status_code == 303
    assert response.headers["Location"] == "/"


def test_unsafe_next_is_not_put_into_login_form(client):
    body = client.get("/login?next=//evil.example").get_data(as_text=True)
    assert "evil.example" not in body


# --- Logout --------------------------------------------------------------------

def test_logout_clears_session_and_access(client, user_id):
    login(client)
    token = csrf_token(client, "/")

    response = client.post("/logout", data={"csrf_token": token})

    assert response.status_code == 303
    assert response.headers["Location"] == "/login"
    assert session_user(client) is None
    assert client.get("/").status_code == 302
    assert client.get("/items/new").status_code == 302


def test_logout_requires_post(client, user_id):
    login(client)
    assert client.get("/logout").status_code == 405
    assert session_user(client) == user_id


def test_logout_requires_csrf_token(client, user_id):
    login(client)
    response = client.post("/logout", data={"csrf_token": "forged"})
    assert response.status_code == 400
    assert session_user(client) == user_id


def test_logout_button_is_a_csrf_protected_form(client, user_id):
    login(client)
    body = client.get("/").get_data(as_text=True)
    assert 'action="/logout"' in body
    assert 'method="POST"' in body


# --- Session robustness --------------------------------------------------------

def test_session_for_deleted_user_is_treated_as_signed_out(client, user_id, db_path):
    login(client)
    with database.get_connection() as connection:
        connection.execute("DELETE FROM users WHERE id = ?", (user_id,))

    response = client.get("/")

    assert response.status_code == 302
    assert response.headers["Location"].startswith("/login")
    assert session_user(client) is None


@pytest.mark.parametrize("bad_value", ["1", 1.0, True, None, [1], 999])
def test_tampered_session_user_values_are_rejected(client, user_id, bad_value):
    with client.session_transaction() as session:
        session[auth.USER_SESSION_KEY] = bad_value
    assert client.get("/").status_code == 302


# --- Configuration -------------------------------------------------------------

def test_debug_mode_is_not_hard_coded():
    source = (database.ROOT / "app.py").read_text(encoding="utf-8-sig")
    assert "debug=True" not in source
    assert app.debug is False


def test_secure_cookie_flag_can_be_enabled_from_environment(monkeypatch):
    from flask import Flask

    monkeypatch.setenv(auth.SECURE_COOKIES_ENV, "1")
    test_app = Flask(__name__)
    auth.configure_secret_key(test_app)
    assert test_app.config["SESSION_COOKIE_SECURE"] is True
