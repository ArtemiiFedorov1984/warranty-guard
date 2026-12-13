"""Shared branding, navigation and feedback (SCRUM-44)."""

from html.parser import HTMLParser
from xml.etree import ElementTree

import pytest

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
