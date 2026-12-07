import json
import os
import sys
from pathlib import Path

# Importing app.py intentionally requires a configured secret. Keep its WSGI app
# isolated from the real database while tests build their own temporary apps.
os.environ["BAEL_SECRET_KEY"] = "test-only-secret-with-32-characters-minimum"
os.environ["BAEL_DATABASE"] = str(Path("/tmp") / f"bael-module-import-test-{os.getpid()}.sqlite3")
os.environ["BAEL_TRUSTED_PROXY_HOPS"] = "0"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app as backend
import pytest


@pytest.fixture
def webapp(tmp_path):
    return backend.create_app({
        "TESTING": True,
        "SECRET_KEY": "test-secret-with-more-than-32-characters",
        "DATABASE": str(tmp_path / "recipes.sqlite3"),
        "STATIC_DIR": str(Path(__file__).resolve().parents[1] / "static"),
        "ADMIN_PASSWORD": "correct horse battery staple",
        "ADMIN_PASSWORD_HASH": None,
        "SESSION_COOKIE_SECURE": False,
    })


@pytest.fixture
def client(webapp):
    return webapp.test_client()


def csrf(client):
    response = client.get("/api/session")
    assert response.status_code == 200
    return response.get_json()["csrf"]


def log_in(client):
    token = csrf(client)
    response = client.post("/api/login", json={"password": "correct horse battery staple", "csrf": token})
    assert response.status_code == 200
    return response.get_json()["csrf"]


def recipe_data(csrf_token, **overrides):
    data = {
        "title": "Roasted tomato soup",
        "description": "A simple soup.",
        "ingredients": ["4 tomatoes", "1 tbsp oil"],
        "steps": ["Roast the tomatoes.", "Blend until smooth."],
        "source_url": "https://example.org/soup",
        "csrf": csrf_token,
    }
    data.update(overrides)
    return data


def jsonld_page():
    payload = {
        "@context": "https://schema.org",
        "@type": "Recipe",
        "name": "A lovely loaf",
        "description": "Soft and warm",
        "recipeIngredient": ["300g flour", "200ml water"],
        "recipeInstructions": [
            {"@type": "HowToStep", "text": "Mix the ingredients."},
            {"@type": "HowToStep", "text": "Bake until golden."},
        ],
    }
    return ("<html><head><script type='application/ld+json'>" + json.dumps(payload) +
            "</script></head><body>Not rendered source</body></html>").encode()


def test_root_and_public_recipes(client):
    page = client.get("/")
    assert page.status_code == 200
    assert b"Bael" in page.data
    assert client.get("/api/recipes").get_json() == {"recipes": []}
    assert client.get("/api/recipes/12").status_code == 404


def test_csrf_required_and_admin_publish_persists(webapp, client):
    bad = client.post("/api/recipes", json=recipe_data("not-the-token"))
    assert bad.status_code == 400
    token = log_in(client)
    response = client.post("/api/recipes", json=recipe_data(token))
    assert response.status_code == 201
    created = response.get_json()["recipe"]
    assert created["title"] == "Roasted tomato soup"
    assert created["created_at"].endswith("Z")
    assert client.get("/api/recipes").get_json()["recipes"] == [created]
    assert client.get(f"/api/recipes/{created['id']}").get_json()["recipe"] == created

    # A second app against the same file sees the published recipe.
    second = backend.create_app({
        "TESTING": True, "SECRET_KEY": "a-separate-test-secret-long-enough-to-use",
        "DATABASE": webapp.config["DATABASE"], "ADMIN_PASSWORD": "pw",
        "SESSION_COOKIE_SECURE": False,
    }).test_client()
    assert second.get("/api/recipes").get_json()["recipes"][0]["id"] == created["id"]


def test_admin_delete_and_auth_required(client):
    token = csrf(client)
    denied = client.post("/api/recipes", json=recipe_data(token))
    assert denied.status_code == 401
    token = log_in(client)
    created = client.post("/api/recipes", json=recipe_data(token)).get_json()["recipe"]
    token = csrf(client)
    deleted = client.delete(f"/api/recipes/{created['id']}", json={"csrf": token})
    assert deleted.status_code == 200
    assert deleted.get_json() == {"deleted": True, "id": created["id"]}
    assert client.get("/api/recipes").get_json()["recipes"] == []
    assert client.delete("/api/recipes/9999", json={"csrf": token}).status_code == 404


def test_login_logout_rotate_csrf_and_throttle(webapp, client):
    token = csrf(client)
    assert client.post("/api/login", json={"password": "wrong", "csrf": token}).status_code == 401
    # A bad password does not invalidate the current CSRF token.
    good = client.post("/api/login", json={"password": "correct horse battery staple", "csrf": token})
    assert good.status_code == 200
    auth_token = good.get_json()["csrf"]
    assert auth_token != token
    assert client.get("/api/session").get_json()["authenticated"] is True
    assert client.post("/api/logout", json={"csrf": token}).status_code == 400
    logout = client.post("/api/logout", json={"csrf": auth_token})
    assert logout.status_code == 200
    assert logout.get_json()["authenticated"] is False


def test_login_throttle_uses_configured_proxy_client_address(tmp_path):
    webapp = backend.create_app({
        "TESTING": True,
        "SECRET_KEY": "proxy-test-secret-with-more-than-32-characters",
        "DATABASE": str(tmp_path / "proxy.sqlite3"),
        "ADMIN_PASSWORD": "correct horse battery staple",
        "TRUSTED_PROXY_HOPS": 1,
        "SESSION_COOKIE_SECURE": False,
    })
    client = webapp.test_client()
    headers_a = {"X-Forwarded-For": "198.51.100.10"}
    headers_b = {"X-Forwarded-For": "203.0.113.20"}
    token = client.get("/api/session", headers=headers_a).get_json()["csrf"]
    for _ in range(5):
        response = client.post("/api/login", json={"password": "wrong", "csrf": token}, headers=headers_a)
        assert response.status_code == 401
    assert client.post("/api/login", json={"password": "wrong", "csrf": token}, headers=headers_a).status_code == 429
    # A separate client IP behind the same reverse proxy retains its own budget.
    assert client.post("/api/login", json={"password": "wrong", "csrf": token}, headers=headers_b).status_code == 401


def test_invalid_trusted_proxy_hops_fail_closed(tmp_path):
    with pytest.raises(RuntimeError, match="TRUSTED_PROXY_HOPS"):
        backend.create_app({
            "SECRET_KEY": "proxy-test-secret-with-more-than-32-characters",
            "DATABASE": str(tmp_path / "bad-proxy.sqlite3"),
            "TRUSTED_PROXY_HOPS": 6,
        })


def test_secure_cookie_defaults(tmp_path):
    app = backend.create_app({
        "TESTING": True, "SECRET_KEY": "secure-test-secret-has-at-least-32-bytes",
        "DATABASE": str(tmp_path / "secure.sqlite3"),
    })
    response = app.test_client().get("/api/session")
    cookie = response.headers["Set-Cookie"]
    assert "HttpOnly" in cookie
    assert "Secure" in cookie
    assert "SameSite=Lax" in cookie


def test_import_is_private_to_session_and_not_public(client, monkeypatch):
    monkeypatch.setattr(backend, "_pinned_get", lambda url: (200, {"content-type": "text/html; charset=utf-8"}, jsonld_page()))
    token = csrf(client)
    missing_csrf = client.post("/api/import", json={"url": "https://recipes.example.org/loaf"})
    assert missing_csrf.status_code == 400
    response = client.post("/api/import", json={"url": "https://recipes.example.org/loaf", "csrf": token})
    assert response.status_code == 200
    recipe = response.get_json()["recipe"]
    assert recipe["title"] == "A lovely loaf"
    assert recipe["ingredients"] == ["300g flour", "200ml water"]
    assert recipe["steps"] == ["Mix the ingredients.", "Bake until golden."]
    assert client.get("/api/imports").get_json()["recipes"] == [recipe]
    assert client.get("/api/recipes").get_json()["recipes"] == []
    other = client.application.test_client()
    assert other.get("/api/imports").get_json()["recipes"] == []


def test_import_rejects_private_targets_and_revalidates_redirect(webapp, monkeypatch):
    for unsafe in ("http://127.0.0.1/", "http://10.0.0.2/", "http://[::1]/", "http://localhost/", "https://recipes.example.org:0/", "file:///etc/passwd"):
        isolated = webapp.test_client()
        token = csrf(isolated)
        response = isolated.post("/api/import", json={"url": unsafe, "csrf": token})
        assert response.status_code == 422, unsafe
        assert "error" in response.get_json()

    client = webapp.test_client()
    token = csrf(client)
    calls = []
    def redirect_to_private(url):
        calls.append(url)
        if "127.0.0.1" in url:
            raise ValueError("That website resolves to a private or otherwise restricted network.")
        return 302, {"location": "https://127.0.0.1/private"}, b""
    monkeypatch.setattr(backend, "_pinned_get", redirect_to_private)
    response = client.post("/api/import", json={"url": "https://recipes.example.org/redirect", "csrf": token})
    assert response.status_code == 422
    assert calls == ["https://recipes.example.org/redirect", "https://127.0.0.1/private"]
    assert "restricted" in response.get_json()["error"]
    with pytest.raises(ValueError, match="restricted"):
        backend._public_ip_for("127.0.0.1", 443)


def test_import_non_recipe_and_malformed_inputs_fail_without_success(client, monkeypatch):
    token = csrf(client)
    monkeypatch.setattr(backend, "_pinned_get", lambda url: (200, {"content-type": "text/html"}, b"<html><body>No schema.</body></html>"))
    response = client.post("/api/import", json={"url": "https://recipes.example.org/no-jsonld", "csrf": token})
    assert response.status_code == 422
    assert "No complete Recipe JSON-LD" in response.get_json()["error"]
    assert client.get("/api/imports").get_json()["recipes"] == []
    bad_json = client.post("/api/import", data="not-json", content_type="application/json")
    assert bad_json.status_code == 400


def test_deeply_nested_jsonld_fails_as_invalid_page():
    deeply_nested = "<script type='application/ld+json'>" + ("[" * 1200) + "0" + ("]" * 1200) + "</script>"
    with pytest.raises(ValueError, match="No complete Recipe JSON-LD"):
        backend._extract_recipe("https://example.org/", deeply_nested.encode(), "text/html")


def test_published_recipe_validation_and_csrf_on_delete(client):
    token = log_in(client)
    for changes in (
        {"ingredients": []},
        {"title": "x" * 101},
        {"ingredients": ["x" * 301]},
        {"source_url": "http://example.org:8080/recipe"},
    ):
        invalid = client.post("/api/recipes", json=recipe_data(token, **changes))
        assert invalid.status_code == 422
        assert "error" in invalid.get_json()
    published = client.post("/api/recipes", json=recipe_data(token)).get_json()["recipe"]
    assert client.delete(f"/api/recipes/{published['id']}", json={}).status_code == 400


def test_missing_secret_fails_closed(monkeypatch):
    monkeypatch.delenv("BAEL_SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError, match="BAEL_SECRET_KEY"):
        backend.create_app({"DATABASE": "/tmp/bael-no-secret.sqlite3"})


def test_logout_prevents_publishing(client):
    token = log_in(client)
    response = client.post("/api/logout", json={"csrf": token})
    assert response.status_code == 200
    new_token = csrf(client)
    response = client.post("/api/recipes", json=recipe_data(new_token))
    assert response.status_code in (401, 403)
    assert client.get("/api/recipes").get_json() == {"recipes": []}
