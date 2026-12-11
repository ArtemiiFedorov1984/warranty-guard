"""End-to-end authentication and data access test suite (SCRUM-32).

Covers registration, login, invalid login rejection, unauthenticated denial,
two-user purchase/document ownership isolation, logout/session-switch hygiene,
CSRF protection, and invalid request handling using isolated temporary storage.
"""

import io

import pytest

import auth
import database
from app import app

PDF_BYTES = b"%PDF-1.4\n%synthetic warranty receipt\n%%EOF"
VALID_PASSWORD = "correct horse battery"


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    """Configure an isolated temporary SQLite database and upload directory."""
    db_path = tmp_path / "scrum32.sqlite3"
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    monkeypatch.setattr(database, "DATABASE_PATH", db_path)
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER", str(upload_dir))
    database.init_db()
    app.config["TESTING"] = True
    return db_path, upload_dir


def _csrf_token(client, path="/login") -> str:
    client.get(path)
    with client.session_transaction() as session:
        return session[auth.CSRF_SESSION_KEY]


def _register_user(client, email: str, password: str = VALID_PASSWORD):
    token = _csrf_token(client, "/register")
    return client.post(
        "/register",
        data={
            "csrf_token": token,
            "email": email,
            "password": password,
            "confirm_password": password,
        },
    )


def _login_user(client, email: str, password: str = VALID_PASSWORD, next_target: str = ""):
    token = _csrf_token(client, "/login")
    data = {"csrf_token": token, "email": email, "password": password}
    if next_target:
        data["next"] = next_target
    return client.post("/login", data=data)


def _create_purchase(client, name: str, **extra):
    token = _csrf_token(client, "/items/new")
    payload = {
        "csrf_token": token,
        "name": name,
        "category": "Electronics",
        "purchase_date": "2026-04-10",
        "warranty_months": "24",
    }
    payload.update(extra)
    return client.post("/items", data=payload)


def _upload_document(client, purchase_id: int, filename: str = "receipt.pdf", content: bytes = PDF_BYTES):
    token = _csrf_token(client, f"/items/{purchase_id}")
    return client.post(
        f"/items/{purchase_id}/documents",
        data={"csrf_token": token, "document": (io.BytesIO(content), filename)},
        content_type="multipart/form-data",
    )


def _register_and_login(client, email: str, password: str = VALID_PASSWORD) -> None:
    reg_resp = _register_user(client, email, password)
    assert reg_resp.status_code == 303
    login_resp = _login_user(client, email, password)
    assert login_resp.status_code == 303
    assert login_resp.headers["Location"] == "/"


# --- Authentication & Invalid Login Rejection ------------------------------


def test_valid_user_registration_and_login_flow(isolated_env):
    with app.test_client() as client:
        _register_and_login(client, "Alice@Example.COM")

        dashboard = client.get("/")
        assert dashboard.status_code == 200
        assert "alice@example.com" in dashboard.get_data(as_text=True)

        # Case- and whitespace-insensitive login also succeeds after logout.
        logout_token = _csrf_token(client, "/")
        assert client.post("/logout", data={"csrf_token": logout_token}).status_code == 303

        relogin = _login_user(client, "  ALICE@example.com  ", VALID_PASSWORD)
        assert relogin.status_code == 303
        assert client.get("/").status_code == 200


@pytest.mark.parametrize(
    ("email", "password"),
    [
        ("alice@example.com", "wrong-password"),
        ("unknown@example.com", VALID_PASSWORD),
        ("", VALID_PASSWORD),
        ("alice@example.com", ""),
        ("alice@example.com", "x" * 129),
    ],
)
def test_invalid_login_attempts_are_rejected_without_session(isolated_env, email, password):
    with app.test_client() as setup_client:
        assert _register_user(setup_client, "alice@example.com").status_code == 303

    with app.test_client() as client:
        response = _login_user(client, email, password)
        assert response.status_code == 401
        assert auth.INVALID_LOGIN_MESSAGE in response.get_data(as_text=True)
        with client.session_transaction() as session:
            assert auth.USER_SESSION_KEY not in session
        assert client.get("/").status_code == 302


# --- Unauthenticated Access Denial -----------------------------------------


def test_unauthenticated_users_cannot_access_protected_routes_or_documents(isolated_env):
    with app.test_client() as owner:
        _register_and_login(owner, "owner@example.com")
        assert _create_purchase(owner, "Owner Laptop").status_code == 302
        purchase_id = database.list_purchases()[0]["id"]
        assert _upload_document(owner, purchase_id).status_code == 303
        doc_id = database.list_documents(purchase_id)[0]["id"]

    with app.test_client() as anonymous:
        for path in (
            "/",
            "/items/new",
            f"/items/{purchase_id}",
            f"/items/{purchase_id}/documents",
            f"/items/{purchase_id}/documents?format=json",
            f"/documents/{doc_id}",
            f"/documents/{doc_id}?download=1",
        ):
            resp = anonymous.get(path, headers={"Accept": "application/json"})
            assert resp.status_code == 302, path
            assert resp.headers["Location"].startswith("/login"), path
            assert b"Owner Laptop" not in resp.data
            assert PDF_BYTES not in resp.data

        # Even with a valid session CSRF token, anonymous POSTs redirect to login and mutate nothing.
        token = _csrf_token(anonymous, "/login")
        create_resp = anonymous.post(
            "/items",
            data={
                "csrf_token": token,
                "name": "Anon Item",
                "category": "Electronics",
                "purchase_date": "2026-04-10",
                "warranty_months": "12",
            },
        )
        assert create_resp.status_code == 303
        assert create_resp.headers["Location"] == "/login"

        upload_resp = anonymous.post(
            f"/items/{purchase_id}/documents",
            data={"csrf_token": token, "document": (io.BytesIO(PDF_BYTES), "anon.pdf")},
            content_type="multipart/form-data",
        )
        assert upload_resp.status_code == 303
        assert upload_resp.headers["Location"] == "/login"

    assert len(database.list_purchases()) == 1
    assert len(database.list_documents(purchase_id)) == 1


# --- Owner Access & Two-User Isolation (Purchases + Documents) -------------


def test_authenticated_owner_access_and_cross_user_isolation(isolated_env):
    _, upload_dir = isolated_env
    alice = app.test_client()
    bob = app.test_client()

    _register_and_login(alice, "alice@example.com")
    _register_and_login(bob, "bob@example.com")

    alice_id = database.get_user_by_email("alice@example.com")["id"]
    bob_id = database.get_user_by_email("bob@example.com")["id"]

    # Alice creates a purchase (even forged user_id in form is ignored) and uploads a document.
    assert _create_purchase(alice, "Alice Monitor", user_id=str(bob_id)).status_code == 302
    alice_item = database.list_purchases_for_user(alice_id)[0]["id"]
    assert _upload_document(alice, alice_item, "alice_invoice.pdf", b"%PDF-1.4 alice").status_code == 303
    alice_doc = database.list_documents(alice_item)[0]["id"]

    # Bob creates his own purchase and uploads a document.
    assert _create_purchase(bob, "Bob Camera").status_code == 302
    bob_item = database.list_purchases_for_user(bob_id)[0]["id"]
    assert _upload_document(bob, bob_item, "bob_receipt.pdf", b"%PDF-1.4 bob").status_code == 303
    bob_doc = database.list_documents(bob_item)[0]["id"]

    # Legacy unowned purchase + document must remain invisible to both users.
    legacy_item = database.create_purchase(
        {
            "name": "Legacy Printer",
            "category": "Electronics",
            "purchase_date": "2025-01-01",
            "warranty_months": 12,
        },
        user_id=None,
    )
    (upload_dir / "legacy.pdf").write_bytes(b"%PDF-1.4 legacy")
    legacy_doc = database.create_document(
        {
            "purchase_id": legacy_item,
            "original_filename": "legacy.pdf",
            "stored_filename": "legacy.pdf",
            "mime_type": "application/pdf",
        }
    )

    # Owners can access their own dashboard, item details, document list, inline view, and download.
    alice_dash = alice.get("/").get_data(as_text=True)
    assert "Alice Monitor" in alice_dash
    assert "Bob Camera" not in alice_dash
    assert "Legacy Printer" not in alice_dash

    assert alice.get(f"/items/{alice_item}").status_code == 200
    assert alice.get(f"/items/{alice_item}/documents").status_code == 200
    alice_view = alice.get(f"/documents/{alice_doc}")
    assert alice_view.status_code == 200
    assert alice_view.data == b"%PDF-1.4 alice"
    alice_dl = alice.get(f"/documents/{alice_doc}?download=1")
    assert alice_dl.status_code == 200
    assert "attachment" in alice_dl.headers.get("Content-Disposition", "").lower()

    # Bob cannot read Alice's or legacy purchases/documents (returns 404, matching missing IDs).
    missing_item_resp = bob.get("/items/999999")
    for blocked_path in (
        f"/items/{alice_item}",
        f"/items/{alice_item}/documents",
        f"/items/{alice_item}/documents?format=html",
        f"/items/{alice_item}/documents?format=json",
        f"/documents/{alice_doc}",
        f"/documents/{alice_doc}?download=1",
        f"/items/{legacy_item}",
        f"/items/{legacy_item}/documents",
        f"/documents/{legacy_doc}",
    ):
        resp = bob.get(blocked_path, headers={"Accept": "application/json"})
        assert resp.status_code == 404, blocked_path
        assert b"Alice Monitor" not in resp.data
        assert b"alice" not in resp.data
        assert b"Legacy Printer" not in resp.data

    assert bob.get(f"/items/{alice_item}").data == missing_item_resp.data

    # Bob cannot upload to Alice's or legacy purchases (404, no DB or disk writes).
    bob_token = _csrf_token(bob, "/")
    files_before = sorted(upload_dir.iterdir())
    for target_item in (alice_item, legacy_item):
        bad_upload = bob.post(
            f"/items/{target_item}/documents",
            data={
                "csrf_token": bob_token,
                "purchase_id": str(bob_item),
                "document": (io.BytesIO(PDF_BYTES), "intrusion.pdf"),
            },
            content_type="multipart/form-data",
        )
        assert bad_upload.status_code == 404

    assert sorted(upload_dir.iterdir()) == files_before
    assert len(database.list_documents(alice_item)) == 1
    assert len(database.list_documents(bob_item)) == 1


# --- Logout, Same-Client User Switching & Caching --------------------------


def test_logout_and_same_client_user_switch_isolate_state(isolated_env):
    with app.test_client() as browser:
        _register_user(browser, "alice@example.com")
        _register_user(browser, "bob@example.com")

        assert _login_user(browser, "alice@example.com").status_code == 303
        assert _create_purchase(browser, "Alice Headphones").status_code == 302
        alice_id = database.get_user_by_email("alice@example.com")["id"]
        alice_item = database.list_purchases_for_user(alice_id)[0]["id"]
        assert _upload_document(browser, alice_item).status_code == 303
        alice_doc = database.list_documents(alice_item)[0]["id"]

        # Private routes must disable browser caching so Back button cannot show stale data.
        for private_path in (
            "/",
            "/items/new",
            f"/items/{alice_item}",
            f"/items/{alice_item}/documents",
            f"/documents/{alice_doc}",
            f"/documents/{alice_doc}?download=1",
        ):
            assert browser.get(private_path).headers.get("Cache-Control") == "no-store", private_path

        alice_csrf = _csrf_token(browser, "/")
        logout_resp = browser.post("/logout", data={"csrf_token": alice_csrf})
        assert logout_resp.status_code == 303
        assert logout_resp.headers["Location"] == "/login"

        # After logout, session is cleared, private pages redirect, and old CSRF token is rejected.
        with browser.session_transaction() as session:
            assert auth.USER_SESSION_KEY not in session
            assert auth.CSRF_SESSION_KEY not in session

        for path in ("/", "/items/new", f"/items/{alice_item}", f"/documents/{alice_doc}"):
            resp = browser.get(path)
            assert resp.status_code == 302
            assert resp.headers["Location"].startswith("/login")

        stale_post = browser.post(
            "/items",
            data={
                "csrf_token": alice_csrf,
                "name": "Stale Post",
                "category": "Electronics",
                "purchase_date": "2026-04-10",
                "warranty_months": "12",
            },
        )
        assert stale_post.status_code == 400

        # Signing in as Bob in the same browser rotates CSRF and keeps Alice's data hidden.
        assert _login_user(browser, "bob@example.com").status_code == 303
        bob_dash = browser.get("/").get_data(as_text=True)
        assert "bob@example.com" in bob_dash
        assert "Alice Headphones" not in bob_dash
        assert browser.get(f"/items/{alice_item}").status_code == 404
        assert browser.get(f"/documents/{alice_doc}").status_code == 404

        stale_alice_csrf_as_bob = browser.post(
            "/items",
            data={
                "csrf_token": alice_csrf,
                "name": "Cross Session CSRF",
                "category": "Electronics",
                "purchase_date": "2026-04-10",
                "warranty_months": "12",
            },
        )
        assert stale_alice_csrf_as_bob.status_code == 400


# --- Invalid Requests, Redirect Safety & Session Robustness ----------------


def test_invalid_requests_csrf_and_session_tampering_are_handled_safely(isolated_env):
    with app.test_client() as client:
        _register_and_login(client, "alice@example.com")
        alice_id = database.get_user_by_email("alice@example.com")["id"]
        assert _create_purchase(client, "Alice Watch").status_code == 302
        alice_item = database.list_purchases_for_user(alice_id)[0]["id"]

        # GET /logout is rejected with 405 and preserves session.
        assert client.get("/logout").status_code == 405
        assert client.get("/").status_code == 200

        # Missing or invalid CSRF on protected POSTs returns 400.
        assert client.post("/logout", data={"csrf_token": "bad-token"}).status_code == 400
        assert client.post("/items", data={"name": "No CSRF"}).status_code == 400
        assert (
            client.post(
                f"/items/{alice_item}/documents",
                data={"document": (io.BytesIO(PDF_BYTES), "x.pdf")},
                content_type="multipart/form-data",
            ).status_code
            == 400
        )

        # Tampered session user_id is rejected and redirected to login.
        for bad_user in ("1", True, 99999):
            with client.session_transaction() as session:
                session[auth.USER_SESSION_KEY] = bad_user
            resp = client.get("/")
            assert resp.status_code == 302
            assert resp.headers["Location"].startswith("/login")

        # Unsafe external redirect target in next is ignored on login.
        unsafe_login = _login_user(
            client, "alice@example.com", VALID_PASSWORD, next_target="https://evil.example/"
        )
        assert unsafe_login.status_code == 303
        assert unsafe_login.headers["Location"] == "/"
