
import database
from app import app


def test_health_endpoint():
    client = app.test_client()
    response = client.get("/health")

    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_dashboard_empty_state(tmp_path, monkeypatch, login):
    # Use a fresh temporary database for this test.
    monkeypatch.setattr(
        database,
        "DATABASE_PATH",
        tmp_path / "empty_test.sqlite3"
    )
    database.init_db()

    client = app.test_client()
    login(client)  # the dashboard requires a signed-in user (SCRUM-14)
    response = client.get("/")

    assert response.status_code == 200
    assert b"Warranty Guard" in response.data
    assert b"No purchases yet" in response.data
