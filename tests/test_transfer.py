"""Ownership transfer tests (SCRUM-23 issue, SCRUM-24 accept). Synthetic data only."""

import hashlib
import logging
import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree

import pytest

import app as app_module
import database
from app import app
from conftest import TEST_PASSWORD

TOKEN = "test-csrf-token"
SAMPLE = {"category": "Electronics", "purchase_date": "2026-01-10", "warranty_months": 12}


@pytest.fixture
def env(tmp_path, monkeypatch, login):
    monkeypatch.setattr(database, "DATABASE_PATH", tmp_path / "t.sqlite3")
    database.init_db()
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER", str(uploads))
    monkeypatch.setitem(app.config, "TESTING", True)
    monkeypatch.setitem(app.config, "TRANSFER_ORIGIN", "https://guard.example.test")
    alice, bob, carol = app.test_client(), app.test_client(), app.test_client()
    ids = {n: login(c, f"{n}@example.com") for n, c in
           (("alice", alice), ("bob", bob), ("carol", carol))}
    item = database.create_purchase({**SAMPLE, "name": "Alice Laptop"}, user_id=ids["alice"])
    (uploads / "a.pdf").write_bytes(b"%PDF-1.4 synthetic")
    doc = database.create_document({"purchase_id": item, "original_filename": "a.pdf",
                                    "stored_filename": "a.pdf", "mime_type": "application/pdf"})
    return dict(alice=alice, bob=bob, carol=carol, ids=ids, item=item, doc=doc, uploads=uploads)


def issue(env, client="alice"):
    resp = env[client].post(f"/items/{env['item']}/transfer", data={"csrf_token": TOKEN})
    assert resp.status_code == 200
    link = re.search(r'id="transfer-link"[^>]*value="([^"]+)"', resp.get_data(as_text=True)).group(1)
    return resp, link, parse_qs(urlsplit(link).query)["token"][0]


def accept(client, token, **extra):
    data = {"csrf_token": TOKEN, "token": token, "confirm_transfer": "yes", **extra}
    return client.post("/transfer/accept", data=data)


def owner_of(env):
    return database.get_purchase(env["item"])["user_id"]


# --- SCRUM-23 -----------------------------------------------------------------

def test_owner_creates_qr_without_private_data(env):
    resp, link, token = issue(env)
    html = resp.get_data(as_text=True)
    assert "<svg" in html and len(token) >= 40
    assert urlsplit(link).path == "/transfer/accept"
    assert "Alice" not in link and "alice@example.com" not in link
    # The shared Back to Top button also contains an SVG. Verify the actual QR.
    import segno
    expected = segno.make(link, error="m").svg_inline(scale=6, border=4, omitsize=True)
    assert "viewBox" in expected
    assert expected in html.split('class="transfer-qr"', 1)[1].split("</div>", 1)[0]
    assert link == f"https://guard.example.test/transfer/accept?token={token}"
    assert database.get_transfer_offer(token)["purchase_id"] == env["item"]


def test_only_hash_of_token_is_stored(env):
    _, _, token = issue(env)
    with closing(database.get_connection()) as c:
        rows = c.execute("SELECT * FROM transfers").fetchall()
    assert len(rows) == 1 and token not in tuple(rows[0])
    assert rows[0]["token_hash"] == database.hash_transfer_token(token)
    assert rows[0]["token_hash"] == hashlib.sha256(token.encode()).hexdigest()


def test_non_owner_cannot_create_transfer(env):
    resp = env["bob"].post(f"/items/{env['item']}/transfer", data={"csrf_token": TOKEN})
    assert resp.status_code == 404
    assert env["bob"].post(f"/items/{env['item']}/transfer/cancel",
                           data={"csrf_token": TOKEN}).status_code == 404


def test_create_requires_csrf_and_login(env):
    assert env["alice"].post(f"/items/{env['item']}/transfer").status_code == 400
    anon = app.test_client()
    resp = anon.post(f"/items/{env['item']}/transfer", data={"csrf_token": "x"})
    assert resp.status_code in (303, 400)
    assert database.get_pending_transfer_for_user(env["item"], env["ids"]["alice"]) is None


def test_reissue_invalidates_old_token(env):
    _, _, old = issue(env)
    _, _, new = issue(env)
    assert old != new
    assert accept(env["bob"], old).status_code == 404
    assert owner_of(env) == env["ids"]["alice"]
    assert accept(env["bob"], new).status_code == 303


def test_cancel_invalidates_token(env):
    _, _, token = issue(env)
    resp = env["alice"].post(f"/items/{env['item']}/transfer/cancel", data={"csrf_token": TOKEN})
    assert resp.status_code == 303
    assert accept(env["bob"], token).status_code == 404
    assert owner_of(env) == env["ids"]["alice"]


def test_details_page_shows_transfer_controls(env):
    html = env["alice"].get(f"/items/{env['item']}").get_data(as_text=True)
    assert "Create Transfer QR" in html
    issue(env)
    html = env["alice"].get(f"/items/{env['item']}").get_data(as_text=True)
    assert "Cancel Pending Transfer" in html


# --- SCRUM-24 -----------------------------------------------------------------

def test_get_never_transfers(env):
    _, link, _ = issue(env)
    path = urlsplit(link).path + "?" + urlsplit(link).query
    resp = env["bob"].get(path)
    assert resp.status_code == 200 and "Accept Transfer" in resp.get_data(as_text=True)
    assert resp.headers["Referrer-Policy"] == "no-referrer"
    assert owner_of(env) == env["ids"]["alice"]


def test_anonymous_scan_redirects_to_login_and_keeps_token(env):
    _, link, token = issue(env)
    path = urlsplit(link).path + "?" + urlsplit(link).query
    resp = app.test_client().get(path)
    assert resp.status_code == 302 and "/login" in resp.headers["Location"]
    assert parse_qs(urlsplit(resp.location).query)["next"] == [path]
    assert owner_of(env) == env["ids"]["alice"]


def test_accept_moves_ownership_and_documents(env):
    _, _, token = issue(env)
    resp = accept(env["bob"], token)
    assert resp.status_code == 303
    assert owner_of(env) == env["ids"]["bob"]
    assert env["bob"].get(f"/items/{env['item']}").status_code == 200
    with env["bob"].get(f"/documents/{env['doc']}") as response:
        assert response.status_code == 200
    assert env["alice"].get(f"/items/{env['item']}").status_code == 404
    assert env["alice"].get(f"/documents/{env['doc']}").status_code == 404


def test_accept_requires_csrf_and_confirmation(env):
    _, _, token = issue(env)
    assert env["bob"].post("/transfer/accept", data={"token": token, "confirm_transfer": "yes"}).status_code == 400
    assert env["bob"].post("/transfer/accept", data={"csrf_token": TOKEN, "token": token}).status_code == 400
    assert owner_of(env) == env["ids"]["alice"]


def test_accept_requires_login(env):
    _, _, token = issue(env)
    anon = app.test_client()
    with anon.session_transaction() as s:
        s["_csrf_token"] = TOKEN
    assert accept(anon, token).status_code == 303
    assert owner_of(env) == env["ids"]["alice"]


def test_replayed_token_rejected(env):
    _, _, token = issue(env)
    assert accept(env["bob"], token).status_code == 303
    assert accept(env["carol"], token).status_code == 404
    assert owner_of(env) == env["ids"]["bob"]


def test_invalid_and_garbage_tokens_rejected(env):
    for bad in ("", "nope", "x" * 500, "é-ü-ß"):
        assert accept(env["bob"], bad).status_code == 404
    assert env["bob"].get("/transfer/accept?token=nope").status_code == 404
    assert owner_of(env) == env["ids"]["alice"]


def test_expired_token_rejected(env):
    past = datetime.now(timezone.utc) - timedelta(hours=25)
    token = database.create_transfer(env["item"], env["ids"]["alice"], now=past)
    assert database.get_transfer_offer(token) is None
    assert accept(env["bob"], token).status_code == 404
    assert owner_of(env) == env["ids"]["alice"]


def test_self_transfer_rejected(env):
    _, link, token = issue(env)
    assert accept(env["alice"], token).status_code == 400
    assert env["alice"].get(urlsplit(link).path + "?" + urlsplit(link).query).status_code == 400
    assert owner_of(env) == env["ids"]["alice"]
    assert database.get_pending_transfer_for_user(env["item"], env["ids"]["alice"])


def test_submitted_owner_id_is_ignored(env):
    _, _, token = issue(env)
    accept(env["bob"], token, user_id=str(env["ids"]["carol"]), new_owner_id=str(env["ids"]["carol"]))
    assert owner_of(env) == env["ids"]["bob"]


def test_token_dead_if_owner_changed_meanwhile(env):
    _, _, token = issue(env)
    with closing(database.get_connection()) as c:
        c.execute("UPDATE purchases SET user_id = ? WHERE id = ?", (env["ids"]["carol"], env["item"]))
        c.commit()
    assert accept(env["bob"], token).status_code == 404
    assert owner_of(env) == env["ids"]["carol"]
    assert database.get_transfer_offer(token) is None
    assert database.get_pending_transfer_for_user(env["item"], env["ids"]["alice"]) is None
    assert not database.cancel_transfer_for_user(env["item"], env["ids"]["alice"])


def test_concurrent_acceptance_succeeds_once(env):
    token = database.create_transfer(env["item"], env["ids"]["alice"])
    results = []
    barrier = threading.Barrier(2)

    def run(user):
        barrier.wait()
        results.append(database.accept_transfer(token, user))

    threads = [threading.Thread(target=run, args=(env["ids"][n],)) for n in ("bob", "carol")]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == ["invalid", "ok"]
    with closing(database.get_connection()) as c:
        row = c.execute("SELECT * FROM transfers").fetchone()
    assert row["status"] == "accepted" and row["accepted_by_user_id"] == owner_of(env)
    assert owner_of(env) in (env["ids"]["bob"], env["ids"]["carol"])


def test_transfer_removed_when_purchase_deleted(env):
    issue(env)
    moved = env["alice"].post(f"/items/{env['item']}/delete", data={"csrf_token": TOKEN, "confirm_delete": "yes"})
    assert moved.status_code == 303
    with closing(database.get_connection()) as c:
        assert c.execute("SELECT status FROM transfers").fetchone()[0] == "cancelled"
    removed = env["alice"].post(f"/recycle-bin/{env['item']}/delete", data={
        "csrf_token": TOKEN, "confirm_permanent_delete": "yes",
    })
    assert removed.status_code == 303
    with closing(database.get_connection()) as c:
        assert c.execute("SELECT COUNT(*) FROM transfers").fetchone()[0] == 0


# --- Integration with the current Dashboard, authentication and storage -----

def test_existing_database_upgrades_repeatedly_without_data_loss(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DATABASE_PATH", tmp_path / "upgrade.sqlite3")
    # Recreate the pre-transfer tables and apply the original ownership migration.
    schema = database.SCHEMA_PATH.read_text(encoding="utf-8").split("-- Ownership transfers")[0]
    with closing(database.get_connection()) as c:
        c.executescript(schema)
        database._migrate_to_v1(c)
        c.execute("PRAGMA user_version = 1")
        assert database.get_schema_version(c) == 1
        assert not c.execute("SELECT 1 FROM sqlite_master WHERE name='transfers'").fetchone()

    owner = database.create_user("owner@example.com", "synthetic")
    item = database.create_purchase({**SAMPLE, "name": "Existing"}, user_id=owner)
    database.create_purchase({**SAMPLE, "name": "Unassigned"})
    with closing(database.get_connection()) as c, c:
        c.execute("""INSERT INTO documents (purchase_id, original_filename, stored_filename, mime_type)
                     VALUES (?, 'receipt.pdf', 'old.pdf', 'application/pdf')""", (item,))
    expected = [dict(row, deleted_at=None) for row in database.list_purchases()]
    documents = [dict(doc, document_type="Other", display_name=None) for doc in database.list_documents(item)]
    database.init_db()
    token = database.create_transfer(item, owner)
    database.init_db()
    assert database.get_transfer_offer(token)["purchase_id"] == item
    assert (database.list_purchases(), database.list_documents(item)) == (expected, documents)
    with closing(database.get_connection()) as c:
        assert database.get_schema_version(c) == 3
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert any(row["name"] == "idx_transfers_one_pending" and row["unique"] and row["partial"]
                   for row in c.execute("PRAGMA index_list(transfers)"))
        with pytest.raises(sqlite3.IntegrityError, match="transfers.purchase_id"):
            c.execute("INSERT INTO transfers (purchase_id, from_user_id, token_hash, created_at, expires_at) "
                      "SELECT purchase_id, from_user_id, ?, created_at, expires_at FROM transfers",
                      ("b" * 64,))


def test_transfer_link_uses_trusted_origin_and_escapes_names(env):
    name = '<img src=x onerror="bad()">'
    with closing(database.get_connection()) as c, c:
        c.execute("UPDATE purchases SET name = ? WHERE id = ?", (name, env["item"]))
    # The host and proxy headers must not control the destination in the QR.
    client = env["alice"]
    cookie = client.get_cookie(app.config["SESSION_COOKIE_NAME"])
    client.set_cookie(cookie.key, cookie.value, domain="alternate.example")
    resp = client.post(
        f"/items/{env['item']}/transfer", data={"csrf_token": TOKEN},
        base_url="http://alternate.example",
        headers={"X-Forwarded-Host": "untrusted.example", "X-Forwarded-Proto": "http"},
    )
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    link = re.search(r'id="transfer-link"[^>]*value="([^"]+)"', body).group(1)
    assert link.startswith("https://guard.example.test/transfer/accept?token=")
    assert list(parse_qs(urlsplit(link).query)) == ["token"]
    review = env["bob"].get("/transfer/accept?" + urlsplit(link).query)
    assert review.status_code == 200
    for page in (resp, review):
        assert page.cache_control.no_store and page.headers["Referrer-Policy"] == "no-referrer"
        assert name not in page.get_data(as_text=True) and b"&lt;img" in page.data
    assert b"Electronics" in review.data and b"bob@example.com" in review.data
    assert b"alice@example.com" not in review.data and b"a.pdf" not in review.data
    assert b"attached documents" in review.data and b"confirm_transfer" in review.data


def test_bad_origin_does_not_replace_a_working_invitation(env, monkeypatch):
    _, _, token = issue(env)
    for bad in ("", "//example.test", "https://user@example.test", "https://example.test/a",
                "javascript:alert(1)", "http://localhost:invalid", "https://example.test?x"):
        monkeypatch.setitem(app.config, "TRANSFER_ORIGIN", bad)
        result = env["alice"].post(f"/items/{env['item']}/transfer", data={"csrf_token": TOKEN})
        assert result.status_code == 503
        assert database.get_transfer_offer(token) is not None


def test_complete_login_review_and_confirmation(env):
    _, link, token = issue(env)
    path = "/transfer/accept?" + urlsplit(link).query
    visitor = app.test_client()
    redirect = visitor.get(path)
    login = visitor.get(redirect.location)
    body = login.get_data(as_text=True)
    next_path = re.search(r'name="next" value="([^"]+)"', body).group(1)
    assert next_path == path
    with visitor.session_transaction() as session:
        csrf = session["_csrf_token"]
    signed_in = visitor.post("/login", data={
        "csrf_token": csrf, "email": "bob@example.com", "password": TEST_PASSWORD,
        "next": next_path,
    })
    assert signed_in.status_code == 303 and signed_in.location == path
    review = visitor.get(signed_in.location)
    assert review.status_code == 200 and b"Alice Laptop" in review.data
    assert f'name="token" value="{token}"' in review.get_data(as_text=True)
    assert owner_of(env) == env["ids"]["alice"]
    with visitor.session_transaction() as session:
        fresh = session["_csrf_token"]
    assert fresh != csrf
    assert accept(visitor, token, csrf_token=csrf).status_code == 400
    done = accept(visitor, token, csrf_token=fresh)
    assert done.status_code == 303 and done.location == "/"
    assert owner_of(env) == env["ids"]["bob"]
    for response in (redirect, login, signed_in, review, done):
        assert response.cache_control.no_store
        assert response.headers["Referrer-Policy"] == "no-referrer"


def test_invitation_is_rechecked_after_login_and_redacted_in_logs(env, caplog):
    _, link, token = issue(env)
    visitor = app.test_client()
    path = "/transfer/accept?" + urlsplit(link).query
    login = visitor.get(path).location
    visitor.get(login)
    with visitor.session_transaction() as session:
        csrf = session["_csrf_token"]
    with caplog.at_level(logging.INFO, logger="werkzeug"):
        for target in (path, login):
            logging.getLogger("werkzeug").info("GET %s HTTP/1.1", target)
    assert "[redacted]" in caplog.text and token not in caplog.text
    cancel = f"/items/{env['item']}/transfer/cancel"
    assert env["alice"].post(cancel).status_code == 400
    assert database.get_transfer_offer(token)
    assert env["alice"].post(cancel, data={"csrf_token": TOKEN}).status_code == 303
    review = visitor.post("/login", data={
        "csrf_token": csrf, "email": "bob@example.com", "password": TEST_PASSWORD,
        "next": parse_qs(urlsplit(login).query)["next"][0],
    }, follow_redirects=True)
    assert review.status_code == 404 and token.encode() not in review.data
    assert owner_of(env) == env["ids"]["alice"]


def test_24_hour_boundary_and_forged_reference(env):
    start = datetime(2026, 12, 14, 12, tzinfo=timezone.utc)
    token = database.create_transfer(env["item"], env["ids"]["alice"], now=start)
    end = start + timedelta(hours=24)
    assert database.get_transfer_offer(token, now=end - timedelta(seconds=1))
    forged = ("a" if token[0] != "a" else "b") + token[1:]
    assert not database.get_transfer_offer(forged, now=start)
    assert database.accept_transfer(forged, env["ids"]["bob"], now=start) == "invalid"
    assert not database.get_transfer_offer(token, now=end)
    assert database.accept_transfer(token, env["ids"]["bob"], now=end) == "invalid"
    assert owner_of(env) == env["ids"]["alice"]


def test_only_explicit_post_can_mutate_transfer(env):
    path = f"/items/{env['item']}/transfer"
    assert env["alice"].get(path).status_code == 405
    _, _, token = issue(env)
    assert env["alice"].get(path + "/cancel").status_code == 405
    assert env["bob"].get("/transfer/accept", query_string={"token": [token, token]}).status_code == 404
    assert accept(env["bob"], token, confirm_transfer=["yes", "no"]).status_code == 400
    assert accept(env["bob"], [token, token]).status_code == 404
    assert owner_of(env) == env["ids"]["alice"] and database.get_transfer_offer(token)


def test_failed_consumption_rolls_back_ownership_and_document_access(env):
    token = database.create_transfer(env["item"], env["ids"]["alice"])
    with closing(database.get_connection()) as c, c:
        c.execute("""CREATE TRIGGER reject_consumption BEFORE UPDATE ON transfers
                     WHEN NEW.status = 'accepted' BEGIN SELECT RAISE(ABORT, 'synthetic'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="synthetic"):
        database.accept_transfer(token, env["ids"]["bob"])
    assert owner_of(env) == env["ids"]["alice"] and database.get_transfer_offer(token)
    assert database.get_document_for_user(env["doc"], env["ids"]["alice"])
    assert not database.get_document_for_user(env["doc"], env["ids"]["bob"])


def test_issue_while_previous_invitation_is_being_cancelled(env, monkeypatch):
    original = app_module.create_transfer_record

    def cancel_before_render(item_id, owner):
        token = original(item_id, owner)
        assert database.cancel_transfer_for_user(item_id, owner)
        return token

    monkeypatch.setattr(app_module, "create_transfer_record", cancel_before_render)
    response = env["alice"].post(f"/items/{env['item']}/transfer", data={"csrf_token": TOKEN})
    assert response.status_code == 409 and b'id="transfer-link"' not in response.data


def test_simultaneous_reissue_leaves_exactly_one_valid_reference(env):
    barrier = threading.Barrier(2, timeout=5)

    def issue_at_once():
        barrier.wait()
        return database.create_transfer(env["item"], env["ids"]["alice"])

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(issue_at_once) for _ in range(2)]
        tokens = [job.result(timeout=10) for job in jobs]
    assert len(set(tokens)) == 2
    assert sum(database.get_transfer_offer(t) is not None for t in tokens) == 1


def test_cancellation_and_acceptance_have_one_winner(env):
    sender, recipient = env["ids"]["alice"], env["ids"]["bob"]
    token = database.create_transfer(env["item"], sender)
    barrier = threading.Barrier(2, timeout=5)

    def run(action, *args):
        barrier.wait()
        return action(*args)

    with ThreadPoolExecutor(max_workers=2) as pool:
        cancel = pool.submit(run, database.cancel_transfer_for_user, env["item"], sender)
        move = pool.submit(run, database.accept_transfer, token, recipient)
        outcome = cancel.result(timeout=10), move.result(timeout=10), owner_of(env)
    assert outcome in [(True, "invalid", sender), (False, "ok", recipient)]
    assert database.get_transfer_offer(token) is None


def test_delete_and_accept_serialize_without_dangling_documents(env):
    sender, recipient = env["ids"]["alice"], env["ids"]["bob"]
    token = database.create_transfer(env["item"], sender)
    barrier = threading.Barrier(2, timeout=5)

    def delete():
        barrier.wait()
        return env["alice"].post(f"/items/{env['item']}/delete", data={
            "csrf_token": TOKEN, "confirm_delete": "yes",
        }).status_code

    with ThreadPoolExecutor(max_workers=1) as pool:
        deletion = pool.submit(delete)
        barrier.wait()
        accepted = database.accept_transfer(token, recipient) == "ok"
        assert deletion.result(timeout=10) == (404 if accepted else 303)
    assert bool(database.get_purchase_for_user(env["item"], recipient)) == accepted
    assert bool(database.get_document_for_user(env["doc"], recipient)) == accepted
    assert bool(database.get_deleted_purchase_for_user(env["item"], sender)) == (not accepted)
    assert database.get_document(env["doc"])["purchase_id"] == env["item"]
    assert (env["uploads"] / "a.pdf").read_bytes() == b"%PDF-1.4 synthetic"
    assert database.get_transfer_offer(token) is None
    with closing(database.get_connection()) as c:
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []


def test_edit_authorized_before_transfer_cannot_overwrite_new_owners_item(env, monkeypatch):
    token = database.create_transfer(env["item"], env["ids"]["alice"])
    update = app_module.update_purchase_for_user

    def move_then_update(item, sender, data):
        assert database.accept_transfer(token, env["ids"]["bob"]) == "ok"
        return update(item, sender, data)

    monkeypatch.setattr(app_module, "update_purchase_for_user", move_then_update)
    result = env["alice"].post(f"/items/{env['item']}/edit", data={
        **SAMPLE, "csrf_token": TOKEN, "name": "Stale edit",
    })
    assert result.status_code == 404
    assert database.get_purchase_for_user(env["item"], env["ids"]["bob"])["name"] == "Alice Laptop"


@pytest.mark.parametrize(("endpoint", "path"), [
    ("document_view.list_documents_for_item", "/items/{item}/documents"),
    ("document_view.view_document", "/documents/{doc}?download=1"),
])
def test_document_reads_recheck_ownership_after_request_guard(env, monkeypatch, endpoint, path):
    token = database.create_transfer(env["item"], env["ids"]["alice"])
    original = app.view_functions[endpoint]

    def change_before_read(**kwargs):
        assert database.accept_transfer(token, env["ids"]["bob"]) == "ok"
        return original(**kwargs)

    monkeypatch.setitem(app.view_functions, endpoint, change_before_read)
    response = env["alice"].get(path.format(**env))
    assert response.status_code == 404
    assert b"a.pdf" not in response.data and b"synthetic" not in response.data


def test_transactionally_attached_receipt_follows_purchase(env):
    # Exercise the same atomic purchase + metadata insert used after OCR validation.
    receipt = {"original_filename": "receipt.png", "stored_filename": "scan.png",
               "mime_type": "image/png"}
    content = b"synthetic receipt bytes"
    (env["uploads"] / receipt["stored_filename"]).write_bytes(content)
    item = database.create_purchase({**SAMPLE, "name": "Scanned item"},
                                    user_id=env["ids"]["alice"], receipt=receipt)
    [doc] = database.list_documents(item)
    token = database.create_transfer(item, env["ids"]["alice"])
    assert accept(env["bob"], token).status_code == 303
    assert database.list_documents(item) == [doc]
    url = f"/documents/{doc['id']}?download=1"
    assert env["alice"].get(url).status_code == 404
    with env["bob"].get(url) as response:
        assert response.status_code == 200 and response.data == content


def test_ownership_follows_two_transfers_in_dashboard_search_and_documents(env):
    users = ("alice", "bob", "carol")
    doc = database.get_document(env["doc"])
    path = f"/items/{env['item']}"
    for index, owner in enumerate(users):
        if index:
            _, _, token = issue(env, users[index - 1])
            assert accept(env[owner], token).status_code == 303
            assert accept(env[users[index - 1]], token).status_code == 404
        assert database.get_document(env["doc"]) == doc
        assert list(env["uploads"].iterdir()) == [env["uploads"] / "a.pdf"]
        for name in users:
            client = env[name]
            owns = name == owner
            params = {"q": "Laptp", "category": "Electronics", "sort": "name_desc"}
            page = client.get("/", query_string=params).get_data(as_text=True)
            summary = ElementTree.fromstring(page[page.index("<dl"):page.index("</dl>") + 5])
            counts = [int(card.findtext("dd")) for card in summary]
            assert counts[0] == sum(counts[1:]) == int(owns)
            assert ("Showing 1 of 1 purchase" in page) == owns
            assert ("Alice Laptop" in page) == owns
            items = client.get("/purchases/suggestions", query_string=params).get_json()
            assert [item["url"] for item in items] == ([path] if owns else [])
            expected = 200 if owns else 404
            for suffix in ("", "/edit", "/documents", "/documents?format=html"):
                assert client.get(path + suffix).status_code == expected
            for suffix, mode in (("", "inline"), ("?download=1", "attachment")):
                with client.get(f"/documents/{env['doc']}{suffix}") as response:
                    assert response.status_code == expected
                    if owns:
                        assert response.data == b"%PDF-1.4 synthetic"
                        assert response.headers["Content-Disposition"].startswith(mode)
                    else:
                        assert b"synthetic" not in response.data
            if not owns:
                assert client.post(path + "/delete", data={
                    "csrf_token": TOKEN, "confirm_delete": "yes",
                }).status_code == 404
