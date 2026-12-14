"""SCRUM-46 matching, dashboard state and authenticated suggestions."""

from datetime import date
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree

import pytest

import app as app_module
import database
from app import app
from purchase_search import EXACT, FUZZY, PARTIAL, match_tier, normalized


SUGGESTIONS = "/purchases/suggestions"


@pytest.mark.parametrize(("value", "expected"), [
    ("  Best \t BUY\n ", "best buy"),
    ("Straße", "strasse"),
    ("Cafe\u0301", "café"),
    (None, ""),
])
def test_normalization(value, expected):
    assert normalized(value) == expected


@pytest.mark.parametrize(("query", "expected"), [
    ("Gaming LAPTOP", EXACT), ("sony", EXACT), ("WH-1000XM5", EXACT),
    (" Best   Buy ", EXACT), ("laptop", PARTIAL), ("WH-1000", PARTIAL),
    ("So", PARTIAL), ("1000", PARTIAL), ("sonny", FUZZY), ("chair", None),
])
def test_search_fields(query, expected):
    item = {"name": "Gaming  laptop", "brand": "Sony", "model": "WH-1000XM5",
            "retailer": "BEST BUY", "category": "chair"}
    assert match_tier(item, normalized(query)) == expected


def test_incomplete_brand_takes_precedence_over_fuzzy_matching():
    assert match_tier({"brand": "Logitech"}, "logitec") == PARTIAL


@pytest.mark.parametrize(("query", "value"), [
    ("Sonny", "Sony"), ("Samsng", "Samsung"), ("Logitch", "Logitech"),
    ("Monitr", "4K Monitor (wide)"), ("Camara", "Camera"),
    ("Keyboerd", "Keyboard"), ("Best Byu", "Best Buy"),
])
def test_minor_typos_in_fields_and_tokens(query, value):
    assert match_tier({"name": value, "model": None}, normalized(query)) == FUZZY


@pytest.mark.parametrize(("query", "value"), [
    ("Sny", "Sony"), ("sone", "Sony"), ("sonic", "sonar"),
    ("phone", "photo"), ("candle", "camera"), ("Keybaird", "Keyboard"),
    ("12345", "12346"), ("XM5000", "XM5001"), ("WH-1000XM4", "WH-1000XM5"),
    ("monitor", "monito2"), ("Anything", None),
])
def test_no_loose_fuzzy_matches(query, value):
    assert match_tier({"model": value}, normalized(query)) is None


class FixedDate(date):
    @classmethod
    def today(cls):
        return date(2026, 12, 12)


@pytest.fixture
def client(tmp_path, monkeypatch, login):
    monkeypatch.setattr(database, "DATABASE_PATH", tmp_path / "search.sqlite3")
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER", str(tmp_path / "uploads"))
    monkeypatch.setitem(app.config, "TESTING", True)
    monkeypatch.setattr(app_module, "date", FixedDate)
    database.init_db()
    client = app.test_client()
    client.user_id = login(client)
    return client


def add(owner, name, start="2026-03-01", months=12, category="Electronics", **fields):
    return database.create_purchase({
        "name": name, "category": category, "purchase_date": start,
        "warranty_months": months, **fields,
    }, user_id=owner)


def dashboard(client, **params):
    response = client.get("/", query_string=params)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    return ElementTree.fromstring(html[html.index("<main"):html.index("</main>") + 7])


def names(page):
    return [node.text for node in page.findall(".//article/a/div/h2")]


def suggestions(client, **params):
    response = client.get(SUGGESTIONS, query_string=params)
    assert response.status_code == 200
    assert response.cache_control.no_store
    return response.get_json()


@pytest.fixture
def collection(client):
    # Expirations relative to today: -1, 0, +30, +31 and +80 days.
    add(client.user_id, "Radio", "2025-12-11", brand="Sony")
    add(client.user_id, "TV", "2025-12-12", brand="Sony")
    add(client.user_id, "Disc", "2026-01-11", category="Other")
    add(client.user_id, "Camera", "2026-01-12", brand="Sony")
    add(client.user_id, "Audio", category="Other", brand="Sony")
    return client


@pytest.mark.parametrize(("filters", "expected"), [
    ({"category": "Other"}, ["Disc", "Audio"]),
    ({"status": "Expired"}, ["Radio"]),
    ({"status": "Expiring Soon"}, ["TV", "Disc"]),
    ({"status": "Active"}, ["Camera", "Audio"]),
    ({"expires_from": "2027-01-11"}, ["Disc", "Camera", "Audio"]),
    ({"expires_to": "2026-12-12"}, ["TV", "Radio"]),
    ({"expires_from": "2026-12-11", "expires_to": "2026-12-12"}, ["TV", "Radio"]),
    ({"expires_from": "2026-12-12", "expires_to": "2026-12-12"}, ["TV"]),
    ({"category": "Electronics", "status": "Active", "expires_from": "2027-01-01"},
     ["Camera"]),
    ({"category": "Other", "sort": "name_asc"}, ["Audio", "Disc"]),
    ({"status": "Active", "expires_to": "2027-03-01", "sort": "expiration_date_desc"},
     ["Audio", "Camera"]),
])
def test_filters_and_boundaries(collection, filters, expected):
    page = dashboard(collection, **filters)
    assert names(page) == expected
    assert [node.text for node in page.findall("dl/div/dd")] == ["5", "2", "2", "1"]
    assert page.findtext("p[@class='result-count']") == f"Showing {len(expected)} of 5 purchases"


def test_leap_month_clamp_is_shared_with_progress_and_suggestions(client):
    add(client.user_id, "Headphones", "2024-01-31", months=1)
    params = dict(q="phones", expires_from="2024-02-29", expires_to="2024-02-29")
    page = dashboard(client, **params)
    assert names(page) == ["Headphones"]
    assert page.find(".//progress").get("value") == "0"
    assert suggestions(client, **params)[0]["name"] == "Headphones"


@pytest.mark.parametrize(("params", "message"), [
    ({"expires_from": "2026-02-29"}, "valid expiration dates"),
    ({"expires_to": "tomorrow"}, "valid expiration dates"),
    ({"expires_from": "20261212"}, "valid expiration dates"),
    ({"expires_from": "2027-01-01", "expires_to": "2026-01-01"}, "on or before"),
    ({"category": "' OR 1=1 --"}, "supported category"),
    ({"status": "Expiring"}, "supported warranty status"),
    ({"q": "x" * 101}, "at most 100"),
])
def test_invalid_filters_show_error_and_suppress_suggestions(collection, params, message):
    params = {"q": "Sony", **params}
    page = dashboard(collection, **params)
    assert message in page.findtext("div[@role='alert']")
    assert page.find(".//input[@name='q']").get("value") == params["q"]
    assert names(page) == []
    assert suggestions(collection, **params) == []


@pytest.mark.parametrize(("invalid", "valid"), [
    ("expires_from", "expires_to"), ("expires_to", "expires_from"),
])
def test_invalid_date_preserves_other_boundary(collection, invalid, valid):
    page = dashboard(collection, **{invalid: "bad", valid: "2027-01-12"})
    assert page.find(".//div[@role='alert']") is not None
    assert page.find(f".//input[@name='{valid}']").get("value") == "2027-01-12"
    assert page.find(f".//input[@name='{invalid}']").get("value") == ""


def test_category_choices_match_purchase_form(collection):
    page = dashboard(collection)
    categories = page.findall(".//select[@name='category']/option")
    assert categories[0].text == "All Categories" and categories[0].get("value") == ""
    editor = collection.get("/items/new").get_data(as_text=True)
    for option in categories[1:]:
        assert f'<option value="{option.text}">{option.text}</option>' in editor
    assert len(categories) == 6


@pytest.mark.parametrize("params", [{}, {"q": ""}, {"q": " \t "}, {"sort": "id; DROP TABLE purchases"}])
def test_default_and_invalid_sort_preserve_priority(collection, params):
    page = dashboard(collection, **params)
    assert names(page) == ["TV", "Disc", "Camera", "Audio", "Radio"]
    assert page.find(".//select[@name='sort']/option[@selected]").get("value") == "priority"


@pytest.mark.parametrize(("sort", "expected"), [
    ("name_asc", ["apple", "Beta", "Zoom"]),
    ("name_desc", ["Zoom", "Beta", "apple"]),
    ("purchase_date_asc", ["Zoom", "apple", "Beta"]),
    ("purchase_date_desc", ["Beta", "apple", "Zoom"]),
    ("expiration_date_asc", ["Beta", "Zoom", "apple"]),
    ("expiration_date_desc", ["apple", "Zoom", "Beta"]),
])
def test_explicit_sort_with_and_without_search_and_filters(client, sort, expected):
    # A fuzzy, partial and exact match with independent purchase and expiry order.
    add(client.user_id, "Zoom", "2024-12-31", months=24, brand="Sony")
    add(client.user_id, "apple", "2025-01-01", months=36, brand="Sonny Corp")
    add(client.user_id, "Beta", "2026-03-14", months=1, brand="Sonny")
    assert names(dashboard(client, sort=sort)) == expected
    assert names(dashboard(client, q="Sonny", sort=sort)) == expected
    add(client.user_id, "Wrong category", brand="Sonny", category="Other")
    add(client.user_id, "Unrelated", brand="Different")
    add(client.user_id, "Too old", "2023-03-01", brand="Sony")
    page = dashboard(client, sort=sort, q="Sonny", category="Electronics", expires_from="2026-01-01")
    assert names(page) == expected


@pytest.mark.parametrize("sort", ["priority", "name_asc", "name_desc", "purchase_date_asc",
                                  "purchase_date_desc", "expiration_date_asc", "expiration_date_desc"])
def test_equal_values_keep_newest_id_first(client, sort):
    add(client.user_id, "Camera")
    add(client.user_id, "CAMERA")
    assert names(dashboard(client, sort=sort, q="camera")) == ["CAMERA", "Camera"]


def test_best_match_only_then_priority_and_suggestion_limit(client):
    add(client.user_id, "First fuzzy", "2025-12-13", brand="Sony")
    add(client.user_id, "Other fuzzy", brand="Sony")
    add(client.user_id, "Partial", "2025-12-12", brand="Sonny Music")
    add(client.user_id, "Sonny TV", brand="Sony")
    add(client.user_id, "Exact", "2025-11-11", brand="Sonny")
    add(client.user_id, "Sonny", brand="Sonny", retailer="Sonny Music")
    expected = ["Sonny", "Exact", "Partial", "Sonny TV", "First fuzzy", "Other fuzzy"]
    assert names(dashboard(client, q="sonny")) == expected
    assert names(dashboard(client, q="sonny", sort="bogus")) == expected
    items = suggestions(client, q="sonny", sort="name_asc")
    assert [item["name"] for item in items] == expected[:5]


def test_combined_filters_state_clear_reset_and_details(collection):
    client = collection
    add(client.user_id, "Different", "2026-01-12")
    add(client.user_id, "Too late", brand="Sony")
    add(client.user_id, "Wrong category", "2026-01-12", brand="Sony", category="Other")
    filters = dict(category="Electronics", status="Active", expires_from="2027-01-01",
                   expires_to="2027-01-12", sort="name_desc")
    params = dict(q="  sONny ", **filters)
    page = dashboard(client, **params)
    assert names(page) == ["Camera"]
    assert page.findtext("p[@class='result-count']") == "Showing 1 of 8 purchases"
    form = page.find("form[@role='search']")
    assert form.get("method") == "get" and form.get("action") == "/"
    assert form.get("data-suggestions") == SUGGESTIONS
    for key, value in params.items():
        control = form.find(f".//*[@name='{key}']")
        assert form.find(f".//label[@for='{control.get('id')}']") is not None
        if control.tag == "select":
            control = control.find("option[@selected]")
        assert control.get("value") == value
    url = page.find(".//article/a").get("href")
    assert suggestions(client, **params) == [
        {"name": "Camera", "purchased": "12 Jan 2026", "url": url}
    ]
    details = client.get(url)
    assert details.status_code == 200 and b"Warranty Overview" in details.data

    clear = form.find(".//button[@name='clear']")
    response = client.get("/", query_string={**params, "clear": clear.get("value")})
    assert response.status_code == 302
    kept = parse_qs(urlsplit(response.location).query)
    assert kept == {key: [value] for key, value in filters.items()}
    assert names(dashboard(client, **filters)) == ["Different", "Camera"]
    reset = form.find(".//a")
    assert reset.text == "Reset All" and reset.get("href") == "/"
    assert len(names(dashboard(client))) == 8


def test_empty_collection_and_no_results_are_distinct(client):
    empty = dashboard(client, q="Camera")
    assert empty.findtext("section/h2") == "No purchases yet"
    assert empty.find(".//a[@href='/items/new']") is not None
    add(client.user_id, "Radio")
    page = dashboard(client, q="Camera")
    assert names(page) == []
    assert "No purchases yet" not in "".join(page.itertext())
    assert page.findtext("section/h2") == "No purchases match your search or filters."
    assert page.find("section[@class='empty-state']/a").get("href") == "/"
    assert page.findtext("p[@class='result-count']") == "Showing 0 of 1 purchase"


def test_only_the_session_owners_collection_is_searchable(client, login):
    other = app.test_client()
    other_id = login(other, "other@example.com")
    own_id = add(client.user_id, "Own camera", brand="Sony")
    foreign_id = add(other_id, "Secret camera", brand="Sony")
    add(None, "Legacy camera", brand="Sony")
    for q in ("Sony", "sonny", "cam", ""):
        params = dict(q=q, user_id=other_id, category="Electronics", status="Active", sort="name_desc")
        page = dashboard(client, **params)
        assert names(page) == ["Own camera"]
        assert [n.text for n in page.findall("dl/div/dd")] == ["1", "1", "0", "0"]
        assert page.findtext("p[@class='result-count']") == "Showing 1 of 1 purchase"
        if q:
            items = suggestions(client, **params)
            assert [item["url"] for item in items] == [f"/items/{own_id}"]
    assert names(dashboard(client, q="Secret")) == []
    assert suggestions(client, q="Secret") == []
    assert suggestions(other, q="sonny", user_id=client.user_id)[0]["url"] == f"/items/{foreign_id}"
    assert client.get(f"/items/{foreign_id}").status_code == 404
    assert other.get(f"/items/{own_id}").status_code == 404


def test_suggestions_require_login_and_minimum_query(client):
    add(client.user_id, "Sony")
    for q in ("", "   ", " S "):
        assert suggestions(client, q=q) == []
    assert names(dashboard(client, q="s")) == ["Sony"]
    anonymous = app.test_client().get(SUGGESTIONS, query_string={"q": "Sony"})
    assert anonymous.status_code == 302
    assert urlsplit(anonymous.location).path == "/login"
    assert parse_qs(urlsplit(anonymous.location).query)["next"] == [SUGGESTIONS + "?q=Sony"]


def test_search_excludes_document_metadata_and_account_fields(client):
    item_id = add(client.user_id, "Camera")
    database.create_document({
        "purchase_id": item_id, "original_filename": "Invoice.pdf",
        "stored_filename": "synthetic.pdf", "mime_type": "application/pdf",
    })
    for q in ("Invoice", "synthetic", "owner@example.com", "Electronics"):
        assert names(dashboard(client, q=q)) == []
        assert suggestions(client, q=q) == []
    assert set(suggestions(client, q="Camera")[0]) == {"name", "url", "purchased"}


def test_escaped_markup_literal_sql_and_maximum_length(client):
    name = '"><img src=x onerror="bad()">'
    add(client.user_id, name, retailer="Store")
    page = dashboard(client, q=name)
    assert page.find(".//img") is None
    assert names(page) == [name]
    assert page.find(".//input[@name='q']").get("value") == name
    assert suggestions(client, q=name)[0]["name"] == name
    assert names(dashboard(client, q="' OR 1=1 --")) == []
    assert suggestions(client, q="' OR 1=1 --") == []
    add(client.user_id, "a" * 100)
    assert names(dashboard(client, q="A" * 100)) == ["a" * 100]
