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


def test_science_round_trip_and_admin_edit(webapp, client):
    token = log_in(client)
    notes = "Surface water evaporates first.\n\nDry the tomatoes before roasting."
    created = client.post("/api/recipes", json=recipe_data(token, science=notes)).get_json()["recipe"]
    recipe_id = created["id"]
    path = f"/api/recipes/{recipe_id}"
    assert webapp.test_client().get(path).get_json()["recipe"]["science"] == notes
    assert client.put(path, json=recipe_data("incorrect", science="No")).status_code == 400
    assert client.put(path, json=recipe_data(token, science="x"*5001)).status_code == 422
    assert client.put(path, json=recipe_data(token, science=["Not text"])).status_code == 422
    assert client.put("/api/recipes/9999", json=recipe_data(token)).status_code == 404
    edited = client.put(path, json=recipe_data(token, science="Watch for browned edges.")).get_json()["recipe"]
    assert edited["id"] == recipe_id
    assert edited["created_at"] == created["created_at"]
    assert webapp.test_client().get("/api/recipes").get_json()["recipes"] == [edited]
    logout = client.post("/api/logout", json={"csrf": token})
    assert logout.status_code == 200
    assert client.put(path, json=recipe_data(csrf(client), science="Not allowed")).status_code == 401
    assert webapp.test_client().get(path).get_json()["recipe"]["science"] == "Watch for browned edges."


def test_science_upgrade_preserves_existing_recipes(tmp_path):
    import sqlite3
    path = str(tmp_path / "existing.sqlite3")
    with sqlite3.connect(path) as old:
        old.execute("""CREATE TABLE recipes (id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
            ingredients_json TEXT NOT NULL, steps_json TEXT NOT NULL,
            source_url TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL)""")
        old.execute("INSERT INTO recipes VALUES (1, ?, '', ?, ?, '', ?)",
                    ("Original recipe", '["Flour"]', '["Mix"]', "2026-01-01T00:00:00Z"))
    backend._init_db(path)
    backend._init_db(path)
    with backend._db_connect(path) as db:
        recipe = backend._recipe_public(db.execute("SELECT * FROM recipes").fetchone())
        assert recipe["title"] == "Original recipe"
        assert recipe["ingredients"] == ["Flour"]
        assert recipe["science"] == ""


def test_full_recipe_page_and_canonical_link_survive_title_edit(webapp, client):
    token = log_in(client)
    first = client.post("/api/recipes", json=recipe_data(
        token, science="First paragraph.\n\n<em>Literal text.</em>", author="Ben", total_minutes=45, servings=4
    )).get_json()["recipe"]
    visitor = webapp.test_client()
    page = visitor.get(first["url"])
    assert page.status_code == 200
    assert b"<dialog" not in page.data and b'id="recipe-tab"' in page.data
    assert b'id="science-tab"' in page.data and b'id="science"' in page.data
    assert b"45 min" in page.data and b"Ben" in page.data
    assert b"&lt;em&gt;Literal text.&lt;/em&gt;" in page.data
    assert visitor.get(f"/recipes/{first['id']}").location == first["url"]
    edit = client.put(f"/api/recipes/{first['id']}", json=recipe_data(token, title="New name"))
    new_url = edit.get_json()["recipe"]["url"]
    assert visitor.get(first["url"]).location == new_url
    assert visitor.get(new_url).status_code == 200
    assert visitor.get("/recipes/999").status_code == 404


def test_photo_is_normalised_public_replaceable_and_removable(client, webapp):
    import io
    from PIL import Image
    auth = log_in(client)
    photo = io.BytesIO()
    exif = Image.Exif()
    exif[270] = "private test metadata"
    Image.new("RGB", (1900, 25), "green").save(photo, format="JPEG", exif=exif)
    photo.seek(0)
    form = {"recipe": json.dumps(recipe_data(auth, photo_alt="Golden potatoes")), "photo": (photo, "food.jpg")}
    response = client.post("/api/recipes", data=form)
    assert response.status_code == 201
    r = response.get_json()["recipe"]
    assert r["photo_alt"] == "Golden potatoes"
    other = webapp.test_client()
    file = other.get(r["photo_url"])
    assert file.status_code == 200 and file.content_type == "image/jpeg"
    with Image.open(io.BytesIO(file.data)) as result:
        assert result.width == 1600 and not result.getexif()
    assert b"Golden potatoes" in other.get(r["url"]).data
    assert other.get(r["photo_url"], headers={"If-None-Match": file.headers["ETag"]}).status_code == 304
    replacement = io.BytesIO()
    Image.new("RGBA", (16, 20), color=(255, 0, 0, 100)).save(replacement, format="PNG")
    replacement.seek(0)
    route = f"/api/recipes/{r['id']}"
    edited = client.put(route, data={
        "recipe": json.dumps(recipe_data(auth, photo_alt="New photo description")),
        "photo": (replacement, "replacement.png"),
    })
    assert edited.status_code == 200
    new_photo = other.get(r["photo_url"])
    assert new_photo.status_code == 200 and new_photo.headers["ETag"] != file.headers["ETag"]
    assert client.put(route, json=recipe_data(auth, science="Notes only")).get_json()["recipe"]["photo_url"]
    assert client.put(route, json=recipe_data(auth, remove_photo=True)).status_code == 200
    assert other.get(r["photo_url"]).status_code == 404


def test_photo_validation_and_authorization(client, webapp):
    import io
    token = log_in(client)
    visitor = webapp.test_client()

    def forged(csrf_token):
        return {"recipe": json.dumps(recipe_data(csrf_token)), "photo": (io.BytesIO(b"not a photo"), "photo.png")}
    assert visitor.post("/api/recipes", data=forged(csrf(visitor))).status_code == 401
    assert client.post("/api/recipes", data=forged("bad-csrf")).status_code == 400
    assert client.post("/api/recipes", data=forged(token)).status_code == 422
    assert client.post("/api/recipes", json=recipe_data(token, total_minutes=True)).status_code == 422
    assert client.post("/api/recipes", json=recipe_data(token, servings=0)).status_code == 422
    assert visitor.get("/api/recipes").get_json() == {"recipes": []}
    assert client.get("/assets/bael.css").status_code == 200
    assert client.get("/assets/../app.py").status_code == 404


def test_import_full_page_is_private(webapp, client, monkeypatch):
    monkeypatch.setattr(backend, "_pinned_get", lambda url: (200, {"content-type": "text/html; charset=utf-8"}, jsonld_page()))
    monkeypatch.setattr(backend, "_public_ip_for", lambda host, port: "93.184.216.34")
    response = client.post("/api/import", json={"csrf": csrf(client), "url": "https://example.com/recipe"})
    assert response.status_code == 200
    path = f"/my-recipes/{response.get_json()['recipe']['id']}"
    page = client.get(path)
    assert page.status_code == 200
    assert b"A lovely loaf" in page.data and b"<dialog" not in page.data
    assert b'id="science-tab"' not in page.data
    assert page.headers["Cache-Control"] == "private, no-store"
    assert webapp.test_client().get(path).status_code == 404


def test_landing_is_separate_from_public_recipe_collection(client):
    root = client.get('/')
    assert root.status_code == 200
    assert b'Know why.' in root.data and b'id="motion-toggle"' in root.data
    assert b'href="/recipes"' in root.data and b'id="recipeGrid"' not in root.data
    assert b'Crispy roast potatoes' not in root.data
    browse = client.get('/recipes')
    assert browse.status_code == 200
    assert b'id="recipeGrid"' in browse.data and b'id="adminPanel"' in browse.data
    assert client.get("/assets/landing.css").status_code == 200
    assert client.get("/assets/landing.js").status_code == 200


def test_landing_can_feature_a_real_published_recipe_photo(client):
    import io
    from PIL import Image
    token = log_in(client)
    img = io.BytesIO()
    Image.new("RGB", (50, 40), "green").save(img, format="PNG")
    img.seek(0)
    r = client.post("/api/recipes", data={
        "recipe": json.dumps(recipe_data(token, title="Recipe from the collection")),
        "photo": (img, "example.png"),
    })
    assert r.status_code == 201
    item = r.get_json()["recipe"]
    landing = client.get('/').data
    assert item['photo_url'].encode() in landing
    assert item['url'].encode() in landing


def test_health_and_private_response_headers(client):
    healthy = client.get("/healthz")
    assert healthy.status_code == 200 and healthy.json == {"status": "ok"}
    missing = client.get("/my-recipes/123")
    assert missing.headers["Cache-Control"] == "private, no-store"
    assert missing.headers["X-Robots-Tag"] == "noindex"
    assert "default-src 'self'" in client.get("/").headers["Content-Security-Policy"]


def test_logout_revokes_server_admin_session(client, webapp):
    token = log_in(client)
    cookie = client.get_cookie(webapp.config["SESSION_COOKIE_NAME"])
    assert cookie is not None
    assert client.post("/api/logout", json={"csrf": token}).status_code == 200
    prior_session = webapp.test_client()
    prior_session.set_cookie(cookie.key, cookie.value)
    assert prior_session.get("/api/session").json["authenticated"] is False


def test_admin_session_expires(client, monkeypatch):
    now = backend._utc_now()
    monkeypatch.setattr(backend, "_utc_now", lambda: now)
    token = log_in(client)
    monkeypatch.setattr(backend, "_utc_now", lambda: now + backend.ADMIN_SESSION_TTL)
    assert client.post("/api/recipes", json=recipe_data(token)).status_code == 401


def test_backup_keeps_recipes_and_refuses_to_overwrite(client, webapp, tmp_path):
    import sqlite3
    from backup import backup
    token = log_in(client)
    assert client.post("/api/recipes", json=recipe_data(token)).status_code == 201
    destination = tmp_path / "snapshot.sqlite3"
    backup(Path(webapp.config["DATABASE"]), destination)
    with sqlite3.connect(destination) as db:
        assert db.execute("SELECT title FROM recipes").fetchone() == ("Roasted tomato soup",)
    with pytest.raises(FileExistsError):
        backup(Path(webapp.config["DATABASE"]), destination)


def test_brand_mark_loads_across_public_views(client):
    token = log_in(client)
    recipe = client.post("/api/recipes", json=recipe_data(token)).get_json()["recipe"]
    for path in ("/", "/recipes", recipe["url"], "/recipes/9999"):
        page = client.get(path)
        assert page.status_code == (404 if path.endswith("9999") else 200)
        assert b'href="/assets/bael-mark.svg"' in page.data
    landing = client.get("/")
    animation = landing.data.split(b'<svg class="heat-art"', 1)[1].split(b"</svg>", 1)[0]
    assert b"bael-mark.svg" not in animation
    assert landing.data.count(b'src="/assets/bael-mark.svg"') == 2
    logo = client.get("/assets/bael-mark.svg")
    assert logo.status_code == 200
    assert logo.mimetype == "image/svg+xml"
    assert b'fill-rule="evenodd"' in logo.data
    assert client.get("/assets/redesign.html").status_code == 404


STUDY_NOTES = ("Heat softens tomato tissue and evaporates water. "
               "Evaporation concentrates the dissolved flavour compounds in the soup.")
STUDY_PACK = {
    "quiz": [{"question": f"What happens to the tomatoes? ({i})", "choices": [
        "They soften", "They freeze", "They gain water", "They stay raw"],
        "correct": 0, "explanation": "Heat softens the tissue."} for i in range(3)],
    "cards": [{"term": f"Evaporation {i}", "answer": "Water changes to vapour."} for i in range(3)],
    "takeaways": ["Heat softens tomato tissue.", "Evaporation concentrates flavour."],
}


def test_study_admin_review_publication_and_invalidation(client, webapp, monkeypatch):
    webapp.config["VIRO_API_KEY"] = "unit-test-viro-key"
    calls = []

    def fake_viro(*args):
        calls.append(args)
        return STUDY_PACK

    monkeypatch.setattr(backend, "generate_pack", fake_viro)
    token = log_in(client)
    recipe = client.post("/api/recipes", json=recipe_data(token, science=STUDY_NOTES)).get_json()["recipe"]
    root = f"/api/recipes/{recipe['id']}/study/"
    editor = f"/admin/study/{recipe['id']}"
    assert "Generate private draft" in client.get(editor).text
    visitor = webapp.test_client()
    assert visitor.get(editor).status_code == 302
    assert visitor.post(root + "generate", json={}).status_code == 401
    assert client.post(root + "generate", json={"csrf": "wrong"}).status_code == 400
    assert client.post(root + "generate", json={"csrf": token}).status_code == 200
    assert calls == [("unit-test-viro-key", recipe["title"], STUDY_NOTES)]
    assert client.post(root + "generate", json={"csrf": token}).status_code == 429
    assert "Evaporation 0" not in visitor.get("/revision").text
    assert "Check your understanding" not in visitor.get(recipe["url"]).text
    draft = client.get(editor)
    assert draft.headers["Cache-Control"] == "no-store"
    assert "unit-test-viro-key" not in draft.text
    assert "Evaporation 0" in draft.text
    import re
    version = re.search(r'data-version="([^"]+)"', draft.text)[1]
    assert client.post(root + "publish", json={"csrf": token, "version": "old"}).status_code == 409
    assert client.post(root + "publish", json={"csrf": token, "version": version}).status_code == 200
    assert "Evaporation 0" in visitor.get("/revision").text
    assert "Check your understanding" in visitor.get(recipe["url"]).text
    webapp.config["VIRO_API_KEY"] = ""
    assert "Evaporation 0" in visitor.get("/revision").text
    assert len(calls) == 1
    assert client.put(f"/api/recipes/{recipe['id']}", json=recipe_data(token, science=STUDY_NOTES + " More notes.")).status_code == 200
    assert "Evaporation 0" not in visitor.get("/revision").text
    assert "Check your understanding" not in visitor.get(recipe["url"]).text


def test_study_requires_key_and_adequate_source(client, webapp):
    token = log_in(client)
    recipe = client.post("/api/recipes", json=recipe_data(token)).get_json()["recipe"]
    route = f"/api/recipes/{recipe['id']}/study/generate"
    webapp.config["VIRO_API_KEY"] = ""
    assert client.post(route, json={"csrf": token}).status_code == 503
    webapp.config["VIRO_API_KEY"] = "unit-test"
    assert client.post(route, json={"csrf": token}).status_code == 422


def test_viro_request_uses_clean_router_and_validates_output(monkeypatch):
    import viro_study
    sent = []

    class FakeResponse:
        def __enter__(self):
            return self
        def __exit__(self, *_):
            pass
        def read(self, size):
            return json.dumps({"choices": [{"message": {"content": json.dumps(STUDY_PACK)}}]}).encode()

    class FakeOpener:
        def open(self, req, timeout):
            sent.append((req, timeout))
            return FakeResponse()

    monkeypatch.setattr(viro_study, "build_opener", lambda *_: FakeOpener())
    assert viro_study.generate_pack("unit-test-key", "Tomato soup", STUDY_NOTES) == STUDY_PACK
    req, timeout = sent[0]
    assert req.full_url == "https://api.viro.app/v1/chat/completions"
    assert req.get_header("Authorization") == "Bearer unit-test-key"
    payload = json.loads(req.data)
    assert payload["model"] == "viro/clean"
    assert json.loads(payload["messages"][1]["content"]) == {"title": "Tomato soup", "science_notes": STUDY_NOTES}
    assert timeout <= 20
    bad = {**STUDY_PACK, "quiz": [{**q, "correct": 4} for q in STUDY_PACK["quiz"]]}
    with pytest.raises(ValueError):
        viro_study._validate(bad)
