"""Authorization tests: anonymous access, CSRF and two-user isolation (SCRUM-14).

Every test uses temporary SQLite files and a temporary upload folder.
Run from the repository root:  python -m pytest -q
"""

import io
import sqlite3
from contextlib import closing

import pytest
from flask import Flask

import auth
import database
from app import app

TOKEN = "test-csrf-token"  # conftest.TEST_CSRF_TOKEN
PDF = b"%PDF-1.4\n%synthetic test receipt\n%%EOF"
SAMPLE = {"category": "Electronics", "purchase_date": "2026-01-10", "warranty_months": 12}


@pytest.fixture
def env(tmp_path, monkeypatch, login):
    """Two users (alice, bob) with one purchase + document each, plus a legacy
    (unowned) purchase + document. All data is synthetic."""
    monkeypatch.setattr(database, "DATABASE_PATH", tmp_path / "test.sqlite3")
    database.init_db()
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER", str(uploads))
    app.config["TESTING"] = True

    def make_purchase(name, owner):
        purchase_id = database.create_purchase({**SAMPLE, "name": name}, user_id=owner)
        stored = f"{name.lower().replace(' ', '-')}.pdf"
        (uploads / stored).write_bytes(PDF + name.encode())
        doc_id = database.create_document({
            "purchase_id": purchase_id,
            "original_filename": f"{name}.pdf",
            "stored_filename": stored,
            "mime_type": "application/pdf",
        })
        return purchase_id, doc_id

    alice = app.test_client()
    bob = app.test_client()
    alice_id = login(alice, "alice@example.com")
    bob_id = login(bob, "bob@example.com")

    data = {
        "alice": alice, "bob": bob, "alice_id": alice_id, "bob_id": bob_id,
        "uploads": uploads,
    }
    data["alice_item"], data["alice_doc"] = make_purchase("Alice Laptop", alice_id)
    data["bob_item"], data["bob_doc"] = make_purchase("Bob Camera", bob_id)
    data["legacy_item"], data["legacy_doc"] = make_purchase("Legacy Fridge", None)
    return data


def upload(client, purchase_id, token=TOKEN):
    form = {"document": (io.BytesIO(PDF), "new.pdf")}
    if token is not None:
        form["csrf_token"] = token
    return client.post(
        f"/items/{purchase_id}/documents", data=form, content_type="multipart/form-data"
    )


def document_count():
    with closing(sqlite3.connect(database.DATABASE_PATH)) as connection:
        return connection.execute("SELECT count(*) FROM documents").fetchone()[0]


# --- Route policy completeness (no unguarded alternative endpoint) ------------

def _private_rules():
    return [rule for rule in app.url_map.iter_rules()
            if rule.endpoint not in auth.PUBLIC_ENDPOINTS]


def test_every_private_endpoint_has_an_explicit_access_policy():
    """A new route without an ACCESS_POLICY entry fails this test (and 404s)."""
    for rule in _private_rules():
        assert rule.endpoint in auth.ACCESS_POLICY, rule.endpoint
        declared = {argument for argument, _ in auth.ACCESS_POLICY[rule.endpoint]}
        assert set(rule.arguments) == declared, rule.endpoint


def test_access_policy_has_no_stale_entries():
    endpoints = {rule.endpoint for rule in app.url_map.iter_rules()}
    assert set(auth.ACCESS_POLICY) <= endpoints


def test_public_endpoints_are_only_the_expected_ones():
    endpoints = {rule.endpoint for rule in app.url_map.iter_rules()}
    assert endpoints & auth.PUBLIC_ENDPOINTS == {
        "static", "health", "auth.register", "auth.register_submit",
        "auth.register_success", "auth.login", "auth.login_submit", "auth.logout",
    }


def test_every_private_route_rejects_anonymous_users(env):
    adapter = app.url_map.bind("localhost")
    with app.test_client() as anonymous:
        anonymous.get("/login")  # obtain a session CSRF token
        with anonymous.session_transaction() as session:
            token = session[auth.CSRF_SESSION_KEY]
        for rule in _private_rules():
            path = adapter.build(rule.endpoint, {arg: env["alice_item"] for arg in rule.arguments})
            for method in sorted(rule.methods - {"OPTIONS"}):
                response = anonymous.open(path, method=method, data={"csrf_token": token})
                assert response.status_code in (302, 303), (method, path)
                assert response.headers["Location"].startswith("/login"), (method, path)
                assert b"Alice" not in response.data


def test_unlisted_private_endpoint_fails_closed(tmp_path, monkeypatch, login):
    monkeypatch.setattr(database, "DATABASE_PATH", tmp_path / "test.sqlite3")
    database.init_db()
    test_app = Flask(__name__)
    auth.init_app(test_app)

    @test_app.get("/secret/<int:thing_id>")
    def secret(thing_id):
        return "secret data"

    @test_app.get("/also-secret")
    def also_secret():
        return "secret data"

    with test_app.test_client() as client:
        login(client)
        assert client.get("/secret/1").status_code == 404
        assert client.get("/also-secret").status_code == 404


def test_undeclared_url_argument_fails_closed(tmp_path, monkeypatch, login):
    monkeypatch.setattr(database, "DATABASE_PATH", tmp_path / "test.sqlite3")
    database.init_db()
    test_app = Flask(__name__)
    auth.init_app(test_app)

    @test_app.get("/things/<int:thing_id>")
    def thing(thing_id):
        return "thing"

    # Declared without its ID argument: must not be served.
    monkeypatch.setitem(auth.ACCESS_POLICY, "thing", ())
    with test_app.test_client() as client:
        login(client)
        assert client.get("/things/1").status_code == 404


# --- Anonymous users -----------------------------------------------------------

def test_public_pages_stay_public():
    with app.test_client() as anonymous:
        assert anonymous.get("/health").status_code == 200
        assert anonymous.get("/login").status_code == 200
        assert anonymous.get("/register").status_code == 200
        assert anonymous.get("/register/success").status_code == 200
        assert anonymous.get("/static/css/style.css").status_code == 200


def test_anonymous_cannot_read_documents(env):
    with app.test_client() as anonymous:
        response = anonymous.get(f"/documents/{env['alice_doc']}?download=1")
    assert response.status_code == 302
    assert PDF not in response.data


# --- Two-user isolation --------------------------------------------------------

def test_dashboard_shows_only_own_purchases(env):
    alice_page = env["alice"].get("/").get_data(as_text=True)
    bob_page = env["bob"].get("/").get_data(as_text=True)

    assert "Alice Laptop" in alice_page and "Bob Camera" not in alice_page
    assert "Bob Camera" in bob_page and "Alice Laptop" not in bob_page
    assert "Legacy Fridge" not in alice_page + bob_page


def test_owner_can_open_own_item_and_documents(env):
    alice = env["alice"]
    assert alice.get(f"/items/{env['alice_item']}").status_code == 200
    assert alice.get(f"/items/{env['alice_item']}/documents").status_code == 200
    view = alice.get(f"/documents/{env['alice_doc']}")
    assert view.status_code == 200 and view.data.startswith(PDF)


@pytest.mark.parametrize(
    "path",
    [
        "/items/{bob_item}",
        "/items/{bob_item}/documents",
        "/items/{bob_item}/documents?format=html",
        "/items/{bob_item}/documents?format=json",
        "/documents/{bob_doc}",
        "/documents/{bob_doc}?download=1",
    ],
)
def test_user_cannot_read_other_users_records(env, path):
    url = path.format(**env)
    for method in ("GET", "HEAD"):
        response = env["alice"].open(url, method=method)
        assert response.status_code == 404, (method, url)
        assert b"Bob Camera" not in response.data
        assert PDF not in response.data


def test_other_users_ids_look_exactly_like_missing_ids(env):
    foreign = env["alice"].get(f"/items/{env['bob_item']}")
    missing = env["alice"].get("/items/999999")
    assert foreign.status_code == missing.status_code == 404
    assert foreign.data == missing.data

    foreign_doc = env["alice"].get(f"/documents/{env['bob_doc']}")
    missing_doc = env["alice"].get("/documents/999999")
    assert foreign_doc.status_code == missing_doc.status_code == 404
    assert foreign_doc.data == missing_doc.data


def test_user_cannot_upload_to_other_users_purchase(env):
    before = document_count()
    files_before = sorted(env["uploads"].iterdir())

    response = upload(env["alice"], env["bob_item"])

    assert response.status_code == 404
    assert document_count() == before
    assert sorted(env["uploads"].iterdir()) == files_before


def test_owner_can_upload_to_own_purchase(env):
    before = document_count()
    response = upload(env["alice"], env["alice_item"])
    assert response.status_code == 303
    assert document_count() == before + 1


def test_forged_ids_in_query_or_form_do_not_change_access(env):
    alice = env["alice"]
    response = alice.get(f"/documents/{env['bob_doc']}?doc_id={env['alice_doc']}"
                         f"&purchase_id={env['alice_item']}&user_id={env['bob_id']}")
    assert response.status_code == 404
    response = alice.post(
        f"/items/{env['bob_item']}/documents",
        data={"csrf_token": TOKEN, "purchase_id": env["alice_item"],
              "user_id": env["bob_id"], "document": (io.BytesIO(PDF), "x.pdf")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 404


def test_new_purchase_belongs_to_signed_in_user_not_form_owner(env):
    response = env["alice"].post("/items", data={
        "name": "Forged Owner TV", "category": "Electronics",
        "purchase_date": "2026-03-01", "warranty_months": "12",
        "user_id": str(env["bob_id"]), "owner": str(env["bob_id"]),
        "csrf_token": TOKEN,
    })
    assert response.status_code == 302
    created = [p for p in database.list_purchases() if p["name"] == "Forged Owner TV"]
    assert created[0]["user_id"] == env["alice_id"]
    assert "Forged Owner TV" not in env["bob"].get("/").get_data(as_text=True)


# --- Legacy (unowned) purchases: Product Owner policy --------------------------

@pytest.mark.parametrize(
    "path",
    [
        "/items/{legacy_item}",
        "/items/{legacy_item}/documents",
        "/documents/{legacy_doc}",
        "/documents/{legacy_doc}?download=1",
    ],
)
def test_legacy_records_are_hidden_from_every_user(env, path):
    for who in ("alice", "bob"):
        response = env[who].get(path.format(**env))
        assert response.status_code == 404
        assert PDF not in response.data


def test_new_user_does_not_see_or_claim_legacy_purchases(env, login):
    with app.test_client() as newcomer:
        login(newcomer, "newcomer@example.com")
        page = newcomer.get("/").get_data(as_text=True)
        assert "Legacy Fridge" not in page
        assert upload(newcomer, env["legacy_item"]).status_code == 404
    assert database.get_purchase(env["legacy_item"])["user_id"] is None


# --- CSRF on every state-changing route ----------------------------------------

@pytest.mark.parametrize("token", [None, "forged", "токен"])
def test_add_item_requires_csrf(env, token):
    form = {**SAMPLE, "name": "No Token Item", "warranty_months": "12"}
    if token is not None:
        form["csrf_token"] = token
    response = env["alice"].post("/items", data=form)
    assert response.status_code == 400
    assert not [p for p in database.list_purchases() if p["name"] == "No Token Item"]


@pytest.mark.parametrize("token", [None, "forged", "🔑"])
def test_document_upload_requires_csrf(env, token):
    before = document_count()
    response = upload(env["alice"], env["alice_item"], token=token)
    assert response.status_code == 400
    assert document_count() == before


def test_forms_render_csrf_fields(env):
    alice = env["alice"]
    assert 'name="csrf_token"' in alice.get("/items/new").get_data(as_text=True)
    details = alice.get(f"/items/{env['alice_item']}").get_data(as_text=True)
    assert details.count('name="csrf_token"') >= 2  # upload form + logout button


# --- Caching -------------------------------------------------------------------

def test_private_pages_are_not_cached(env):
    alice = env["alice"]
    for path in ("/", f"/items/{env['alice_item']}", f"/documents/{env['alice_doc']}"):
        assert alice.get(path).headers["Cache-Control"] == "no-store"
