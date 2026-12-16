"""SCRUM-45. All database rows, sessions and files are synthetic."""

import io
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, timezone
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest
from flask import Flask

import app as app_module
import database
from app import app
from conftest import TEST_CSRF_TOKEN
from document_view import document_view_bp
from purchase_search import SORT_OPTIONS


CSRF = {"csrf_token": TEST_CSRF_TOKEN}
MOVE = {**CSRF, "confirm_delete": "yes"}
PURGE = {**CSRF, "confirm_permanent_delete": "yes"}
PURCHASE = {
    "name": "Studio Camera", "category": "Electronics", "brand": "Optics",
    "model": "C-12", "price": 449.99, "retailer": "Photo Store",
    "purchase_date": "2024-02-29", "warranty_months": 12,
}
RECEIPT = {
    "original_filename": "receipt.pdf", "stored_filename": "scan.pdf",
    "mime_type": "application/pdf",
}
PDF = b"%PDF-1.4 synthetic receipt\n%%EOF"


@pytest.fixture
def storage(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DATABASE_PATH", tmp_path / "bin.sqlite3")
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER", str(uploads))
    monkeypatch.setitem(app.config, "TESTING", True)
    monkeypatch.setitem(app.config, "TRANSFER_ORIGIN", "https://guard.example.test")
    return uploads


@pytest.fixture
def env(storage, login):
    database.init_db()
    client = app.test_client()
    owner = login(client)
    item = database.create_purchase(PURCHASE, user_id=owner, receipt=RECEIPT)
    file = storage / RECEIPT["stored_filename"]
    file.write_bytes(PDF)
    [doc] = database.list_documents(item)
    return SimpleNamespace(
        client=client, owner=owner, item=item, doc=doc, file=file,
        path=f"/items/{item}", restore=f"/recycle-bin/{item}/restore",
        purge=f"/recycle-bin/{item}/delete",
    )


def move(env):
    response = env.client.post(env.path + "/delete", data=MOVE)
    assert response.status_code == 303 and response.location == "/"
    return database.get_deleted_purchase_for_user(env.item, env.owner)


def test_v1_upgrade_preserves_owner_receipt_and_pending_invitation(storage):
    # Reconstruct the last released schema independently of the new migration.
    with closing(database.get_connection()) as db:
        db.executescript(database.SCHEMA_PATH.read_text(encoding="utf-8"))
        db.executescript("""
            ALTER TABLE purchases ADD COLUMN user_id INTEGER REFERENCES users(id);
            CREATE INDEX idx_purchases_user_id ON purchases(user_id);
            PRAGMA user_version = 1;
        """)
    owner = database.create_user("original@example.com", "synthetic")
    item = database.create_purchase(PURCHASE, user_id=owner)
    with closing(database.get_connection()) as db, db:
        db.execute(
            """INSERT INTO documents (purchase_id, original_filename, stored_filename, mime_type)
               VALUES (:purchase_id, :original_filename, :stored_filename, :mime_type)""",
            dict(RECEIPT, purchase_id=item),
        )
    file = storage / RECEIPT["stored_filename"]
    file.write_bytes(PDF)
    purchase = database.get_purchase(item)
    assert "deleted_at" not in purchase
    documents = database.list_documents(item)
    token = "a" * 43
    with closing(database.get_connection()) as db, db:
        db.execute(
            """INSERT INTO transfers (purchase_id, from_user_id, token_hash, created_at, expires_at)
               VALUES (?, ?, ?, CURRENT_TIMESTAMP, datetime('now', '+1 day'))""",
            (item, owner, database.hash_transfer_token(token)),
        )
        invitation = dict(db.execute("SELECT * FROM transfers").fetchone())

    database.init_db()
    database.init_db()
    assert database.list_purchases_for_user(owner) == [{**purchase, "deleted_at": None}]
    assert not database.list_deleted_purchases_for_user(owner)
    assert database.list_documents_for_user(item, owner) == [
        dict(doc, document_type="Other", display_name=None) for doc in documents
    ]
    assert file.read_bytes() == PDF
    assert database.get_transfer_offer(token)["purchase_id"] == item
    with closing(database.get_connection()) as db:
        assert database.get_schema_version(db) == 3
        assert dict(db.execute("SELECT * FROM transfers").fetchone()) == invitation
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_round_trip_preserves_warranty_and_files_across_restart(env, storage, monkeypatch, login):
    def forbidden_cleanup(*args):
        pytest.fail("Only permanent deletion may clean up files")

    monkeypatch.setattr(app_module, "_remove_document_file", forbidden_cleanup)
    upload = env.client.post(env.path + "/documents?format=json", data={
        **CSRF, "document": (io.BytesIO(PDF + b" warranty"), "warranty.pdf"),
    })
    assert upload.status_code == 201
    docs = database.list_documents(env.item)
    assert docs == [env.doc, upload.get_json()]

    def files():
        return {f.name: (f.stat().st_ino, f.stat().st_mtime_ns, f.read_bytes()) for f in storage.iterdir()}

    original = database.get_purchase(env.item)
    contents = files()
    assert len(contents) == 2
    assert b'2025-02-28' in env.client.get(env.path).data
    deleted = move(env)
    stamp = datetime.strptime(deleted["deleted_at"], "%Y-%m-%d %H:%M:%S")
    assert stamp <= datetime.now(timezone.utc).replace(tzinfo=None)
    assert deleted == {**original, "deleted_at": deleted["deleted_at"]}
    assert env.client.post(env.path + "/delete", data=MOVE).status_code == 404
    database.init_db()
    client = app.test_client()
    assert login(client) == env.owner
    assert database.get_purchase(env.item) == deleted
    assert database.list_documents(env.item) == docs and files() == contents
    assert b"2 documents" in client.get("/recycle-bin").data

    result = client.post(env.restore, data={**CSRF, "warranty_months": 99, "user_id": 99})
    assert result.status_code == 303 and result.location == "/recycle-bin"
    assert client.post(env.restore, data=CSRF).status_code == 404
    assert b"Your recycle bin is empty." in client.get("/recycle-bin").data
    assert database.list_purchases() == [original]
    assert b'2025-02-28' in client.get(env.path).data
    assert database.list_documents_for_user(env.item, env.owner) == docs
    assert files() == contents
    for doc in docs:
        for suffix, mode in [("", "inline"), ("?download=1", "attachment")]:
            with client.get(f"/documents/{doc['id']}{suffix}") as response:
                assert response.status_code == 200
                assert response.headers["Content-Disposition"].startswith(mode)
                assert response.data == contents[doc["stored_filename"]][2]


def test_bin_is_private_ordered_and_has_explicit_actions(env, login):
    anonymous = app.test_client()
    response = anonymous.get("/recycle-bin")
    assert response.status_code == 302 and response.location.startswith("/login")
    assert b'href="/recycle-bin"' not in anonymous.get("/login").data
    assert b'href="/recycle-bin"' in env.client.get("/").data
    assert b"Your recycle bin is empty." in env.client.get("/recycle-bin").data
    other = login(app.test_client(), "other@example.com")
    private = database.create_purchase({**PURCHASE, "name": "Private"}, other)
    assert database.move_purchase_to_bin(private, other)
    database.create_purchase({**PURCHASE, "name": "Still active"}, env.owner)
    move(env)
    for name in ("Older", "Newer & <Lens>"):
        item = database.create_purchase({**PURCHASE, "name": name}, env.owner)
        assert database.move_purchase_to_bin(item, env.owner)

    with closing(database.get_connection()) as db, db:
        db.execute(
            """UPDATE purchases SET deleted_at = CASE WHEN name = 'Older'
               THEN '2026-01-01 11:22:33' ELSE '2026-01-02 11:22:33' END
               WHERE deleted_at IS NOT NULL"""
        )
    response = env.client.get(f"/recycle-bin?user_id={other}")
    assert response.status_code == 200 and response.cache_control.no_store
    html = response.get_data(as_text=True)
    assert "Private" not in html and "Still active" not in html
    assert html.index("Newer &amp; &lt;Lens&gt;") < html.index("Studio Camera") < html.index("Older")
    assert "Electronics" in html and "2 Jan 2026 at 11:22:33 UTC" in html
    assert "1 document" in html and "0 documents" in html
    assert 'href="/">Back to My Purchases' in html
    assert "cannot be recovered" in html and "Delete Permanently" in html
    assert 'id="purchase-query"' not in html and f'href="{env.path}"' not in html
    for path in (env.restore, env.purge):
        form = re.search(f'<form action="{path}" method="POST">(.*?)</form>', html, re.S)[1]
        assert f'name="csrf_token" value="{TEST_CSRF_TOKEN}"' in form
    assert 'type="checkbox" name="confirm_permanent_delete" value="yes" required' in form
    assert "checked" not in form


def test_deleted_purchase_rejects_active_routes_and_stale_edits(env, storage, monkeypatch):
    update = database.update_purchase_for_user

    def delete_first(item, owner, data):
        assert database.move_purchase_to_bin(item, owner)
        return update(item, owner, data)

    monkeypatch.setattr(app_module, "update_purchase_for_user", delete_first)
    assert env.client.post(env.path + "/edit", data={
        **CSRF, **PURCHASE, "name": "Stale edit",
    }).status_code == 404
    deleted = database.get_deleted_purchase_for_user(env.item, env.owner)
    assert deleted["name"] == PURCHASE["name"]
    for path in (env.path, env.path + "/edit", env.path + "/documents",
                 env.path + "/documents?format=html", f"/documents/{env.doc['id']}",
                 f"/documents/{env.doc['id']}?download=1"):
        assert env.client.get(path).status_code == 404
    for suffix in ("/edit", "/documents", "/transfer", "/transfer/cancel"):
        response = env.client.post(env.path + suffix, data={
            **CSRF, **PURCHASE, "document": (io.BytesIO(PDF), "new.pdf"),
            "receipt_image": (io.BytesIO(b"synthetic"), "new.png"),
        })
        assert response.status_code == 404
    assert database.list_documents_for_user(env.item, env.owner) is None
    assert database.get_document_for_user(env.doc["id"], env.owner) is None
    assert database.get_purchase(env.item) == deleted
    assert database.list_documents(env.item) == [env.doc]
    assert list(storage.iterdir()) == [env.file] and env.file.read_bytes() == PDF


def test_standalone_document_blueprint_also_excludes_deleted_purchases(env, storage):
    standalone = Flask(__name__)
    standalone.config.update(TESTING=True, UPLOAD_FOLDER=str(storage))
    standalone.register_blueprint(document_view_bp)
    client = standalone.test_client()
    move(env)
    assert client.get(env.path + "/documents").status_code == 404
    assert client.get(f"/documents/{env.doc['id']}?download=1").status_code == 404
    assert env.file.read_bytes() == PDF


def test_dashboard_search_filters_and_suggestions_follow_state(env, monkeypatch):
    class Today(date):
        @classmethod
        def today(cls):
            return date(2025, 2, 20)

    monkeypatch.setattr(app_module, "date", Today)
    database.create_purchase({
        **PURCHASE, "name": "Radio", "category": "Other", "purchase_date": "2025-01-01",
    }, env.owner)

    def dashboard(**params):
        response = env.client.get("/", query_string=params)
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        return ElementTree.fromstring(html[html.index("<main"):html.index("</main>") + 7])

    def check(visible):
        page = dashboard()
        assert [int(x.text) for x in page.findall("dl/div/dd")] == [1 + visible, 1, int(visible), 0]
        assert [x.text for x in page.findall(".//article//h2")] == (
            ["Studio Camera", "Radio"] if visible else ["Radio"]
        )
        for sort in SORT_OPTIONS:
            result = dashboard(sort=sort)
            assert len(result.findall(".//article")) == 1 + visible
            assert bool(result.findall(f".//article/a[@href='{env.path}']")) == visible
        for q in ("Studio Camera", "Stud", "Camara"):
            params = dict(q=q, category="Electronics", status="Expiring Soon",
                          expires_from="2025-02-28", expires_to="2025-02-28", sort="name_desc")
            filtered = dashboard(**params)
            assert len(filtered.findall(".//article")) == int(visible)
            expected = "Showing 1 of 2 purchases" if visible else "Showing 0 of 1 purchase"
            assert expected in "".join(filtered.itertext())
            suggestions = env.client.get("/purchases/suggestions", query_string=params)
            assert suggestions.cache_control.no_store
            assert [s["url"] for s in suggestions.get_json()] == ([env.path] if visible else [])

    check(True)
    move(env)
    check(False)
    assert env.client.post(env.restore, data=CSRF).status_code == 303
    check(True)


def test_bin_actions_require_correct_state_owner_post_and_csrf(env, login):
    other = app.test_client()
    other_id = login(other, "other@example.com")
    actions = [(env.restore, CSRF), (env.purge, PURGE)]
    for path, data in actions:
        assert env.client.post(path, data=data).status_code == 404
    assert database.delete_purchase_for_user(env.item, env.owner) is None
    assert not database.restore_purchase_for_user(env.item, env.owner)
    deleted = move(env)
    for path, data in actions:
        assert env.client.get(path).status_code == 405
        assert other.post(path, data={**data, "user_id": env.owner}).status_code == 404
        for csrf in ({}, {"csrf_token": "invalid"}):
            form = {k: v for k, v in data.items() if k != "csrf_token"}
            assert env.client.post(path, data={**form, **csrf}).status_code == 400
    assert database.delete_purchase_for_user(env.item, other_id) is None
    assert not database.restore_purchase_for_user(env.item, other_id)
    assert database.get_purchase(env.item) == deleted
    assert database.get_document(env.doc["id"]) == env.doc and env.file.read_bytes() == PDF


def test_permanent_confirmation_is_separate_and_unambiguous(env):
    deleted = move(env)
    for value in (None, "", "no", ["yes", "no"], ["yes", "yes"]):
        form = dict(MOVE)
        if value is not None:
            form["confirm_permanent_delete"] = value
        assert env.client.post(env.purge, data=form).status_code == 400
        assert database.get_purchase(env.item) == deleted
        assert env.file.read_bytes() == PDF
    assert env.client.post(env.path + "/delete", data={**MOVE, **PURGE}).status_code == 404


def test_cancelled_invitation_stays_invalid_and_new_owner_controls_bin(env, login):
    recipient = app.test_client()
    receiver = login(recipient, "recipient@example.com")
    old = database.create_transfer(env.item, env.owner)
    offer = "/transfer/accept"
    assert recipient.get(offer, query_string={"token": old}).status_code == 200
    move(env)
    assert database.create_transfer(env.item, env.owner) is None

    def rejected():
        assert recipient.get(offer, query_string={"token": old}).status_code == 404
        assert recipient.post(offer, data={**CSRF, "token": old, "confirm_transfer": "yes"}).status_code == 404

    rejected()
    assert env.client.post(env.restore, data=CSRF).status_code == 303
    rejected()
    new = env.client.post(env.path + "/transfer", data=CSRF)
    assert new.status_code == 200
    token = re.search(r"/transfer/accept\?token=([A-Za-z0-9_-]{43})", new.get_data(as_text=True))[1]
    assert token != old
    assert recipient.post(offer, data={**CSRF, "token": token, "confirm_transfer": "yes"}).status_code == 303
    assert env.client.post(env.path + "/delete", data=MOVE).status_code == 404
    assert recipient.post(env.path + "/delete", data=MOVE).status_code == 303
    assert b"Studio Camera" in recipient.get("/recycle-bin").data
    assert b"Studio Camera" not in env.client.get("/recycle-bin").data
    assert env.client.post(env.restore, data=CSRF).status_code == 404
    assert env.client.post(env.purge, data=PURGE).status_code == 404
    assert database.get_deleted_purchase_for_user(env.item, receiver)
    assert env.file.read_bytes() == PDF
    with closing(database.get_connection()) as db:
        assert [r[0] for r in db.execute("SELECT status FROM transfers ORDER BY id")] == ["cancelled", "accepted"]
    assert recipient.post(env.purge, data=PURGE).status_code == 303
    with closing(database.get_connection()) as db:
        assert db.execute("SELECT count(*) FROM transfers").fetchone()[0] == 0
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert not env.file.exists()


def test_transfer_lookup_checks_active_state_even_for_stale_pending_row(env):
    token = database.create_transfer(env.item, env.owner)
    recipient = database.create_user("recipient@example.com", "synthetic")
    # Deliberately inconsistent data proves that state is checked independently.
    with closing(database.get_connection()) as db, db:
        db.execute("UPDATE purchases SET deleted_at = CURRENT_TIMESTAMP WHERE id = ?", (env.item,))
    assert database.get_pending_transfer_for_user(env.item, env.owner) is None
    assert database.get_transfer_offer(token) is None
    assert database.accept_transfer(token, recipient) == "invalid"
    assert database.get_deleted_purchase_for_user(env.item, env.owner)


def test_failed_cancellation_rolls_back_move(env):
    token = database.create_transfer(env.item, env.owner)
    with closing(database.get_connection()) as db:
        db.executescript("""
            CREATE TRIGGER fail_cancel BEFORE UPDATE OF status ON transfers
            BEGIN SELECT RAISE(ABORT, 'simulated cancellation error'); END;
        """)
    response = env.client.post(env.path + "/delete", data=MOVE)
    assert response.status_code == 503
    assert database.get_purchase_for_user(env.item, env.owner)
    assert database.get_transfer_offer(token)["purchase_id"] == env.item
    assert env.file.read_bytes() == PDF


def test_failed_commit_preserves_bin_documents_and_files(env):
    database.create_transfer(env.item, env.owner)
    deleted = move(env)
    # A deferred constraint fails on COMMIT, after DELETE and both cascades.
    with closing(database.get_connection()) as db:
        db.executescript("""
            CREATE TABLE commit_failure (
                item INTEGER REFERENCES purchases(id) DEFERRABLE INITIALLY DEFERRED
            );
            INSERT INTO commit_failure SELECT id FROM purchases;
        """)
    response = env.client.post(env.purge, data=PURGE)
    assert response.status_code == 503 and b"Could not update" in response.data
    assert database.get_purchase(env.item) == deleted
    assert database.list_documents(env.item) == [env.doc]
    assert env.file.read_bytes() == PDF
    with closing(database.get_connection()) as db:
        assert db.execute("SELECT status FROM transfers").fetchone()[0] == "cancelled"
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    assert env.client.post(env.restore, data=CSRF).status_code == 303


def test_permanent_delete_uses_only_owned_metadata(env, storage):
    other = database.create_user("other@example.com", "synthetic")
    other_item = database.create_purchase(PURCHASE, other, receipt={**RECEIPT, "stored_filename": "other.pdf"})
    other_file = storage / "other.pdf"
    other_file.write_bytes(b"private")
    [control] = database.list_documents(other_item)
    move(env)
    response = env.client.post(env.purge, data={
        **PURGE, "stored_filename": "other.pdf", "purchase_id": other_item, "user_id": other,
    })
    assert response.status_code == 303 and response.location == "/recycle-bin"
    assert database.get_purchase(env.item) is None and not env.file.exists()
    assert database.get_document(env.doc["id"]) is None
    assert database.list_documents_for_user(other_item, other) == [control]
    assert other_file.read_bytes() == b"private"
    assert env.client.post(env.purge, data=PURGE).status_code == 404
    assert env.client.post(env.restore, data=CSRF).status_code == 404


def test_storage_resolution_failure_is_reported_after_commit(env, storage, monkeypatch, caplog):
    move(env)
    resolve = type(storage).resolve

    def fail_storage(path, *args, **kwargs):
        if path == storage:
            raise PermissionError("synthetic storage failure")
        return resolve(path, *args, **kwargs)

    monkeypatch.setattr(type(storage), "resolve", fail_storage)
    response = env.client.post(env.purge, data=PURGE)
    assert response.status_code == 500 and b"files could not be removed" in response.data
    assert "synthetic storage failure" in caplog.text
    assert database.get_purchase(env.item) is None and database.get_document(env.doc["id"]) is None
    assert env.file.read_bytes() == PDF


def test_restore_and_permanent_delete_serialize_after_both_guards(env, login, monkeypatch):
    move(env)
    second = app.test_client()
    assert login(second) == env.owner
    ready = threading.Barrier(2, timeout=5)

    def synchronize(view):
        def run(**kwargs):
            ready.wait()
            return view(**kwargs)
        return run

    for endpoint in ("restore_item", "permanently_delete_item"):
        monkeypatch.setitem(app.view_functions, endpoint, synchronize(app.view_functions[endpoint]))
    with ThreadPoolExecutor(max_workers=2) as pool:
        restore = pool.submit(env.client.post, env.restore, data=CSRF)
        purge = pool.submit(second.post, env.purge, data=PURGE)
        result = restore.result(timeout=10).status_code, purge.result(timeout=10).status_code
    assert result in ((303, 404), (404, 303))
    if result[0] == 303:
        assert database.get_purchase_for_user(env.item, env.owner)
        assert database.list_documents(env.item) == [env.doc] and env.file.read_bytes() == PDF
    else:
        assert database.get_purchase(env.item) is None
        assert database.list_documents(env.item) == [] and not env.file.exists()
