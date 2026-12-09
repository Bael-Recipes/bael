"""Bael recipe website backend. See README.md for deployment configuration."""
from __future__ import annotations

import hashlib
import hmac
import datetime
import html
import http.client
import ipaddress
import io
import json
import os
import re
import secrets
import socket
import sqlite3
import ssl
import time
import unicodedata
from datetime import timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

from flask import Flask, abort, jsonify, redirect, render_template, request, send_file, send_from_directory, session
from PIL import Image, ImageOps, UnidentifiedImageError
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash

from viro_study import StudyError, generate_pack, source_digest

BASE_DIR = Path(__file__).resolve().parent
MAX_REQUEST_BYTES = 32 * 1024
MAX_PHOTO_BYTES = 5 * 1024 * 1024
MAX_PHOTO_PIXELS = 30_000_000
MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_URL_LENGTH = 2048
MAX_REDIRECTS = 4
SESSION_IMPORT_LIMIT = 50
IMPORT_RATE_LIMIT = 5
IMPORT_RATE_WINDOW = 10 * 60
SESSION_IMPORT_TTL = 7 * 24 * 60 * 60
ADMIN_SESSION_TTL = 12 * 60 * 60
MAX_TEXT = 300


def _utc_now() -> int:
    return int(time.time())


class _ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


def _db_connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, timeout=8, factory=_ClosingConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _init_db(db_path: str) -> None:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with _db_connect(db_path) as db:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS recipes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                ingredients_json TEXT NOT NULL,
                steps_json TEXT NOT NULL,
                source_url TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                science TEXT NOT NULL DEFAULT '',
                author TEXT NOT NULL DEFAULT '',
                total_minutes INTEGER,
                servings INTEGER
            );
            CREATE TABLE IF NOT EXISTS study_packs (
                recipe_id INTEGER NOT NULL REFERENCES recipes(id) ON DELETE CASCADE,
                state TEXT NOT NULL CHECK(state IN ('draft','published')),
                source_digest TEXT NOT NULL,
                version TEXT NOT NULL,
                payload TEXT NOT NULL,
                PRIMARY KEY(recipe_id, state)
            );
            CREATE TABLE IF NOT EXISTS study_generation_attempts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS recipe_photos (
                recipe_id INTEGER PRIMARY KEY REFERENCES recipes(id) ON DELETE CASCADE,
                jpeg BLOB NOT NULL,
                alt TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS session_imports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                recipe_json TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS session_imports_session_created
                ON session_imports(session_id, created_at);
            CREATE TABLE IF NOT EXISTS import_attempts (
                session_id TEXT PRIMARY KEY,
                window_start INTEGER NOT NULL,
                count INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS admin_sessions (
                token_digest TEXT PRIMARY KEY,
                browser_id TEXT NOT NULL,
                expires_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS admin_sessions_expiry ON admin_sessions(expires_at);
            CREATE INDEX IF NOT EXISTS admin_sessions_browser ON admin_sessions(browser_id);
            CREATE TABLE IF NOT EXISTS login_attempts (
                remote_key TEXT PRIMARY KEY,
                window_start INTEGER NOT NULL,
                count INTEGER NOT NULL
            );
        """)
        db.execute("BEGIN IMMEDIATE")
        columns = {row["name"] for row in db.execute("PRAGMA table_info(recipes)")}
        for column, definition in (
            ("science", "TEXT NOT NULL DEFAULT ''"), ("author", "TEXT NOT NULL DEFAULT ''"),
            ("total_minutes", "INTEGER"), ("servings", "INTEGER")
        ):
            if column not in columns:
                db.execute(f"ALTER TABLE recipes ADD COLUMN {column} {definition}")


def _public_ip_for(host: str, port: int) -> str:
    """Resolve once and only connect to a pinned globally-routable address."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise ValueError("That website could not be resolved safely.") from exc
    addresses: list[str] = []
    for info in infos:
        raw = info[4][0].split("%", 1)[0]
        try:
            address = ipaddress.ip_address(raw)
        except ValueError:
            raise ValueError("That website resolved to an invalid address.")
        if not address.is_global:
            raise ValueError("That website resolves to a private or otherwise restricted network.")
        if raw not in addresses:
            addresses.append(raw)
    if not addresses:
        raise ValueError("That website has no usable public address.")
    return addresses[0]


def _validated_source_url(value: object) -> tuple[str, str, int, str]:
    if not isinstance(value, str) or not value or len(value) > MAX_URL_LENGTH:
        raise ValueError("Enter a valid recipe page URL (up to 2,048 characters).")
    if any(ord(char) < 0x20 or ord(char) == 0x7f for char in value):
        raise ValueError("Recipe URLs must not contain control characters.")
    try:
        parts = urlsplit(value.strip())
        scheme = parts.scheme.lower()
        host = parts.hostname
        port = parts.port
    except ValueError as exc:
        raise ValueError("Enter a valid recipe page URL.") from exc
    if scheme not in ("http", "https") or not host:
        raise ValueError("Recipe URLs must use http or https and include a host.")
    if parts.username is not None or parts.password is not None:
        raise ValueError("Recipe URLs must not contain a username or password.")
    try:
        host = host.rstrip(".").encode("idna").decode("ascii").lower()
    except (UnicodeError, AttributeError) as exc:
        raise ValueError("That website hostname is not valid.") from exc
    if not host or host in {"localhost", "localhost.localdomain"} or host.endswith((".localhost", ".local", ".internal", ".test")):
        raise ValueError("Local and internal websites cannot be imported.")
    port = port if port is not None else (443 if scheme == "https" else 80)
    if port not in (80, 443) or (scheme == "https" and port != 443) or (scheme == "http" and port != 80):
        raise ValueError("Only standard web ports (80 and 443) are supported.")
    # Reject IPv6 zone identifiers and malformed authorities; URL hostname strips brackets.
    if "%" in host:
        raise ValueError("That website hostname is not valid.")
    path = parts.path or "/"
    target = urlunsplit(("", "", path, parts.query, ""))
    netloc = f"[{host}]" if ":" in host else host
    canonical = urlunsplit((scheme, netloc, path, parts.query, ""))
    return canonical, host, port, target


def _pinned_get(url: str, timeout: float = 8.0) -> tuple[int, dict[str, str], bytes]:
    canonical, host, port, target = _validated_source_url(url)
    pinned_ip = _public_ip_for(host, port)
    raw_sock = None
    conn = None
    try:
        raw_sock = socket.create_connection((pinned_ip, port), timeout=timeout)
        raw_sock.settimeout(timeout)
        if canonical.startswith("https:"):
            # The socket connects to the pinned IP, but TLS SNI and certificate checks use host.
            context = ssl.create_default_context()
            secure_sock = context.wrap_socket(raw_sock, server_hostname=host)
            raw_sock = None
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
            conn.sock = secure_sock
        else:
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
            conn.sock = raw_sock
            raw_sock = None
        conn.request("GET", target, headers={
            "Host": f"[{host}]" if ":" in host else (f"{host}:{port}" if port not in (80, 443) else host),
            "User-Agent": "BaelRecipeImporter/1.0 (+recipe JSON-LD)",
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1",
            "Accept-Encoding": "identity",
            "Connection": "close",
        })
        response = conn.getresponse()
        headers = {k.lower(): v for k, v in response.getheaders()}
        length = headers.get("content-length")
        if length:
            try:
                if int(length) > MAX_SOURCE_BYTES:
                    raise ValueError("The recipe page is too large to import (maximum 2 MB).")
            except ValueError as exc:
                if "too large" in str(exc):
                    raise
                raise ValueError("The recipe page returned an invalid content length.") from exc
        if headers.get("content-encoding", "identity").lower() not in ("", "identity"):
            raise ValueError("The recipe page used an unsupported compressed response.")
        body = response.read(MAX_SOURCE_BYTES + 1)
        if len(body) > MAX_SOURCE_BYTES:
            raise ValueError("The recipe page is too large to import (maximum 2 MB).")
        return response.status, headers, body
    except (OSError, ssl.SSLError, http.client.HTTPException, TimeoutError) as exc:
        raise ValueError("Bael could not safely retrieve that recipe page. Check the link and try again.") from exc
    finally:
        if conn is not None:
            conn.close()
        if raw_sock is not None:
            raw_sock.close()


class _JSONLDParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_jsonld = False
        self.parts: list[str] = []
        self.documents: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "script":
            attrs = {k.lower(): (v or "") for k, v in attrs}
            self.in_jsonld = "ld+json" in attrs.get("type", "").lower()
            if self.in_jsonld:
                self.parts = []

    def handle_data(self, data):
        if self.in_jsonld:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "script" and self.in_jsonld:
            self.documents.append("".join(self.parts))
            self.parts = []
            self.in_jsonld = False


def _plain(value: object, limit: int = MAX_TEXT) -> str:
    if not isinstance(value, str):
        return ""
    value = html.unescape(re.sub(r"<[^>]*>", " ", value))
    value = re.sub(r"\s+", " ", value).strip()
    return value[:limit]


def _is_recipe_type(value: object) -> bool:
    types = value if isinstance(value, list) else [value]
    return any(isinstance(t, str) and t.rsplit("/", 1)[-1].rsplit(":", 1)[-1].lower() == "recipe" for t in types)


def _instruction_text(value: object) -> list[str]:
    result: list[str] = []
    if isinstance(value, str):
        text = _plain(value)
        if text:
            result.append(text)
    elif isinstance(value, list):
        for item in value:
            result.extend(_instruction_text(item))
            if len(result) >= 50:
                break
    elif isinstance(value, dict):
        if _is_recipe_type(value.get("@type")) and value.get("recipeInstructions") is not None:
            result.extend(_instruction_text(value["recipeInstructions"]))
        elif value.get("text") is not None:
            result.extend(_instruction_text(value["text"]))
        elif value.get("itemListElement") is not None:
            result.extend(_instruction_text(value["itemListElement"]))
        elif value.get("name") is not None:
            result.extend(_instruction_text(value["name"]))
    return result[:50]


def _recipe_objects(value: object):
    if isinstance(value, list):
        for item in value:
            yield from _recipe_objects(item)
    elif isinstance(value, dict):
        if _is_recipe_type(value.get("@type")):
            yield value
        if "@graph" in value:
            yield from _recipe_objects(value["@graph"])
        if "mainEntity" in value:
            yield from _recipe_objects(value["mainEntity"])


def _extract_recipe(source_url: str, body: bytes, content_type: str) -> dict:
    if content_type and not any(t in content_type.lower() for t in ("text/html", "application/xhtml+xml", "text/plain")):
        raise ValueError("That link did not return an HTML recipe page.")
    try:
        text = body.decode("utf-8-sig", errors="replace")
    except Exception as exc:
        raise ValueError("The recipe page could not be read as text.") from exc
    parser = _JSONLDParser()
    try:
        parser.feed(text)
    except Exception:
        pass
    for document in parser.documents:
        try:
            parsed = json.loads(document.strip().removeprefix("<!--").removesuffix("-->"))
            for item in _recipe_objects(parsed):
                title = _plain(item.get("name"), 100)
                if not title:
                    continue
                ingredients_raw = item.get("recipeIngredient", item.get("ingredients", []))
                ingredients = [_plain(i) for i in ingredients_raw] if isinstance(ingredients_raw, list) else []
                ingredients = [i for i in ingredients if i][:50]
                steps = _instruction_text(item.get("recipeInstructions", []))
                steps = [s for s in steps if s][:50]
                if ingredients and steps:
                    return {
                        "title": title,
                        "description": _plain(item.get("description", ""), 500),
                        "ingredients": ingredients,
                        "steps": steps,
                        "source_url": source_url,
                    }
        except (json.JSONDecodeError, TypeError, RecursionError):
            # Treat adversarially deep JSON-LD as an unusable page, not a 500.
            continue
    raise ValueError("No complete Recipe JSON-LD was found. Try another recipe page or enter it manually.")


def _validate_recipe_fields(data: object, include_source: bool = True) -> dict:
    if not isinstance(data, dict):
        raise ValueError("Send recipe details as a JSON object.")

    def bounded_text(value: object, label: str, limit: int, required: bool = True) -> str:
        if value is None and not required:
            return ""
        if not isinstance(value, str):
            raise ValueError(f"{label} must be text.")
        clean = _plain(value, MAX_REQUEST_BYTES)
        if len(clean) > limit:
            raise ValueError(f"{label} must be no more than {limit} characters.")
        if required and not clean:
            raise ValueError(f"{label} is required.")
        return clean

    title = bounded_text(data.get("title"), "Recipe title (maximum 100 characters)", 100)
    description = bounded_text(data.get("description", ""), "Description (maximum 500 characters)", 500, required=False)
    raw_science = data.get("science", "")
    if not isinstance(raw_science, str) or len(raw_science) > 5000:
        raise ValueError("Food science notes must be text of no more than 5,000 characters.")
    science = "\n".join(line.rstrip() for line in raw_science.splitlines()).strip()
    ingredients, steps = data.get("ingredients"), data.get("steps")
    if not isinstance(ingredients, list) or not 1 <= len(ingredients) <= 50:
        raise ValueError("Add between 1 and 50 ingredients.")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 50:
        raise ValueError("Add between 1 and 50 method steps.")
    clean_ingredients, clean_steps = [], []
    for label, values, output in (("Ingredient", ingredients, clean_ingredients), ("Step", steps, clean_steps)):
        for value in values:
            output.append(bounded_text(value, f"Each {label} (maximum 300 characters)", MAX_TEXT))
    source = ""
    if include_source:
        source_value = data.get("source_url", "")
        if source_value:
            if not isinstance(source_value, str) or len(source_value) > MAX_URL_LENGTH:
                raise ValueError("Source URL must be an http or https link up to 2,048 characters.")
            if any(ord(char) < 0x20 or ord(char) == 0x7f for char in source_value):
                raise ValueError("Source URL must not contain control characters.")
            try:
                parts = urlsplit(source_value.strip())
                port = parts.port
                scheme = parts.scheme.lower()
                if (scheme not in ("http", "https") or not parts.hostname or
                    parts.username is not None or parts.password is not None or
                    port not in (None, 80, 443) or
                    (scheme == "https" and port == 80) or (scheme == "http" and port == 443)):
                    raise ValueError
            except ValueError as exc:
                raise ValueError("Source URL must be a valid http or https link without credentials, on a standard port.") from exc
            source = source_value.strip()
    def optional_int(key: str, label: str, upper: int) -> int | None:
        value = data.get(key)
        if value is None or value == "":
            return None
        if type(value) is not int or not 1 <= value <= upper:
            raise ValueError(f"{label} must be a whole number from 1 to {upper}.")
        return value

    return {
        "title": title, "description": description, "ingredients": clean_ingredients,
        "steps": clean_steps, "source_url": source, "science": science,
        "author": bounded_text(data.get("author", ""), "Author", 80, required=False),
        "total_minutes": optional_int("total_minutes", "Total time in minutes", 1440),
        "servings": optional_int("servings", "Servings", 100),
        "photo_alt": (None if "photo_alt" not in data else
                      bounded_text(data["photo_alt"], "Photo description", 240, required=False)),
    }


_RECIPE_SELECT = """SELECT recipes.*, (SELECT alt FROM recipe_photos
                    WHERE recipe_id=recipes.id) AS photo_description FROM recipes"""


def _recipe_path(recipe_id: int, title: str) -> str:
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_title).strip("-")[:70].rstrip("-") or "recipe"
    return f"/recipes/{recipe_id}/{slug}"


def _recipe_public(row: sqlite3.Row) -> dict:
    photo_alt = row["photo_description"] if "photo_description" in row.keys() else None
    return {
        "id": row["id"], "title": row["title"], "description": row["description"],
        "ingredients": json.loads(row["ingredients_json"]), "steps": json.loads(row["steps_json"]),
        "source_url": row["source_url"], "created_at": row["created_at"], "science": row["science"],
        "author": row["author"], "total_minutes": row["total_minutes"], "servings": row["servings"],
        "url": _recipe_path(row["id"], row["title"]),
        "photo_url": f"/recipe-photos/{row['id']}.jpg" if photo_alt is not None else "",
        "photo_alt": photo_alt or "",
    }


def _normalise_photo(upload) -> bytes | None:
    if upload is None or not upload.filename:
        return None
    data = upload.read(MAX_PHOTO_BYTES + 1)
    if len(data) > MAX_PHOTO_BYTES:
        raise ValueError("Keep the photo under 5 MB.")
    try:
        with Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "WEBP"]) as opened:
            if opened.width * opened.height > MAX_PHOTO_PIXELS:
                raise ValueError("Use a photo of at most 30 megapixels.")
            if getattr(opened, "is_animated", False):
                raise ValueError("Upload a still photo, not an animation.")
            img = ImageOps.exif_transpose(opened)
            img.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
            if "A" in img.getbands() or "transparency" in img.info:
                rgba = img.convert("RGBA")
                base = Image.new("RGB", rgba.size, color="#ffffff")
                base.paste(rgba, mask=rgba.getchannel("A"))
            else:
                base = img.convert("RGB")
            out = io.BytesIO()
            base.save(out, "JPEG", quality=88, optimize=True)
            return out.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError) as exc:
        raise ValueError("Upload a valid JPEG, PNG, or WebP photo.") from exc


def create_app(config: dict | None = None) -> Flask:
    app = Flask(__name__, static_folder=None)
    secret = os.environ.get("BAEL_SECRET_KEY")
    if config and config.get("SECRET_KEY"):
        secret = config["SECRET_KEY"]
    if not secret or len(secret) < 32:
        raise RuntimeError("Set BAEL_SECRET_KEY to a random secret of at least 32 characters.")
    try:
        proxy_hops = int(os.environ.get("BAEL_TRUSTED_PROXY_HOPS", "0"))
    except ValueError as exc:
        raise RuntimeError("BAEL_TRUSTED_PROXY_HOPS must be an integer from 0 to 5.") from exc
    app.config.update(
        SECRET_KEY=secret,
        DATABASE=os.environ.get("BAEL_DATABASE", str(BASE_DIR / "bael.sqlite3")),
        STATIC_DIR=os.environ.get("BAEL_STATIC_DIR", str(BASE_DIR / "static")),
        ADMIN_PASSWORD=os.environ.get("BAEL_ADMIN_PASSWORD"),
        ADMIN_PASSWORD_HASH=os.environ.get("BAEL_ADMIN_PASSWORD_HASH"),
        VIRO_API_KEY=(os.environ.get("VIRO_API_KEY") or "").strip(),
        TRUSTED_PROXY_HOPS=proxy_hops,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=os.environ.get("BAEL_COOKIE_SECURE", "1").lower() not in ("0", "false", "no"),
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(seconds=SESSION_IMPORT_TTL),
        MAX_CONTENT_LENGTH=MAX_REQUEST_BYTES,
        JSON_SORT_KEYS=False,
    )
    if config:
        app.config.update(config)
    proxy_hops = app.config["TRUSTED_PROXY_HOPS"]
    if isinstance(proxy_hops, bool) or not isinstance(proxy_hops, int) or not 0 <= proxy_hops <= 5:
        raise RuntimeError("TRUSTED_PROXY_HOPS must be an integer from 0 to 5.")
    if proxy_hops:
        # Only trust X-Forwarded-For when the deployment explicitly states the
        # exact number of trusted proxies. Keep host/proto headers untrusted.
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxy_hops)
    _init_db(app.config["DATABASE"])

    def db_conn():
        return _db_connect(app.config["DATABASE"])

    def ensure_session():
        if not session.get("sid"):
            session["sid"] = secrets.token_urlsafe(32)
        if not session.get("csrf"):
            session["csrf"] = secrets.token_urlsafe(32)
        session.permanent = True
        return session["sid"], session["csrf"]

    def json_body() -> dict:
        request.max_content_length = MAX_REQUEST_BYTES
        if not request.is_json:
            raise ValueError("Send a JSON request body with Content-Type: application/json.")
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise ValueError("Send a valid JSON object.")
        return data

    def check_csrf(data: dict) -> bool:
        expected = session.get("csrf")
        supplied = data.get("csrf")
        return isinstance(expected, str) and isinstance(supplied, str) and hmac.compare_digest(expected, supplied)

    def is_admin() -> bool:
        token, sid = session.get("admin_token"), session.get("sid")
        if not isinstance(token, str) or not isinstance(sid, str):
            return False
        digest = hashlib.sha256(token.encode()).hexdigest()
        with db_conn() as db:
            return db.execute(
                "SELECT 1 FROM admin_sessions WHERE token_digest=? AND browser_id=? AND expires_at>?",
                (digest, sid, _utc_now()),
            ).fetchone() is not None

    def revoke_current_admin_session() -> None:
        token = session.get("admin_token")
        if isinstance(token, str):
            with db_conn() as db:
                db.execute("DELETE FROM admin_sessions WHERE token_digest=?",
                           (hashlib.sha256(token.encode()).hexdigest(),))

    def write_data() -> tuple[dict, object | None]:
        if request.mimetype != "multipart/form-data":
            return json_body(), None
        if not is_admin():
            abort(401)
        request.max_content_length = MAX_PHOTO_BYTES + 128 * 1024
        request.max_form_memory_size = MAX_REQUEST_BYTES + 128 * 1024
        request.max_form_parts = 4
        raw = request.form.get("recipe", "")
        if len(raw.encode()) > MAX_REQUEST_BYTES:
            raise ValueError("Recipe data is too large (maximum 32 KB).")
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise ValueError("Send valid recipe data.") from exc
        if not isinstance(data, dict):
            raise ValueError("Send recipe details as an object.")
        return data, request.files.get("photo")

    @app.errorhandler(401)
    def sign_in_required(_error):
        return jsonify(error="Admin sign-in is required."), 401

    @app.after_request
    def security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Content-Security-Policy",
                                    "default-src 'self'; frame-ancestors 'none'; base-uri 'self'; object-src 'none'; form-action 'self'")
        if request.path.startswith(("/api/", "/my-recipes/", "/admin/")) or request.path == "/healthz":
            response.headers["Cache-Control"] = "no-store"
        if request.path.startswith("/my-recipes/"):
            response.headers["Cache-Control"] = "private, no-store"
            response.headers["X-Robots-Tag"] = "noindex"
        return response

    @app.errorhandler(413)
    def too_large(_error):
        limit = "5 MB photo limit" if request.mimetype == "multipart/form-data" else "32 KB maximum"
        return jsonify(error=f"Request body is too large ({limit})."), 413

    @app.errorhandler(404)
    def not_found(_error):
        if request.path.startswith("/api/"):
            return jsonify(error="Not found."), 404
        return "Not found", 404

    @app.get("/healthz")
    def health():
        try:
            with db_conn() as db:
                db.execute("SELECT id FROM recipes LIMIT 1").fetchone()
        except sqlite3.Error:
            return jsonify(status="unavailable"), 503
        return jsonify(status="ok")

    @app.get("/")
    def index():
        with db_conn() as db:
            featured = db.execute(_RECIPE_SELECT + """
                WHERE EXISTS (SELECT 1 FROM recipe_photos WHERE recipe_id=recipes.id)
                ORDER BY created_at DESC, id DESC LIMIT 1
            """).fetchone()
        return render_template("landing.html", featured=_recipe_public(featured) if featured else None)

    @app.get("/recipes")
    def collection_page():
        return send_from_directory(app.config["STATIC_DIR"], "index.html")

    @app.get("/assets/<path:filename>")
    def asset(filename: str):
        if filename not in {"bael.css", "home.js", "recipe.js", "landing.css", "landing.js", "bael-mark.svg", "study.css", "study-quiz.js",
                            "study-admin.js", "revision.css", "revision.js"}:
            abort(404)
        return send_from_directory(app.config["STATIC_DIR"], filename)

    @app.get("/recipes/<int:recipe_id>")
    @app.get("/recipes/<int:recipe_id>/<slug>")
    def recipe_page(recipe_id: int, slug: str | None = None):
        with db_conn() as db:
            row = db.execute(_RECIPE_SELECT + " WHERE id=?", (recipe_id,)).fetchone()
            published = db.execute("SELECT payload, source_digest FROM study_packs WHERE recipe_id=? AND state='published'",
                                   (recipe_id,)).fetchone() if row else None
        if row is None:
            return render_template("not-found.html"), 404
        recipe = _recipe_public(row)
        if request.path != recipe["url"]:
            return redirect(recipe["url"], code=302)
        study = json.loads(published["payload"]) if published and published["source_digest"] == source_digest(row["title"], row["science"]) else None
        return render_template("recipe.html", recipe=recipe, private=False, demo=False, study=study)

    @app.get("/revision")
    def revision_page():
        with db_conn() as db:
            rows = db.execute("""SELECT r.id,r.title,r.science,s.source_digest,s.payload
                                 FROM study_packs s JOIN recipes r ON r.id=s.recipe_id
                                 WHERE s.state='published' ORDER BY r.title COLLATE NOCASE, r.id""").fetchall()
        lessons = []
        for row in rows:
            if row["source_digest"] == source_digest(row["title"], row["science"]):
                pack = json.loads(row["payload"])
                lessons.append({"title": row["title"], "url": _recipe_path(row["id"], row["title"]),
                                "cards": pack["cards"], "takeaways": pack["takeaways"]})
        return render_template("revision.html", lessons=lessons)

    @app.get("/admin/study/<int:recipe_id>")
    def study_editor(recipe_id):
        if not is_admin():
            return redirect("/recipes#adminPanel")
        with db_conn() as db:
            recipe = db.execute("SELECT id,title,science FROM recipes WHERE id=?", (recipe_id,)).fetchone()
            if not recipe:
                abort(404)
            packs = {r["state"]: r for r in db.execute(
                "SELECT * FROM study_packs WHERE recipe_id=? AND source_digest=?",
                (recipe_id, source_digest(recipe["title"], recipe["science"])))}
        draft = packs.get("draft")
        return render_template("study-admin.html", recipe=recipe, ready=bool(app.config["VIRO_API_KEY"]),
                               draft=json.loads(draft["payload"]) if draft else None,
                               draft_version=draft["version"] if draft else "", published="published" in packs,
                               recipe_url=_recipe_path(recipe_id, recipe["title"]), csrf=ensure_session()[1])

    @app.post("/api/recipes/<int:recipe_id>/study/<action>")
    def study_action(recipe_id, action):
        if not is_admin():
            abort(401)
        try:
            data = json_body()
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if not check_csrf(data):
            return jsonify(error="Refresh this page and try again."), 400
        if action not in {"generate", "publish", "unpublish"}:
            abort(404)
        with db_conn() as db:
            db.execute("BEGIN IMMEDIATE")
            recipe = db.execute("SELECT title,science FROM recipes WHERE id=?", (recipe_id,)).fetchone()
            if not recipe:
                abort(404)
            digest = source_digest(recipe["title"], recipe["science"])
            if action == "unpublish":
                db.execute("DELETE FROM study_packs WHERE recipe_id=? AND state='published'", (recipe_id,))
                return jsonify(ok=True)
            if action == "publish":
                version = data.get("version")
                if not isinstance(version, str):
                    return jsonify(error="This draft is no longer current. Refresh the page."), 409
                draft = db.execute("""SELECT version,payload FROM study_packs WHERE recipe_id=?
                                      AND state='draft' AND source_digest=? AND version=?""",
                                   (recipe_id, digest, version)).fetchone()
                if not draft:
                    return jsonify(error="This draft is no longer current. Refresh the page."), 409
                db.execute("""INSERT INTO study_packs VALUES (?,'published',?,?,?)
                              ON CONFLICT(recipe_id,state) DO UPDATE SET source_digest=excluded.source_digest,
                              version=excluded.version,payload=excluded.payload""",
                           (recipe_id, digest, version, draft["payload"]))
                db.execute("DELETE FROM study_packs WHERE recipe_id=? AND state='draft'", (recipe_id,))
                return jsonify(ok=True)
            key = app.config["VIRO_API_KEY"]
            if not key:
                return jsonify(error="Set VIRO_API_KEY on the server and restart Bael before generating."), 503
            if len(recipe["science"].strip()) < 70:
                return jsonify(error="Save at least 70 characters of useful science notes before generating."), 422
            now = _utc_now()
            db.execute("DELETE FROM study_generation_attempts WHERE created_at<=?", (now - 3600,))
            attempts = db.execute("SELECT COUNT(*) AS n, MAX(created_at) AS latest FROM study_generation_attempts").fetchone()
            if attempts["n"] >= 20 or (attempts["latest"] is not None and now - attempts["latest"] < 20):
                return jsonify(error="Please wait between generations. The limit is 20 requests per hour."), 429
            db.execute("INSERT INTO study_generation_attempts(created_at) VALUES (?)", (now,))
        try:
            pack = generate_pack(key, recipe["title"], recipe["science"])
        except StudyError as exc:
            return jsonify(error=str(exc)), 502
        if not is_admin():
            abort(401)
        with db_conn() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT title,science FROM recipes WHERE id=?", (recipe_id,)).fetchone()
            if not current or source_digest(current["title"], current["science"]) != digest:
                return jsonify(error="The recipe changed while Viro was working. Generate again from the latest notes."), 409
            db.execute("""INSERT INTO study_packs VALUES (?,'draft',?,?,?)
                          ON CONFLICT(recipe_id,state) DO UPDATE SET source_digest=excluded.source_digest,
                          version=excluded.version,payload=excluded.payload""",
                       (recipe_id, digest, secrets.token_urlsafe(16), json.dumps(pack, ensure_ascii=False)))
        return jsonify(ok=True)

    @app.get("/recipe-photos/<int:recipe_id>.jpg")
    def recipe_photo(recipe_id: int):
        with db_conn() as db:
            row = db.execute("SELECT jpeg FROM recipe_photos WHERE recipe_id=?", (recipe_id,)).fetchone()
        if row is None:
            abort(404)
        jpeg = row["jpeg"]
        return send_file(io.BytesIO(jpeg), mimetype="image/jpeg", max_age=0,
                         etag=hashlib.sha256(jpeg).hexdigest())

    @app.get("/my-recipes/<int:import_id>")
    def imported_recipe_page(import_id: int):
        sid = session.get("sid")
        if not sid:
            return render_template("not-found.html"), 404
        with db_conn() as db:
            row = db.execute(
                "SELECT recipe_json FROM session_imports WHERE id=? AND session_id=? AND created_at>=?",
                (import_id, sid, _utc_now() - SESSION_IMPORT_TTL)
            ).fetchone()
        if row is None:
            return render_template("not-found.html"), 404
        recipe = {**json.loads(row["recipe_json"]), "id": import_id}
        return render_template("recipe.html", recipe=recipe, private=True, demo=False), 200, {"Cache-Control": "private, no-store"}

    @app.get("/api/recipes")
    def list_recipes():
        with db_conn() as db:
            rows = db.execute(_RECIPE_SELECT + " ORDER BY created_at DESC, id DESC").fetchall()
        return jsonify(recipes=[_recipe_public(r) for r in rows])

    @app.get("/api/recipes/<int:recipe_id>")
    def get_recipe(recipe_id: int):
        with db_conn() as db:
            row = db.execute(_RECIPE_SELECT + " WHERE id=?", (recipe_id,)).fetchone()
        if row is None:
            return jsonify(error="Recipe not found."), 404
        return jsonify(recipe=_recipe_public(row))

    @app.get("/api/session")
    def get_session():
        _sid, csrf = ensure_session()
        return jsonify(authenticated=is_admin(), csrf=csrf)

    @app.post("/api/login")
    def login():
        try:
            data = json_body()
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if not check_csrf(data):
            return jsonify(error="Your security token is missing or expired. Refresh and try again."), 400
        now = _utc_now()
        remote = request.remote_addr or "unknown"
        remote_key = hashlib.sha256(remote.encode("utf-8", "replace")).hexdigest()
        with db_conn() as db:
            db.execute("DELETE FROM login_attempts WHERE window_start < ?", (now - 15 * 60,))
            row = db.execute("SELECT window_start,count FROM login_attempts WHERE remote_key=?", (remote_key,)).fetchone()
            if row and now - row["window_start"] < 15 * 60 and row["count"] >= 5:
                return jsonify(error="Too many sign-in attempts. Please wait 15 minutes and try again."), 429
            password = data.get("password")
            configured_hash = app.config.get("ADMIN_PASSWORD_HASH")
            configured_password = app.config.get("ADMIN_PASSWORD")
            ok = False
            if isinstance(password, str):
                if configured_hash:
                    try:
                        ok = check_password_hash(configured_hash, password)
                    except (ValueError, TypeError):
                        ok = False
                elif isinstance(configured_password, str) and configured_password:
                    ok = hmac.compare_digest(password.encode("utf-8"), configured_password.encode("utf-8"))
            if not (configured_hash or configured_password):
                return jsonify(error="Admin sign-in is not configured on this server."), 503
            if not ok:
                if row and now - row["window_start"] < 15 * 60:
                    db.execute("UPDATE login_attempts SET count=count+1 WHERE remote_key=?", (remote_key,))
                else:
                    db.execute("INSERT OR REPLACE INTO login_attempts(remote_key,window_start,count) VALUES(?,?,1)", (remote_key, now))
                return jsonify(error="Incorrect password."), 401
            db.execute("DELETE FROM login_attempts WHERE remote_key=?", (remote_key,))
        # Preserve the private recipe box while issuing a revocable admin session.
        old_sid = session.get("sid")
        session.clear()
        if old_sid:
            session["sid"] = old_sid
        sid, _csrf = ensure_session()
        token = secrets.token_urlsafe(32)
        with db_conn() as db:
            db.execute("DELETE FROM admin_sessions WHERE expires_at<=? OR browser_id=?", (now, sid))
            db.execute("INSERT INTO admin_sessions(token_digest,browser_id,expires_at) VALUES(?,?,?)",
                       (hashlib.sha256(token.encode()).hexdigest(), sid, now + ADMIN_SESSION_TTL))
        session["admin_token"] = token
        return jsonify(authenticated=True, csrf=session["csrf"])

    @app.post("/api/logout")
    def logout():
        try:
            data = json_body()
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if not check_csrf(data):
            return jsonify(error="Your security token is missing or expired. Refresh and try again."), 400
        revoke_current_admin_session()
        old_sid = session.get("sid")
        session.clear()
        if old_sid:
            session["sid"] = old_sid
        ensure_session()
        return jsonify(authenticated=False, csrf=session["csrf"])

    @app.post("/api/import")
    def import_recipe():
        try:
            data = json_body()
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if not check_csrf(data):
            return jsonify(error="Your security token is missing or expired. Refresh and try again."), 400
        sid, _csrf = ensure_session()
        now = _utc_now()
        with db_conn() as db:
            db.execute("DELETE FROM session_imports WHERE created_at < ?", (now - SESSION_IMPORT_TTL,))
            db.execute("DELETE FROM import_attempts WHERE window_start < ?", (now - IMPORT_RATE_WINDOW,))
            attempt = db.execute("SELECT window_start,count FROM import_attempts WHERE session_id=?", (sid,)).fetchone()
            if attempt and now - attempt["window_start"] < IMPORT_RATE_WINDOW and attempt["count"] >= IMPORT_RATE_LIMIT:
                return jsonify(error="Import limit reached. Please wait a few minutes before trying another recipe."), 429
            if attempt and now - attempt["window_start"] < IMPORT_RATE_WINDOW:
                db.execute("UPDATE import_attempts SET count=count+1 WHERE session_id=?", (sid,))
            else:
                db.execute("INSERT OR REPLACE INTO import_attempts(session_id,window_start,count) VALUES(?,?,1)", (sid, now))
        try:
            original, _host, _port, _target = _validated_source_url(data.get("url"))
            current = original
            body = None
            content_type = ""
            for hop in range(MAX_REDIRECTS + 1):
                status, headers, response_body = _pinned_get(current)
                if status in (301, 302, 303, 307, 308):
                    location = headers.get("location")
                    if not location:
                        raise ValueError("The recipe website returned an incomplete redirect.")
                    if hop >= MAX_REDIRECTS:
                        raise ValueError("The recipe link redirected too many times.")
                    next_url = urljoin(current, location)
                    next_canonical, *_ = _validated_source_url(next_url)
                    if current.startswith("https:") and next_canonical.startswith("http:"):
                        raise ValueError("The recipe link tried to redirect to an insecure connection.")
                    current = next_canonical
                    continue
                if status < 200 or status >= 300:
                    raise ValueError(f"The recipe website returned HTTP {status}; try another recipe page.")
                body, content_type = response_body, headers.get("content-type", "")
                break
            if body is None:
                raise ValueError("The recipe page could not be fetched.")
            recipe = _extract_recipe(original, body, content_type)
            with db_conn() as db:
                count = db.execute("SELECT COUNT(*) FROM session_imports WHERE session_id=? AND created_at>=?", (sid, now - SESSION_IMPORT_TTL)).fetchone()[0]
                if count >= SESSION_IMPORT_LIMIT:
                    return jsonify(error="This browser session has reached its 50 saved imports. Start a new session to continue."), 429
                cur = db.execute("INSERT INTO session_imports(session_id,recipe_json,created_at) VALUES(?,?,?)", (sid, json.dumps(recipe, ensure_ascii=False), now))
            return jsonify(recipe={**recipe, "id": cur.lastrowid}), 200
        except ValueError as exc:
            return jsonify(error=str(exc)), 422

    @app.get("/api/imports")
    def list_session_imports():
        sid = session.get("sid")
        if not sid:
            return jsonify(recipes=[])
        cutoff = _utc_now() - SESSION_IMPORT_TTL
        with db_conn() as db:
            rows = db.execute("SELECT id, recipe_json FROM session_imports WHERE session_id=? AND created_at>=? ORDER BY id DESC", (sid, cutoff)).fetchall()
        return jsonify(recipes=[{**json.loads(r["recipe_json"]), "id": r["id"]} for r in rows])

    @app.post("/api/recipes")
    @app.put("/api/recipes/<int:recipe_id>")
    def write_recipe(recipe_id: int | None = None):
        try:
            data, upload = write_data()
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if not check_csrf(data):
            return jsonify(error="Your security token is missing or expired. Refresh and try again."), 400
        if not is_admin():
            return jsonify(error="Admin sign-in is required."), 401
        try:
            recipe = _validate_recipe_fields(data)
            photo = _normalise_photo(upload)
            remove_photo = data.get("remove_photo", False)
            if type(remove_photo) is not bool or (remove_photo and photo is not None):
                raise ValueError("Choose either replacing or removing the photo, not both.")
        except ValueError as exc:
            return jsonify(error=str(exc)), 422
        values = (
            recipe["title"], recipe["description"], json.dumps(recipe["ingredients"], ensure_ascii=False),
            json.dumps(recipe["steps"], ensure_ascii=False), recipe["source_url"], recipe["science"],
            recipe["author"], recipe["total_minutes"], recipe["servings"],
        )
        created = recipe_id is None
        with db_conn() as db:
            if created:
                now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
                cur = db.execute(
                    """INSERT INTO recipes(title,description,ingredients_json,steps_json,source_url,science,
                              author,total_minutes,servings,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)""", (*values, now)
                )
                recipe_id = cur.lastrowid
            else:
                db.execute("BEGIN IMMEDIATE")
                previous = db.execute("SELECT title,science FROM recipes WHERE id=?", (recipe_id,)).fetchone()
                if previous and (previous["title"], previous["science"]) != (recipe["title"], recipe["science"]):
                    db.execute("DELETE FROM study_packs WHERE recipe_id=?", (recipe_id,))
                cur = db.execute(
                    """UPDATE recipes SET title=?,description=?,ingredients_json=?,steps_json=?,source_url=?,
                               science=?,author=?,total_minutes=?,servings=? WHERE id=?""", (*values, recipe_id)
                )
                if not cur.rowcount:
                    return jsonify(error="Recipe not found."), 404
            alt = recipe["photo_alt"] or recipe["title"]
            if remove_photo:
                db.execute("DELETE FROM recipe_photos WHERE recipe_id=?", (recipe_id,))
            elif photo is not None:
                db.execute(
                    """INSERT INTO recipe_photos(recipe_id,jpeg,alt) VALUES(?,?,?)
                       ON CONFLICT(recipe_id) DO UPDATE SET jpeg=excluded.jpeg, alt=excluded.alt""",
                    (recipe_id, photo, alt)
                )
            elif recipe["photo_alt"] is not None:
                db.execute("UPDATE recipe_photos SET alt=? WHERE recipe_id=?", (alt, recipe_id))
            row = db.execute(_RECIPE_SELECT + " WHERE id=?", (recipe_id,)).fetchone()
        return jsonify(recipe=_recipe_public(row)), 201 if created else 200

    @app.delete("/api/recipes/<int:recipe_id>")
    def delete_recipe(recipe_id: int):
        try:
            data = json_body()
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        if not check_csrf(data):
            return jsonify(error="Your security token is missing or expired. Refresh and try again."), 400
        if not is_admin():
            return jsonify(error="Admin sign-in is required."), 401
        with db_conn() as db:
            cur = db.execute("DELETE FROM recipes WHERE id=?", (recipe_id,))
        if cur.rowcount == 0:
            return jsonify(error="Recipe not found."), 404
        return jsonify(deleted=True, id=recipe_id)

    return app


# WSGI entry point; deliberately fails closed if the deployment secret is unset.
app = create_app()

if __name__ == "__main__":
    app.run(host=os.environ.get("BAEL_HOST", "127.0.0.1"), port=int(os.environ.get("BAEL_PORT", "8000")), debug=False)
