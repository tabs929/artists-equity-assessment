import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.mark.parametrize("path", ["/api/health", "/healthz"])
def test_health_returns_json_even_with_a_frontend_build(tmp_path, path):
    (tmp_path / "index.html").write_text("<h1>Camera Change Review</h1>")
    client = TestClient(create_app(tmp_path))

    response = client.get(path)

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_built_frontend_is_served_from_the_same_origin(tmp_path):
    (tmp_path / "index.html").write_text("<h1>Camera Change Review</h1>")
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "main.js").write_text("export {};")
    client = TestClient(create_app(tmp_path))

    assert "<h1>Camera Change Review</h1>" in client.get("/").text
    assert client.get("/assets/main.js").text == "export {};"
    assert client.get("/api/missing").status_code == 404


@pytest.mark.parametrize("path", ["/api/health", "/healthz"])
def test_health_works_without_frontend_build(tmp_path, path):
    client = TestClient(create_app(tmp_path / "missing-dist"))

    response = client.get(path)

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
