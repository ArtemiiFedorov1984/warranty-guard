"""Pytest safety net: keep test runs away from the real local database.

app.py calls init_db() when it is imported, and test modules import app
before their fixtures point database.DATABASE_PATH at a temporary file. Without
this file, every test run would create tables and apply migrations in
instance/warranty_guard.sqlite3. Pytest loads this conftest before collecting
any test module, so the import-time init_db() uses a throwaway database.

Fixtures still monkeypatch DATABASE_PATH to their own temporary files.
"""

import shutil
import tempfile
from pathlib import Path

import pytest
from werkzeug.security import generate_password_hash

import database
import document_upload

# Never collect runtime storage or duplicate tests inside the local handoff.
collect_ignore = ["instance", "uploads", "Nacer-Integration"]

_TEST_ROOT = Path(tempfile.mkdtemp(prefix="warranty-guard-tests-"))
database.DATABASE_PATH = _TEST_ROOT / "instance" / "warranty_guard.sqlite3"
# app.py also creates its upload directory during collection.
document_upload.DEFAULT_UPLOAD_FOLDER = _TEST_ROOT / "uploads"

# Known CSRF token placed in logged-in test sessions (SCRUM-14). Route tests
# include it in POST data; CSRF itself is tested in test_access_control.py.
TEST_CSRF_TOKEN = "test-csrf-token"
TEST_PASSWORD = "test-password-123"


def pytest_unconfigure(config):
    shutil.rmtree(_TEST_ROOT, ignore_errors=True)


@pytest.fixture
def login():
    """Sign a Flask test client in as a (synthetic) user; returns the user id.

    Uses whatever database.DATABASE_PATH the test has set up. The user is
    created on first use with TEST_PASSWORD.
    """
    def _login(client, email="owner@example.com"):
        user = database.get_user_by_email(email)
        if user is None:
            user_id = database.create_user(
                email, generate_password_hash(TEST_PASSWORD, method="scrypt")
            )
        else:
            user_id = user["id"]
        with client.session_transaction() as session:
            session.clear()
            session["user_id"] = user_id
            session["_csrf_token"] = TEST_CSRF_TOKEN
        return user_id
    return _login
