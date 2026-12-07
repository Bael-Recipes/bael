# Bael recipe website

Bael is a complete recipe website, with a browser frontend and a Flask + SQLite application. Published recipes live in SQLite and are visible to everyone; recipe imports are stored separately under a random, signed browser-session identifier and are never published automatically. The API returns recipe text as data: clients must render it as text (not HTML).

## Requirements and setup

- Python 3.10+
- A persistent, writable application directory and a reverse proxy with HTTPS for production

```sh
cd bael
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

Set a fresh signing secret and an admin password hash **outside source control**. The application intentionally refuses to start without a `BAEL_SECRET_KEY` of at least 32 characters and has no default admin credential.

```sh
python -c 'import secrets; print(secrets.token_urlsafe(48))'
python -c 'from getpass import getpass; from werkzeug.security import generate_password_hash; print(generate_password_hash(getpass()))'
```

Set the resulting values in a protected environment file or secret manager (permissions `0600` if using a file):

```text
BAEL_SECRET_KEY=<generated random secret>
BAEL_ADMIN_PASSWORD_HASH=<generated Werkzeug password hash>
BAEL_DATABASE=/var/lib/bael/bael.sqlite3
BAEL_COOKIE_SECURE=1
```

The hash is preferred. `BAEL_ADMIN_PASSWORD` is also accepted for simple deployments, but it keeps the plaintext credential in the process environment; do not use it where a hash is practical. If both are set, the hash takes precedence. There is no hardcoded password. Use a strong, unique admin password and rotate the hash/secret through your deployment's secret management process.

For local-only development, run `BAEL_COOKIE_SECURE=0` and `python app.py`; this binds to `127.0.0.1:8000` by default. **Never disable secure cookies on a public deployment.** For production, keep the app on a private interface and run a WSGI server behind a TLS-terminating reverse proxy, e.g.:

```sh
BAEL_HOST=127.0.0.1 BAEL_PORT=8000 gunicorn --workers 2 --bind 127.0.0.1:8000 app:app
```

The `BAEL_HOST`/`BAEL_PORT` variables are used by the development server; Gunicorn's `--bind` controls its listener. Configure the proxy to forward only to this app, enforce HTTPS, limit request rates, and preserve the original client address for the app's login throttling. By default, Bael trusts no forwarded headers and uses the socket peer address. If (and only if) the app is reachable exclusively through a trusted proxy chain that overwrites `X-Forwarded-For`, set `BAEL_TRUSTED_PROXY_HOPS` to the exact number of trusted proxies (1–5); this enables trusted client-IP extraction for throttling. Never trust client-supplied `X-Forwarded-For` or expose the development server/Gunicorn directly to the internet. Keep the SQLite database and its WAL files on durable local storage, restrict filesystem access to the service account, and back up using your own operational policy. SQLite is designed for a small site, not multi-host shared storage.

`BAEL_DATABASE` selects the SQLite file; by default it is `bael.sqlite3` beside `app.py`. `BAEL_STATIC_DIR` selects the directory containing `index.html`; by default it is `static/`. The included frontend connects to the API for public recipes, personal imports, cooking checklists and admin publishing.

## Security and import limits

- Signed, HTTP-only, `SameSite=Lax` session cookie; `Secure` is on by default. Session CSRF tokens are required for **every** POST/DELETE endpoint, including import and login. Obtain one from `GET /api/session` and send it as `csrf` in the JSON body. A successful login rotates the session and returns its replacement token.
- Admin authentication comes only from deployment environment configuration. Password-hash verification supports Werkzeug hashes. Login is throttled after five failures per 15 minutes per observed client address.
- Recipe input is bounded: 32 KB request JSON; 100-character title; 500-character description; 1–50 ingredient and step strings, each at most 300 characters. Source URLs are limited to 2,048 characters.
- Import fetches only HTTP(S) on standard ports, does not use ambient HTTP proxies, rejects userinfo, local/internal names, and any DNS answer that is not globally routable. It pins the socket to a resolved public IP while retaining the original hostname for TLS SNI and certificate verification. Redirects (up to four) are independently revalidated and re-resolved; HTTPS-to-HTTP redirects are rejected. Fetch timeout is 8 seconds and response size is at most 2 MiB. Only Recipe JSON-LD with a title, ingredients, and method can be imported; other pages fail with a JSON error and are not saved as imports.
- Five import attempts per 10 minutes per browser session; at most 50 personal imports in seven days. Personal imports expire after seven days. Imports are not shown on the public recipe endpoints.
- The application does not enable cross-origin API access. Keep it same-origin with the frontend. API responses include `Cache-Control: no-store`; security response headers include `X-Content-Type-Options: nosniff`, a CSP `frame-ancestors 'none'`, and `X-Frame-Options: DENY`.

## API contract

All JSON errors use `{ "error": "..." }`. Send `Content-Type: application/json` for JSON bodies. The browser's same-origin cookie is required where a session is needed.

| Method and path | Behaviour |
| --- | --- |
| `GET /` | Serves `static/index.html`. |
| `GET /api/recipes` | `200 {"recipes":[...]}`: published recipes, newest first. |
| `GET /api/recipes/<id>` | `200 {"recipe":...}` or `404`. |
| `GET /api/session` | `200 {"authenticated":bool,"csrf":"..."}` and creates a session if needed. |
| `POST /api/login` | Body `{ "password":"...", "csrf":"..." }`; `200` with authenticated state and rotated CSRF, `400` bad CSRF/body, `401` bad password, `429` throttled, `503` unconfigured admin. |
| `POST /api/logout` | Body `{ "csrf":"..." }`; clears auth and rotates session/CSRF; `200` or `400`. |
| `POST /api/import` | Body `{ "url":"...", "csrf":"..." }`; `200 {"recipe":{"title","description","ingredients","steps","source_url"}}`. It stores the import only for that browser session. Unsafe, unreachable, oversized, redirected-to-private, or non-Recipe pages return `422 {"error":...}`. Rate/retention limits return `429`. |
| `GET /api/imports` | **Additional endpoint:** `200 {"recipes":[...]}` for imports held by the current signed session, empty for a new session. This is needed to retrieve session-only imports after a reload; it does not expose another session's imports. |
| `POST /api/recipes` | Authenticated admin only; body `{ "title","description","ingredients","steps","source_url","csrf" }`; `201 {"recipe":...}` with persistent public ID and UTC `created_at`. Invalid recipe `422`, missing auth `401`, invalid CSRF `400`. |
| `DELETE /api/recipes/<id>` | Authenticated admin only; body `{ "csrf":"..." }`; `200 {"deleted":true,"id":...}`, `404` unknown ID, `401` unauthenticated, `400` invalid CSRF. |

## Tests

```sh
python -m pytest -q
```

Tests use temporary SQLite databases and mocked recipe-page fetches. They do not fetch arbitrary internet URLs or publish/deploy anything.
