"""Route tests for the purchase backend (SCRUM-28).

Every test uses a fresh temporary SQLite file, never instance/.
Run from the repository root:  python -m pytest -q
"""

import pytest

import database
from app import app

VALID_FORM = {
    "name": "Laptop RAM 16 GB",
    "category": "Computer Components",
    "purchase_date": "2026-05-15",
    "warranty_months": "24",
    "csrf_token": "test-csrf-token",  # matches conftest.TEST_CSRF_TOKEN (SCRUM-14)
}

# GET /items/<id> is added by PR #4 (feature/item-details).
needs_details_route = pytest.mark.skipif(
    "item_details" not in app.view_functions,
    reason="GET /items/<id> not merged yet (PR #4)",
)


@pytest.fixture
def client(tmp_path, monkeypatch, login):
    monkeypatch.setattr(database, "DATABASE_PATH", tmp_path / "test.sqlite3")
    database.init_db()
    app.config["TESTING"] = True
    with app.test_client() as test_client:
        login(test_client)  # routes require a signed-in user (SCRUM-14)
        yield test_client


# --- Pages -----------------------------------------------------------------

def test_dashboard_works_on_fresh_database(client):
    response = client.get("/")
    assert response.status_code == 200
    assert b"No purchases yet" in response.data


def test_new_item_form_renders_without_error(client):
    response = client.get("/items/new")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert 'action="/items"' in body
    assert 'role="alert"' not in body


# --- Successful save -------------------------------------------------------

def test_valid_purchase_is_saved_and_redirects_to_details(client):
    response = client.post("/items", data=VALID_FORM)

    purchases = database.list_purchases()
    assert len(purchases) == 1
    saved = purchases[0]
    assert response.status_code == 302
    assert response.headers["Location"] == f"/items/{saved['id']}"
    assert saved["name"] == "Laptop RAM 16 GB"
    assert saved["category"] == "Computer Components"
    assert saved["purchase_date"] == "2026-05-15"
    assert saved["warranty_months"] == 24


def test_optional_fields_saved_and_blank_ones_become_none(client):
    client.post("/items", data={**VALID_FORM, "brand": "  Kingston ",
                                "model": "", "retailer": "Example Store",
                                "price": "49.99"})
    saved = database.list_purchases()[0]
    assert saved["brand"] == "Kingston"
    assert saved["model"] is None
    assert saved["retailer"] == "Example Store"
    assert saved["price"] == 49.99


def test_text_fields_are_stripped(client):
    client.post("/items", data={**VALID_FORM, "name": "  Monitor  "})
    assert database.list_purchases()[0]["name"] == "Monitor"


def test_compact_iso_date_is_stored_as_yyyy_mm_dd(client):
    # Python 3.11+ date.fromisoformat also accepts "20260515".
    client.post("/items", data={**VALID_FORM, "purchase_date": "20260515"})
    assert database.list_purchases()[0]["purchase_date"] == "2026-05-15"


def test_saved_purchase_appears_on_dashboard(client):
    client.post("/items", data=VALID_FORM)
    response = client.get("/")
    assert b"Laptop RAM 16 GB" in response.data
    assert b"No purchases yet" not in response.data


def test_warranty_ending_on_last_supported_month_is_accepted(client):
    response = client.post("/items", data={**VALID_FORM,
                                           "purchase_date": "9999-11-15",
                                           "warranty_months": "1"})
    assert response.status_code == 302


# --- Validation errors -----------------------------------------------------

INVALID_CASES = {
    "empty name": {"name": ""},
    "whitespace name": {"name": "   "},
    "name too long": {"name": "x" * 101},
    "missing category": {"category": ""},
    "unknown category": {"category": "Toys"},
    "missing date": {"purchase_date": ""},
    "wrong date format": {"purchase_date": "15/05/2026"},
    "impossible date": {"purchase_date": "2026-02-30"},
    "missing months": {"warranty_months": ""},
    "zero months": {"warranty_months": "0"},
    "negative months": {"warranty_months": "-12"},
    "text months": {"warranty_months": "abc"},
    "decimal months": {"warranty_months": "2.5"},
    "warranty past year 9999": {"purchase_date": "9999-12-01",
                                "warranty_months": "1"},
    "huge months": {"warranty_months": "9" * 30},
    "negative price": {"price": "-1"},
    "text price": {"price": "abc"},
    "nan price": {"price": "NaN"},
    "infinite price": {"price": "Infinity"},
    "price too large for float": {"price": "1e400"},
}


@pytest.mark.parametrize("changes", INVALID_CASES.values(),
                         ids=INVALID_CASES.keys())
def test_invalid_input_rerenders_form_with_400_and_saves_nothing(client, changes):
    response = client.post("/items", data={**VALID_FORM, **changes})

    assert response.status_code == 400
    body = response.get_data(as_text=True)
    assert 'role="alert"' in body
    assert 'action="/items"' in body
    assert database.list_purchases() == []


def test_error_message_is_shown(client):
    response = client.post("/items", data={**VALID_FORM, "warranty_months": "0"})
    assert b"Warranty duration must be positive" in response.data


def test_submitted_values_are_kept_after_error(client):
    form = {**VALID_FORM, "brand": "Kingston", "model": "Fury",
            "retailer": "Example Store", "price": "49.99",
            "warranty_months": "0"}
    body = client.post("/items", data=form).get_data(as_text=True)

    assert 'value="Laptop RAM 16 GB"' in body
    assert '<option value="Computer Components" selected>' in body
    assert 'value="2026-05-15"' in body
    assert 'value="0"' in body
    assert 'value="Kingston"' in body
    assert 'value="Fury"' in body
    assert 'value="Example Store"' in body
    assert 'value="49.99"' in body


def test_kept_values_are_html_escaped(client):
    body = client.post("/items", data={**VALID_FORM,
                                       "name": '"><script>alert(1)</script>',
                                       "warranty_months": "0"}).get_data(as_text=True)
    assert "<script>alert(1)</script>" not in body
    assert "&lt;script&gt;" in body


# --- Details page (route from PR #4) ---------------------------------------

@needs_details_route
def test_redirect_target_shows_saved_purchase(client):
    response = client.post("/items", data=VALID_FORM, follow_redirects=True)
    assert response.status_code == 200
    assert b"Laptop RAM 16 GB" in response.data


@needs_details_route
def test_unknown_item_returns_404(client):
    assert client.get("/items/9999").status_code == 404
