"""Shared branding, navigation and feedback (SCRUM-44)."""

from datetime import date, timedelta
from html.parser import HTMLParser
from io import BytesIO
from xml.etree import ElementTree

import pytest

import app as app_module
import database
from app import app


class LayoutParser(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags = []
        self.feed(html)
        self.close()

    def find(self, tag_name, **attributes):
        return [
            attrs for tag, attrs in self.tags
            if tag == tag_name and attributes.items() <= attrs.items()
        ]

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DATABASE_PATH", tmp_path / "layout.sqlite3")
    monkeypatch.setitem(app.config, "UPLOAD_FOLDER", str(tmp_path / "uploads"))
    database.init_db()
    with app.test_client() as client:
        yield client


def test_public_brand_assets_and_skip_link(client):
    page = LayoutParser(client.get("/login").get_data(as_text=True))
    assert page.find("a", href="#main-content")
    assert page.find("main", id="main-content", tabindex="-1")
    assert page.find("img", src="/static/images/logo.svg", alt="")
    assert page.find("link", rel="icon", href="/static/images/favicon.svg")

    for name in ("logo", "favicon"):
        with client.get(f"/static/images/{name}.svg") as asset:
            assert asset.status_code == 200
            assert asset.mimetype == "image/svg+xml"
            root = ElementTree.fromstring(asset.data)
            assert root.tag == "{http://www.w3.org/2000/svg}svg"
            assert root.get("viewBox")


@pytest.mark.parametrize("path", ["/login", "/register"])
def test_guest_navigation(client, path):
    page = LayoutParser(client.get(path).get_data(as_text=True))
    assert page.find("a", href="/login")
    assert page.find("a", href="/register")
    assert page.find("a", href=path, **{"aria-current": "page"})
    assert not page.find("a", href="/items/new")
    assert not page.find("form", action="/logout")


@pytest.mark.parametrize("path", ["/", "/items/new"])
def test_member_header_keeps_actions_and_csrf(client, login, path):
    email = "a" * 64 + "@example.com"
    login(client, email=email)
    html = client.get(path).get_data(as_text=True)
    header = html[html.index("<header"):html.index("</header>")]
    page = LayoutParser(header)
    assert email in header
    assert "My Purchases" in header
    assert page.find("a", href="/")
    assert not page.find("a", href="/items/new")
    if path == "/":
        assert page.find("a", href="/", **{"aria-current": "page"})
        assert len(LayoutParser(html).find("a", href="/items/new")) == 1
    else:
        assert not page.find("a", **{"aria-current": "page"})
        assert LayoutParser(html).find("form", action="/items", method="POST")
    assert not page.find("a", href="/register")
    assert page.find("form", action="/logout", method="POST")
    with client.session_transaction() as session:
        assert page.find(
            "input", type="hidden", name="csrf_token", value=session["_csrf_token"]
        )


@pytest.mark.parametrize("category,role", [("success", "status"), ("error", "alert")])
def test_flash_is_escaped_and_shown_once(client, category, role):
    with client.session_transaction() as session:
        session["_flashes"] = [(category, "Notice <example>")]
    html = client.get("/login").get_data(as_text=True)
    assert LayoutParser(html).find("div", role=role)
    assert "Notice &lt;example&gt;" in html
    assert "Notice" not in client.get("/login").get_data(as_text=True)


def main_content(response):
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    return html[html.index("<main"):html.index("</main>")]


@pytest.fixture
def item_path(client, login):
    owner = login(client)
    item_id = database.create_purchase(
        {
            "name": "Camera & Lens", "category": "Electronics", "price": 0,
            "purchase_date": "2024-01-31", "warranty_months": 1,
        },
        user_id=owner,
    )
    return f"/items/{item_id}"


@pytest.mark.parametrize("path", ["/login", "/register", "/", "/items/new"])
def test_shared_back_to_top_control(client, login, path):
    if path in ("/", "/items/new"):
        login(client)
    response = client.get(path)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    page = LayoutParser(html)
    (button,) = page.find("button", id="back-to-top")
    assert button["type"] == "button"
    assert button["aria-label"] == "Back to top"
    assert "hidden" in button and "disabled" not in button and "tabindex" not in button
    assert page.find("a", href="/", **{"class": "brand"})

    start = html.index("<button", html.index("</footer>"))
    end = html.index("</button>", start)
    control = LayoutParser(html[start:end])
    assert control.find("button") == [button]
    assert control.find("svg", **{"aria-hidden": "true"})
    assert LayoutParser(html[end:]).find("script", src="/static/js/main.js")


def test_item_id_is_kept_in_destinations_but_not_displayed(client, item_path):
    dashboard = LayoutParser(main_content(client.get("/")))
    (card,) = dashboard.find("a", href=item_path)
    html = main_content(client.get(card["href"]))
    assert "Item ID" not in html
    item_id = item_path.rsplit("/", 1)[-1]
    assert f"#{item_id}" not in html
    page = LayoutParser(html)
    assert page.find("a", href=f"{item_path}/edit")
    assert page.find("form", action=f"{item_path}/documents", method="post")
    assert page.find("form", action=f"{item_path}/delete", method="POST")


def test_details_hierarchy_links_and_explicit_deletion(client, item_path):
    html = main_content(client.get(item_path))
    order = [
        "Back to Purchases", "Camera &amp; Lens", "Electronics", "Edit Item",
        "Warranty Overview", "Purchase Information", "Documents", "Move to Recycle Bin",
    ]
    positions = [html.index(text) for text in order]
    assert positions == sorted(positions)
    page = LayoutParser(html)
    assert page.find("a", href="/")
    assert page.find("a", href=f"{item_path}/edit")
    assert '<time datetime="2024-01-31">31 Jan 2024</time>' in html
    assert '<time datetime="2024-02-29">29 Feb 2024</time>' in html
    assert "<dd>1 month</dd>" in html and "<dd>0</dd>" in html
    assert "<dt>Brand</dt>" not in html and "<dt>Retailer</dt>" not in html

    deletion = LayoutParser(html[html.index("<details"):html.index("</details>")])
    assert "open" not in deletion.find("details")[0]
    assert deletion.find("summary")
    assert deletion.find("form", action=f"{item_path}/delete", method="POST")
    assert deletion.find("input", name="csrf_token", value="test-csrf-token")
    (checkbox,) = deletion.find("input", type="checkbox", name="confirm_delete", value="yes")
    assert "required" in checkbox and "checked" not in checkbox
    assert deletion.find("button", type="submit")


@pytest.mark.parametrize("days", [30, 14, 1, 0, -1])
def test_details_progress_matches_dashboard_across_leap_day(client, item_path, monkeypatch, days):
    class FixedDate(date):
        @classmethod
        def today(cls):
            return date(2024, 2, 29) - timedelta(days=days)

    monkeypatch.setattr(app_module, "date", FixedDate)
    dashboard = LayoutParser(main_content(client.get("/")))
    details = LayoutParser(main_content(client.get(item_path)))
    (progress,) = details.find("progress")
    assert dashboard.find("progress") == [progress]
    assert progress["aria-label"] == "Warranty coverage left for Camera & Lens"
    assert progress["max"] == "100"
    assert float(progress["value"]) == pytest.approx(100 * min(29, max(0, days)) / 29)


def test_upload_error_keeps_owner_context_and_protects_foreign_item(client, item_path, login):
    upload_path = f"{item_path}/documents"
    html = main_content(client.get(item_path))
    before = LayoutParser(html)
    assert "No documents attached yet." in html
    assert before.find("form", action=upload_path, method="post", enctype="multipart/form-data")
    assert before.find("label", **{"for": "document"})
    assert before.find("input", name="document", type="file", **{"aria-describedby": "document-help"})

    def upload_invalid_file():
        return client.post(upload_path, data={
            "csrf_token": "test-csrf-token",
            "document": (BytesIO(b"synthetic"), "unsupported.txt"),
        })

    rejected = upload_invalid_file()
    assert rejected.status_code == 415
    after = LayoutParser(rejected.get_data(as_text=True))
    assert after.find("progress") == before.find("progress")
    assert after.find("div", role="alert", id="upload-error")
    assert after.find("input", name="document", **{
        "aria-describedby": "document-help upload-error", "aria-invalid": "true"
    })
    assert client.get(upload_path).get_json()["documents"] == []

    login(client, email="other@example.com")
    for response in (client.get(item_path), client.get(f"{upload_path}?format=html"), upload_invalid_file()):
        assert response.status_code == 404
        assert b"Camera" not in response.data
        assert b"Warranty Overview" not in response.data


@pytest.mark.parametrize("editing", [False, True])
def test_purchase_form_fields_and_redisplay(client, item_path, editing):
    path = f"{item_path}/edit" if editing else "/items/new"
    destination = path if editing else "/items"
    page = LayoutParser(main_content(client.get(path)))
    assert page.find("form", action=destination, method="POST")
    assert page.find("a", href=item_path if editing else "/")
    assert page.find("input", name="csrf_token", value="test-csrf-token")
    assert len(page.find("legend")) == 2
    for name in ("name", "category", "brand", "model", "purchase_date",
                 "warranty_months", "retailer", "price"):
        assert page.find("label", **{"for": name})
        tag = "select" if name == "category" else "input"
        (field,) = page.find(tag, name=name, id=name)
        required = name in {"name", "category", "purchase_date", "warranty_months"}
        assert ("required" in field) == required
    assert page.find("input", type="date", value="2024-01-31" if editing else "")
    assert page.find("input", type="number", name="price", min="0", step="0.01")
    assert page.find("input", type="number", name="warranty_months", min="1", step="1")

    response = client.post(destination, data={
        "csrf_token": "test-csrf-token", "name": "New & Improved", "category": "Other",
        "purchase_date": "2026-12-14", "warranty_months": "0",
    })
    assert response.status_code == 400
    failed = LayoutParser(response.get_data(as_text=True))
    assert failed.find("form", action=destination, **{"aria-describedby": "purchase-error"})
    assert failed.find("div", role="alert", id="purchase-error")
    assert failed.find("input", name="name", value="New & Improved")
    assert failed.find("input", name="purchase_date", value="2026-12-14")
    assert failed.find("input", name="warranty_months", value="0")


@pytest.mark.parametrize("path", ["/login", "/register", "/register/success"])
def test_account_panel_navigation_and_autofill(client, path):
    page = LayoutParser(main_content(client.get(path)))
    assert page.find("img", src="/static/images/logo.svg", alt="")
    assert len(page.find("h1")) == 1
    assert page.find("a", href="/register" if path == "/login" else "/login")
    if path == "/register/success":
        assert page.find("p", role="status")
        assert not page.find("form")
    else:
        assert page.find("form", action=path, method="POST")
        assert page.find("input", type="hidden", name="csrf_token")
        passwords = page.find("input", type="password")
        assert len(passwords) == (1 if path == "/login" else 2)
        for field in passwords:
            assert field["autocomplete"] == ("current-password" if path == "/login" else "new-password")
            assert "value" not in field and "required" in field


@pytest.mark.parametrize("signed_in", [False, True])
def test_rejected_request_preserves_status_and_return_destination(client, login, signed_in):
    if signed_in:
        login(client)
    response = client.post("/items", data={"csrf_token": "invalid"})
    assert response.status_code == 400
    html = response.get_data(as_text=True)
    page = LayoutParser(html[html.index("<main"):html.index("</main>")])
    assert page.find("h1") and page.find("div", role="alert")
    assert page.find("a", href="/" if signed_in else "/login")
    assert "Your form session expired." in html
