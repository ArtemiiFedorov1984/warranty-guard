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

import database

_TEST_ROOT = Path(tempfile.mkdtemp(prefix="warranty-guard-tests-"))
database.DATABASE_PATH = _TEST_ROOT / "instance" / "warranty_guard.sqlite3"


def pytest_unconfigure(config):
    shutil.rmtree(_TEST_ROOT, ignore_errors=True)
