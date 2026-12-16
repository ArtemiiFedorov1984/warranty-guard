"""SCRUM-47: document management in isolated databases and upload directories."""

from base64 import b64decode
from contextlib import closing
from io import BytesIO
from pathlib import Path
import re
from types import SimpleNamespace

from flask import Flask
import pytest

import database
from app import app
from conftest import TEST_CSRF_TOKEN
from document_upload import document_upload_bp
from document_view import document_view_bp


CSRF = {"csrf_token": TEST_CSRF_TOKEN}
DELETE = {**CSRF, "confirm_document_delete": "yes"}
EDIT = {**CSRF, "display_stem": "Guide", "document_type": "Manual"}
ITEM = {"name": "Camera", "category": "Electronics", "purchase_date": "2025-01-01", "warranty_months": 24}
TYPES = ("Receipt", "Warranty Certificate", "Invoice", "Manual", "Other")
PDF = b"%PDF-1.4 synthetic\n%%EOF"
PNG = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAAAAAA6fptVAAAACklEQVR4nGP4DwABAQEAsTj2FAAAAABJRU5ErkJggg==")


@pytest.fixture
def env(tmp_path, monkeypatch, login):
    monkeypatch.setattr(database, "DATABASE_PATH", tmp_path / "documents.sqlite3")
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER", str(uploads))
    monkeypatch.setitem(app.config, "TESTING", True)
    database.init_db()
    client = app.test_client()
    owner = login(client)
    item = database.create_purchase(ITEM, user_id=owner)
    path = f"/items/{item}"
    return SimpleNamespace(client=client, owner=owner, item=item, path=path,
                           url=path + "/documents", uploads=uploads)


def upload(env, name="receipt.pdf", **fields):
    response = env.client.post(env.url + "?format=json", data={
        **CSRF, "document": (BytesIO(PDF), name), **fields,
    })
    assert response.status_code == 201
    return response.get_json()


@pytest.fixture
def doc(env):
    row = upload(env)
    url = f"{env.url}/{row['id']}"
    return SimpleNamespace(row=row, id=row["id"], file=env.uploads / row["stored_filename"],
                           edit=url + "/edit", delete=url + "/delete", view=f"/documents/{row['id']}")


def test_upload_defaults_and_all_types(env, doc):
    assert doc.row["document_type"] == "Other" and doc.row["display_name"] is None
    html = env.client.get(env.path).get_data(as_text=True)
    select = html.split('id="upload-document-type"')[1].split("</select>")[0]
    assert re.findall(r"<option[^>]*>([^<]+)</option>", select) == list(TYPES)
    assert 'value="Other" selected' in select
    for label in TYPES:
        row = upload(env, document_type=label)
        assert row["document_type"] == label and row["uploaded_at"]
        assert database.get_document(row["id"]) == row
        assert (env.uploads / row["stored_filename"]).read_bytes() == PDF
    assert env.client.get(env.url).get_json()["documents"] == database.list_documents(env.item)


@pytest.mark.parametrize("bad", ["", "Warranty", "other", ["Other", "Invoice"]])
def test_invalid_explicit_types_never_write(env, bad):
    for suffix in ("", "?format=json"):
        response = env.client.post(env.url + suffix, data={
            **CSRF, "file": (BytesIO(PDF), "invoice.pdf"), "document_type": bad,
        })
        assert response.status_code == 400 and b"document type" in response.data
        assert response.is_json == bool(suffix)
    response = env.client.post("/items", data={
        **CSRF, **ITEM, "receipt_image": (BytesIO(PNG), "photo.png"), "document_type": bad,
    })
    assert response.status_code == 400 and len(database.list_purchases()) == 1
    assert not database.list_documents(env.item) and not list(env.uploads.iterdir())


def test_scan_checkbox_and_dedicated_receipt_default(env, monkeypatch):
    # Isolate the save decision from optional native decoding and OCR libraries.
    monkeypatch.setattr("receipt_ocr.validate_receipt_image", lambda file, **kw: file.read())
    monkeypatch.setattr("receipt_ocr.extract_text_from_image", lambda _: "Total $22.00")
    monkeypatch.setattr("app.validate_receipt_image", lambda _: PNG)

    def form():
        return {**CSRF, "receipt_image": (BytesIO(PNG), "photo.png")}

    scan = env.client.post("/items/scan-receipt", data=form())
    assert scan.status_code == 200 and scan.get_json()["fields"]["price"] == "22.00"
    assert not list(env.uploads.iterdir()) and len(database.list_purchases()) == 1
    assert database.list_documents(env.item) == []
    off = env.client.post("/items", data={**form(), **ITEM, "attach_receipt": "0"})
    assert off.status_code == 302 and not list(env.uploads.iterdir())
    assert database.list_documents(int(off.location.split("/")[-1])) == []
    on = env.client.post("/items", data={**form(), **ITEM, "attach_receipt": ["0", "1"]})
    assert on.status_code == 302
    [receipt] = env.client.get(on.location + "/documents").get_json()["documents"]
    assert receipt["document_type"] == "Receipt"
    assert env.client.post(f"{on.location}/documents/{receipt['id']}/edit", data=EDIT).status_code == 303
    assert database.get_document(receipt["id"])["document_type"] == "Manual"
    assert (env.uploads / receipt["stored_filename"]).read_bytes() == PNG


def test_edit_unicode_escape_original_extension_and_response_headers(env, doc):
    for label in TYPES:
        response = env.client.post(doc.edit, data={
            **CSRF, "document_type": label, "display_stem": '  保証 <Lens> & "Café"  ',
            "stored_filename": "fake.txt", "mime_type": "text/plain", "original_filename": "fake.txt",
        })
        assert response.status_code == 303
        assert database.get_document(doc.id) == {
            **doc.row, "document_type": label, "display_name": '保証 <Lens> & "Café".pdf',
        }
        assert doc.file.read_bytes() == PDF
    for path in (env.path, env.url + "?format=html"):
        html = env.client.get(path).get_data(as_text=True)
        assert '保証 &lt;Lens&gt; &amp; &#34;Café&#34;.pdf' in html and "<Lens>" not in html
        assert "<bdi>.pdf</bdi>" in html
        assert f'action="{doc.edit}"' in html and f'action="{doc.delete}"' in html
    for suffix, mode in (("", "inline"), ("?download=1", "attachment")):
        with env.client.get(doc.view + suffix) as response:
            assert response.data == PDF and response.mimetype == "application/pdf"
            assert response.headers["Content-Disposition"] == f"{mode}; filename=receipt.pdf"
    assert env.client.post(doc.edit, data={**EDIT, "display_stem": "receipt"}).status_code == 303
    assert database.get_document(doc.id)["display_name"] is None


@pytest.mark.parametrize("original,expected", [("legacy", "Guide"), ("many.dots.PDF", "Guide.PDF")])
def test_legacy_names(env, doc, original, expected):
    with closing(database.get_connection()) as db, db:
        db.execute("UPDATE documents SET original_filename = ? WHERE id = ?", (original, doc.id))
    assert env.client.post(doc.edit, data=EDIT).status_code == 303
    assert database.get_document(doc.id)["display_name"] == expected
    assert doc.file.read_bytes() == PDF


@pytest.mark.parametrize("change", [
    *({"display_stem": name} for name in (
        "", "  ", ".", "..", "../copy", "a/b", "a\\b", "C:copy", "a\x00b", "b\n", "a\tb",
        "x\u202ey", "a" * 121, ["one", "two"],
    )),
    {"document_type": ""}, {"document_type": "Warranty Card"}, {"document_type": ["Manual", "Other"]},
])
def test_bad_edit_is_atomic(env, doc, change):
    response = env.client.post(doc.edit + "?format=json", data={**EDIT, **change})
    assert response.status_code == 400 and response.get_json()["error"]
    assert database.get_document(doc.id) == doc.row and doc.file.read_bytes() == PDF


@pytest.mark.parametrize("query,order", [
    ("", "0123"), ("sort=name", "1203"), ("sort=name&direction=desc", "3012"),
    ("sort=type&direction=asc", "2310"), ("sort=type&direction=desc", "0123"),
    ("sort=date&direction=asc", "3021"), ("sort=date&direction=desc", "1023"),
    ("sort=stored_filename", "0123"), ("sort=name&direction=sideways", "0123"),
    ("sort=date&sort=name", "0123"), ("sort=name&direction=asc&direction=desc", "0123"),
])
def test_sorting_matches_rendered_rows_and_json(env, query, order):
    ids = []
    for index, (name, kind, day) in enumerate([
        ("Bravo", "Receipt", 2), ("alpha", "Manual", 3),
        ("ALPHA", "Invoice", 2), ("Zulu", "Invoice", 1),
    ]):
        row = upload(env, "first.pdf" if index == 0 else name + ".pdf", document_type=kind)
        ids.append(row["id"])
        with closing(database.get_connection()) as db, db:
            db.execute("UPDATE documents SET uploaded_at = ? WHERE id = ?", (f"2025-01-0{day} 12:00:00", row["id"]))
    env.client.post(f"{env.url}/{ids[0]}/edit", data={**EDIT, "display_stem": "Bravo", "document_type": "Receipt"})
    expected = [ids[int(i)] for i in order]
    rows = env.client.get(env.url + "?" + query).get_json()["documents"]
    assert [r["id"] for r in rows] == expected
    for path in (env.path + "?", env.url + "?format=html&"):
        html = env.client.get(path + query).get_data(as_text=True)
        assert [int(i) for i in re.findall(r'href="/documents/(\d+)"', html)] == expected
        assert '<span class="document-type">Receipt</span>' in html
        assert "Bravo.pdf" in html and "2 Jan 2025 at 12:00:00" in html


def test_delete_requires_only_the_specific_confirm_button(env, doc):
    html = env.client.get(env.path).get_data(as_text=True)
    deletion = html.split(f'action="{doc.delete}"')[1].split("</form>")[0]
    assert "Cancel" in html and "<bdi>receipt.pdf</bdi>" in deletion
    assert "purchase and its other documents will remain" in deletion and "cannot be undone" in deletion
    assert 'name="confirm_document_delete" value="yes"' in deletion
    assert 'name="csrf_token"' in deletion
    assert env.client.get(doc.delete).status_code == 405
    assert env.client.post(doc.delete + "?confirm_document_delete=yes", data=DELETE).status_code == 400
    for value in (None, "", "cancel", "1", ["yes", "no"], ["yes", "yes"]):
        data = {**CSRF, "confirm_delete": "yes", "confirm_permanent_delete": "yes"}
        if value is not None:
            data["confirm_document_delete"] = value
        assert env.client.post(doc.delete, data=data).status_code == 400
        assert doc.file.read_bytes() == PDF and database.get_document(doc.id) == doc.row


def test_upload_storage_failure_leaves_existing_document(env, doc, monkeypatch):
    def fail_write(*args):
        raise OSError("private failure")

    monkeypatch.setattr("werkzeug.datastructures.FileStorage.save", fail_write)
    response = env.client.post(env.url + "?format=json", data={
        **CSRF, "document": (BytesIO(PDF), "new.pdf"), "document_type": "Invoice",
    })
    assert response.status_code == 503 and "private" not in response.get_json()["error"]
    assert list(env.uploads.iterdir()) == [doc.file] and doc.file.read_bytes() == PDF
    assert database.list_documents(env.item) == [doc.row]


def test_type_only_edit_preserves_long_original_name_and_bounds_new_stem(env):
    name = "L" * 220
    row = upload(env, name + ".pdf")
    edit = f"{env.url}/{row['id']}/edit"
    assert env.client.post(edit, data={**EDIT, "display_stem": name}).status_code == 303
    assert database.get_document(row["id"]) == dict(row, document_type="Manual")
    label = "Ç" * 120
    assert env.client.post(edit, data={**EDIT, "display_stem": label}).status_code == 303
    assert database.get_document(row["id"])["display_name"] == label + ".pdf"


def test_delete_sibling_then_last_document_and_reupload(env, doc):
    sibling = upload(env)
    other_file = env.uploads / sibling["stored_filename"]
    purchase = database.get_purchase(env.item)
    response = env.client.post(doc.delete, data={**DELETE, "stored_filename": other_file.name})
    assert response.status_code == 303 and response.location == env.path + "#documents-heading"
    assert not doc.file.exists() and other_file.read_bytes() == PDF
    assert database.list_documents(env.item) == [sibling]
    assert env.client.post(doc.delete, data=DELETE).status_code == 404
    for suffix in ("", "?download=1"):
        assert env.client.get(doc.view + suffix).status_code == 404
    last = f"{env.url}/{sibling['id']}/delete?format=json"
    assert env.client.post(last, data=DELETE).get_json()["message"] == "Document permanently deleted."
    assert not list(env.uploads.iterdir()) and database.get_purchase(env.item) == purchase
    html = env.client.get(env.path).get_data(as_text=True)
    assert "No documents attached yet." in html and 'name="document"' in html
    assert env.client.post(env.url, data={
        **CSRF, "document": (BytesIO(PDF), "again.pdf"), "document_type": "Invoice",
    }).status_code == 303
    [new] = database.list_documents(env.item)
    assert new["document_type"] == "Invoice" and new["id"] > sibling["id"]


def test_access_csrf_mismatched_parent_and_standalone(env, doc, login):
    other = app.test_client()
    other_owner = login(other, "other@example.com")
    same_owner_item = database.create_purchase(ITEM, env.owner)
    foreign_item = database.create_purchase(ITEM, other_owner)
    standalone = Flask(__name__)
    standalone.config.update(TESTING=True, UPLOAD_FOLDER=str(env.uploads))
    standalone.register_blueprint(document_upload_bp)
    standalone.register_blueprint(document_view_bp)
    standalone_client = standalone.test_client()
    for url, data in ((doc.delete, DELETE), (doc.edit, EDIT)):
        assert env.client.get(url).status_code == 405
        for token in ("", "wrong"):
            assert env.client.post(url, data={**data, "csrf_token": token}).status_code == 400
        assert other.post(url, data=data).status_code == 404
        for item in (same_owner_item, foreign_item):
            wrong = url.replace(env.path, f"/items/{item}")
            assert env.client.post(wrong, data=data).status_code == 404
        assert standalone_client.post(url, data=data).status_code == 404
    assert database.get_document(doc.id) == doc.row and doc.file.read_bytes() == PDF
    assert list(env.uploads.iterdir()) == [doc.file]


@pytest.mark.parametrize("operation", ["edit", "delete"])
@pytest.mark.parametrize("change", ["transfer", "bin"])
def test_change_after_request_guard_prevents_stale_write(env, doc, monkeypatch, operation, change):
    recipient = database.create_user("second@example.com", "synthetic")
    token = database.create_transfer(env.item, env.owner)
    endpoint = operation + "_document"
    original = app.view_functions[endpoint]

    def change_owner_or_state(**kwargs):
        if change == "transfer":
            assert database.accept_transfer(token, recipient) == "ok"
        else:
            assert database.move_purchase_to_bin(env.item, env.owner)
        return original(**kwargs)

    monkeypatch.setitem(app.view_functions, endpoint, change_owner_or_state)
    data = DELETE if operation == "delete" else EDIT
    assert env.client.post(getattr(doc, operation), data=data).status_code == 404
    assert database.get_document(doc.id) == doc.row and doc.file.read_bytes() == PDF


def test_transfer_bin_restore_and_permanent_purchase_deletion(env, doc, login):
    def denied(client):
        for path in (env.path, env.url, env.url + "?format=html", doc.view, doc.view + "?download=1"):
            assert client.get(path).status_code == 404
        for url, data in ((doc.edit, EDIT), (doc.delete, DELETE),
                          (env.url, {**CSRF, "document": (BytesIO(PDF), "extra.pdf")})):
            assert client.post(url, data=data).status_code == 404
        assert database.list_documents(env.item) == [edited]
        assert list(env.uploads.iterdir()) == [doc.file] and doc.file.read_bytes() == PDF

    assert env.client.post(doc.edit, data=EDIT).status_code == 303
    edited = database.get_document(doc.id)
    target = app.test_client()
    login(target, "recipient@example.com")
    token = database.create_transfer(env.item, env.owner)
    assert target.post("/transfer/accept", data={
        **CSRF, "confirm_transfer": "yes", "token": token,
    }).status_code == 303
    denied(env.client)
    assert target.get(env.url).get_json()["documents"] == [edited]
    assert target.post(env.path + "/delete", data={**CSRF, "confirm_delete": "yes"}).status_code == 303
    denied(target)
    database.init_db()
    bin_url = f"/recycle-bin/{env.item}"
    assert target.post(bin_url + "/restore", data=CSRF).status_code == 303
    assert target.get(env.url).get_json()["documents"] == [edited]
    assert b"Guide.pdf" in target.get(env.path).data
    for suffix in ("", "?download=1"):
        with target.get(doc.view + suffix) as response:
            assert response.data == PDF
    assert target.post(doc.edit, data={**EDIT, "document_type": "Invoice"}).status_code == 303
    assert target.post(env.path + "/delete", data={**CSRF, "confirm_delete": "yes"}).status_code == 303
    assert target.post(bin_url + "/delete", data={**CSRF, "confirm_permanent_delete": "yes"}).status_code == 303
    assert not doc.file.exists() and database.get_document(doc.id) is None


def test_failed_document_commit_preserves_row_and_file(env, doc):
    with closing(database.get_connection()) as db:
        db.executescript("""
            CREATE TABLE commit_failure (
                doc_id INTEGER REFERENCES documents(id) DEFERRABLE INITIALLY DEFERRED
            );
            INSERT INTO commit_failure SELECT id FROM documents;
        """)
    response = env.client.post(doc.delete, data=DELETE)
    assert response.status_code == 503 and b"Could not delete" in response.data
    assert database.get_document(doc.id) == doc.row and doc.file.read_bytes() == PDF


@pytest.mark.parametrize("failure", ["missing", "outside", "permission", "case_alias"])
def test_cleanup_only_after_commit_and_only_selected_file(env, doc, monkeypatch, caplog, failure):
    sibling = upload(env)
    sibling_file = env.uploads / sibling["stored_filename"]
    outside = env.uploads.parent / "outside.pdf"
    outside.write_bytes(b"protected")
    if failure == "missing":
        doc.file.unlink()
    elif failure == "permission":
        original = Path.unlink

        def fail_selected(path, *args, **kwargs):
            if path == doc.file:
                assert database.get_document(doc.id) is None
                raise PermissionError("private storage path")
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", fail_selected)
    else:
        name = "../outside.pdf" if failure == "outside" else sibling_file.name.upper()
        with closing(database.get_connection()) as db, db:
            db.execute("UPDATE documents SET stored_filename = ? WHERE id = ?", (name, doc.id))
    response = env.client.post(doc.delete, data=DELETE)
    if failure == "missing":
        assert response.status_code == 303
    else:
        assert response.status_code == 500 and b"removed from the list" in response.data
        assert b"file could not be removed" in response.data
        assert f"File cleanup failed for document {doc.id}" in caplog.text
        assert "private storage path" not in caplog.text and b"private storage path" not in response.data
        assert doc.file.read_bytes() == PDF
    assert database.list_documents(env.item) == [sibling]
    assert sibling_file.read_bytes() == PDF and outside.read_bytes() == b"protected"
