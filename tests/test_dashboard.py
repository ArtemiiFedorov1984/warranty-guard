"""Dashboard summary, accessible purchase links and coverage (SCRUM-44)."""

from datetime import date, timedelta
from xml.etree import ElementTree

import pytest

import app as app_module
import database
from app import app
from warranty import calculate_expiration_date, get_days_remaining, get_warranty_coverage_percent


class DashboardDate(date):
    current = date(2026, 12, 12)

    @classmethod
    def today(cls):
        return cls.current


@pytest.fixture
def client(tmp_path, monkeypatch, login):
    monkeypatch.setattr(database, "DATABASE_PATH", tmp_path / "dashboard.sqlite3")
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER", str(tmp_path / "uploads"))
    monkeypatch.setitem(app.config, "TESTING", True)
    monkeypatch.setattr(app_module, "date", DashboardDate)
    database.init_db()
    with app.test_client() as client:
        client.user_id = login(client)
        yield client


def add_purchase(user_id, name, start, category="Electronics"):
    return database.create_purchase(
        {"name": name, "category": category, "purchase_date": start, "warranty_months": 12},
        user_id=user_id,
    )


def dashboard(client):
    response = client.get("/")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    # The dashboard's main fragment is self-contained and has no HTML void tags.
    start = html.index("<main")
    end = html.index("</main>") + len("</main>")
    return ElementTree.fromstring(html[start:end])


def assert_counts(page, total, active, soon, expired):
    summary = page.find("dl")
    assert len(summary) == 4
    assert summary.find(".//a") is None
    assert summary.find(".//button") is None
    values = {card.findtext("dt").strip(): int(card.findtext("dd")) for card in summary}
    assert values == {
        "Total Purchases": total,
        "Active Warranties": active,
        "Expiring Soon": soon,
        "Expired Warranties": expired,
    }
    rendered_total = values.pop("Total Purchases")
    assert rendered_total == sum(values.values()) == len(page.findall(".//article"))


def test_empty_dashboard_has_zero_counts_and_one_primary_action(client):
    page = dashboard(client)
    assert_counts(page, 0, 0, 0, 0)
    assert "No purchases yet" in "".join(page.itertext())
    assert not page.findall(".//article")
    links = page.findall(".//a[@href='/items/new']")
    assert len(links) == 1
    assert "Add Item" in "".join(links[0].itertext())
    assert links[0] in page.find("section")


def test_dashboard_counts_only_the_owners_purchases(client):
    owner = client.user_id
    other = database.create_user("other@example.com", "synthetic-hash")
    add_purchase(other, "Other user's laptop", "2026-08-01")
    add_purchase(None, "Unassigned camera", "2025-12-12")
    assert_counts(dashboard(client), 0, 0, 0, 0)

    add_purchase(owner, "Active", "2026-01-12")
    add_purchase(owner, "Thirty days", "2026-01-11")
    add_purchase(owner, "Today", "2025-12-12")
    for day in (1, 2, 3):
        add_purchase(owner, f"Old {day}", f"2025-12-{day:02}")
    page = dashboard(client)
    assert_counts(page, 6, 1, 2, 3)
    assert "Other user's laptop" not in "".join(page.itertext())
    assert "Unassigned camera" not in "".join(page.itertext())


def test_summary_refreshes_after_create_edit_and_delete(client):
    form = {
        "name": "Camera", "category": "Electronics", "warranty_months": "12",
        "purchase_date": "2026-05-01", "csrf_token": "test-csrf-token",
    }
    created = client.post("/items", data=form)
    assert created.status_code == 302
    path = created.headers["Location"]
    assert_counts(dashboard(client), 1, 1, 0, 0)
    edited = client.post(f"{path}/edit", data={**form, "purchase_date": "2025-12-13"})
    assert edited.status_code == 302
    assert_counts(dashboard(client), 1, 0, 1, 0)
    deleted = client.post(
        f"{path}/delete", data={"confirm_delete": "yes", "csrf_token": form["csrf_token"]}
    )
    assert deleted.status_code == 303
    assert_counts(dashboard(client), 0, 0, 0, 0)


def test_entire_card_is_one_link_in_warranty_priority_order(client):
    name = "Camera & <lens>"
    active = add_purchase(client.user_id, "A" * 100, "2026-03-01", "Computer Components")
    expired = add_purchase(client.user_id, "Old radio", "2025-01-01")
    soon = add_purchase(client.user_id, name, "2025-12-15")
    page = dashboard(client)
    assert len(page.findall(".//a[@href='/items/new']")) == 1
    cards = page.findall(".//article")
    assert len(cards) == 3
    for card, item_id in zip(cards, (soon, active, expired)):
        (link,) = card
        assert link.tag == "a" and link.get("href") == f"/items/{item_id}"
        assert link.get("tabindex") is None and link.get("onclick") is None
        assert not any(
            node.tag in {"a", "button", "input", "select", "textarea"}
            for node in link.findall(".//*")
        )
        assert link.find(".//h2") is not None
        assert len(link.findall(".//time")) == 2
        assert len(link.findall(".//progress")) == 1
        for attr in ("aria-labelledby", "aria-describedby"):
            for ref in link.attrib[attr].split():
                assert link.find(f".//*[@id='{ref}']") is not None

    text = " ".join("".join(cards[0].itertext()).split())
    for value in (name, "Electronics", "Purchased 15 Dec 2025", "Expires 15 Dec 2026",
                  "Expiring Soon", "3 days remaining"):
        assert value in text
    assert [t.get("datetime") for t in cards[0].findall(".//time")] == [
        "2025-12-15", "2026-12-15"
    ]
    assert "A" * 100 in "".join(cards[1].itertext())
    assert "Computer Components" in "".join(cards[1].itertext())


def test_same_warranty_changes_progress_status_and_counts_with_date(client, monkeypatch):
    add_purchase(client.user_id, "Monitor", "2025-12-12")
    end = date(2026, 12, 12)
    for days, status, counts, percent in [
        (366, "Active", (1, 0, 0), 100),
        (365, "Active", (1, 0, 0), 100),
        (100, "Active", (1, 0, 0), 10000 / 365),
        (31, "Active", (1, 0, 0), 3100 / 365),
        (30, "Expiring Soon", (0, 1, 0), 3000 / 365),
        (1, "Expiring Soon", (0, 1, 0), 100 / 365),
        (0, "Expiring Soon", (0, 1, 0), 0),
        (-1, "Expired", (0, 0, 1), 0),
    ]:
        monkeypatch.setattr(DashboardDate, "current", end - timedelta(days=days))
        page = dashboard(client)
        assert_counts(page, 1, *counts)
        card = page.find(".//article")
        assert status in "".join(card.itertext())
        assert card.find(".//time[@datetime='2026-12-12']") is not None
        progress = card.find(".//progress")
        assert progress.get("aria-label") == "Warranty coverage left for Monitor"
        assert progress.get("max") == "100"
        value = float(progress.get("value"))
        assert 0 <= value <= 100
        assert value == pytest.approx(percent)


def test_short_new_warranty_is_expiring_soon_even_at_full_coverage(client, monkeypatch):
    monkeypatch.setattr(DashboardDate, "current", date(2026, 2, 1))
    database.create_purchase(
        {"name": "Charger", "category": "Electronics",
         "purchase_date": "2026-02-01", "warranty_months": 1},
        user_id=client.user_id,
    )
    page = dashboard(client)
    assert_counts(page, 1, 0, 1, 0)
    progress = page.find(".//progress")
    assert float(progress.get("value")) == 100
    assert "progress-expiring-soon" in progress.get("class").split()
    assert "28 days remaining" in "".join(page.find(".//article").itertext())


@pytest.mark.parametrize("duration", [0, -1])
def test_non_positive_intervals_have_no_coverage(duration):
    start = date(2026, 5, 1)
    assert get_warranty_coverage_percent(start, start + timedelta(days=duration), 5) == 0


def test_coverage_uses_actual_days_in_a_leap_month():
    start = date(2024, 1, 31)
    end = calculate_expiration_date(start, 1)
    days = get_days_remaining(end, date(2024, 2, 19))
    assert get_warranty_coverage_percent(start, end, days) == pytest.approx(1000 / 29)
