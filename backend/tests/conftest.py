import os
import tempfile

os.environ.setdefault("APP_SECRET", "test-only-secret-that-is-more-than-32-characters")
os.environ.setdefault("COOKIE_SECURE", "false")
os.environ.setdefault("APP_ORIGINS", "http://testserver")

import pytest
from fastapi.testclient import TestClient

from app.database import init_db
from app.main import app


@pytest.fixture
def client(monkeypatch):
    with tempfile.TemporaryDirectory() as directory:
        monkeypatch.setenv("DATABASE_PATH", os.path.join(directory, "test.sqlite3"))
        monkeypatch.setenv("APP_SECRET", "test-only-secret-that-is-more-than-32-characters")
        monkeypatch.setenv("COOKIE_SECURE", "false")
        monkeypatch.setenv("APP_ORIGINS", "http://testserver")
        monkeypatch.setenv("MAVLINK_CONNECTION_URI", "")
        monkeypatch.setenv("VIDEO_WHEP_URL", "https://stream.example.com")
        monkeypatch.setenv("MEDIAMTX_HEALTH_URL", "")
        with TestClient(app) as test_client:
            yield test_client


def create_account(client, username="admin", password="correct-horse-battery-staple", role="admin"):
    from app.main import _create_admin_user

    _create_admin_user(username, password, role)
    return client.post("/api/auth/login", json={"username": username, "password": password})


@pytest.fixture
def admin_client(client):
    response = create_account(client)
    assert response.status_code == 200
    client.headers.update({"X-CSRF-Token": response.json()["csrf_token"]})
    return client
