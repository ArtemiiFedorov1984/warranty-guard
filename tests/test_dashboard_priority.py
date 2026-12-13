"""Dashboard ordering and highlighting (SCRUM-22)."""

from datetime import date
from html.parser import HTMLParser
import pytest

import app as app_module
import database
from app import app


class FixedDate(date):
    @classmethod
    def today(cls):
        return date(2026, 12, 12)


class PurchaseLinkParser(HTMLParser):
    """Extract purchase detail links in their displayed order."""

    def __init__(self):
        super().__init__()
        self.purchase_ids = []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return

        href = dict(attrs).get("href") or ""
        prefix = "/items/"

        if href.startswith(prefix):
            item_id = href[len(prefix):]

            if item_id.isdecimal():
                self.purchase_ids.append(int(item_id))

@pytest.fixture
def client(tmp_path, monkeypatch, login):
    monkeypatch.setattr(database, "DATABASE_PATH", tmp_path / "priority.sqlite3")
    monkeypatch.setattr(app_module, "date", FixedDate)
    database.init_db()
    monkeypatch.setitem(app.config, "TESTING", True)
    with app.test_client() as test_client:
        test_client.user_id = login(test_client)
        yield test_client


def add(user_id, name, purchase_date, months=12):
    database.create_purchase(
        {"name": name, "category": "Electronics",
         "purchase_date": purchase_date, "warranty_months": months},
        user_id=user_id,
    )


def test_dashboard_orders_by_warranty_priority(client):
    uid = client.user_id

    # Expiration dates with today = 2026-12-12.
    add(uid, "Expired-Old", "2025-06-01")
    add(uid, "Active-Far", "2026-05-15", 24)
    add(uid, "Soon-Late", "2026-01-05")
    add(uid, "Active-Near", "2026-02-01")
    add(uid, "Soon-Early", "2025-12-15")
    add(uid, "Expired-Recent", "2025-12-11")

    response = client.get("/")
    assert response.status_code == 200

    parser = PurchaseLinkParser()
    parser.feed(response.get_data(as_text=True))
    parser.close()

    purchases = database.list_purchases_for_user(uid)

    ids_by_name = {
        item["name"]: item["id"]
        for item in purchases
    }

    expected_names = [
        "Soon-Early",
        "Soon-Late",
        "Active-Near",
        "Active-Far",
        "Expired-Old",
        "Expired-Recent",
    ]

    expected_ids = [
        ids_by_name[name]
        for name in expected_names
    ]

    assert parser.purchase_ids == expected_ids


def test_expiring_soon_is_highlighted_with_text(client):
    uid = client.user_id
    add(uid, "Soon-Item", "2025-12-15")          # 3 days remaining
    add(uid, "Active-Item", "2026-05-15", 24)
    html = client.get("/").get_data(as_text=True)
    assert html.count("status-expiring-soon") == 1
    assert "Expiring Soon" in html
    assert "3 days remaining" in html


# Expiry = today (2026-12-12) + offset; every purchase is 12 months long.
BOUNDARY_CASES = [
    # offset, purchase_date, badge, message
    (31, "2026-01-12", "Active", "31 days remaining"),
    (30, "2026-01-11", "Expiring Soon", "30 days remaining"),
    (1, "2025-12-13", "Expiring Soon", "1 day remaining"),
    (0, "2025-12-12", "Expiring Soon", "Expires today"),
    (-1, "2025-12-11", "Expired", None),
]


@pytest.mark.parametrize("offset, purchase_date, badge, message", BOUNDARY_CASES)
def test_dashboard_remaining_days_at_boundaries(client, offset, purchase_date, badge, message):
    add(client.user_id, "Boundary-Item", purchase_date)
    html = client.get("/").get_data(as_text=True)
    assert f"{badge}</span>" in html
    if message is None:
        # Expired: no day count at all, and never a negative number of days.
        assert "status-note" not in html
        assert "remaining" not in html
        assert "-1 day" not in html
    else:
        assert message in html


@pytest.mark.parametrize("offset, purchase_date, badge, message", BOUNDARY_CASES)
def test_item_details_remaining_days_at_boundaries(client, offset, purchase_date, badge, message):
    add(client.user_id, "Boundary-Item", purchase_date)
    item_id = database.list_purchases_for_user(client.user_id)[0]["id"]
    html = client.get(f"/items/{item_id}").get_data(as_text=True)
    assert f"{badge}</span>" in html
    if message is None:
        assert "remaining" not in html and "-1 day" not in html
    else:
        assert message in html


def test_active_item_shows_remaining_days_without_warning_highlight(client):
    add(client.user_id, "Active-Item", "2026-05-15", 24)   # expires 2028-05-15
    html = client.get("/").get_data(as_text=True)
    assert "days remaining" in html
    assert "status-note-active" in html
    assert "status-expiring-soon" not in html


def test_expired_items_never_show_negative_days(client):
    add(client.user_id, "Expired-Old", "2025-06-01")        # expired 194 days ago
    html = client.get("/").get_data(as_text=True)
    assert ">Expired</span>" in html
    assert "remaining" not in html and "-194" not in html and "days left" not in html
