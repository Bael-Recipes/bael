# Bael

A recipe site for food students and curious cooks. Bael has an animated landing page, a photo-led recipe collection, and individual recipe pages with ingredient checklists and a separate **The Science** tab. Flask serves the HTML and JSON API. SQLite stores published recipes and photos, private recipe imports, and admin sessions.

## Run locally

Use Python 3.11 or 3.12. From this repository:

    # macOS or Linux
    python3 -m venv .venv
    .venv/bin/python -m pip install -r requirements-dev.txt
    .venv/bin/python run_local.py

    # Windows PowerShell
    py -m venv .venv
    .\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
    .\.venv\Scripts\python.exe run_local.py

The launcher asks you to choose a local admin password and binds to localhost only. Open **http://127.0.0.1:8000**, choose **Admin**, then publish your first recipe with optional science notes, a photo, serving size, cook time, and byline. The public collection starts empty. A restart signs you out but keeps recipes in bael-local.sqlite3.

## Run with Docker Compose on one server

1. Copy .env.example to .env. Generate your own values using these commands in an environment with the dependencies installed. Keep the resulting values out of Git. Preserve the single quotes around the hash in .env, as it contains dollar signs.

       python -c 'import secrets; print(secrets.token_urlsafe(48))'
       python -c 'from getpass import getpass; from werkzeug.security import generate_password_hash; print(generate_password_hash(getpass()))'

2. Set BAEL_SECRET_KEY and BAEL_ADMIN_PASSWORD_HASH to the generated values and run:

       docker compose up -d --build
       docker compose ps
       curl -f http://127.0.0.1:8000/healthz

3. For public access, put an HTTPS reverse proxy in front of the local port 8000. Keep BAEL_COOKIE_SECURE at 1. Raise the proxy’s request-body limit to at least 6 MiB to allow photo uploads. If testing over HTTP on localhost only, set BAEL_COOKIE_SECURE=0 and recreate the app container before signing in. Keep BAEL_TRUSTED_PROXY_HOPS at 0 unless the app is reachable exclusively through the trusted proxy chain and the proxy overwrites incoming forwarded-IP headers. Configure proxy-level rate limits for imports and sign-in.

The Docker image runs Gunicorn without root privileges. Compose exposes it on localhost and mounts a named volume at /data. Keep that volume across upgrades; do not use the volume deletion option to stop the app. The deployment targets one server with persistent local storage. Static-only providers such as GitHub Pages cannot run the Flask backend.

For non-Docker hosting, install requirements.txt, set the application variables through your service manager, point BAEL_DATABASE at a writable persistent path, and use:

    gunicorn --workers 2 --bind 127.0.0.1:8000 --access-logfile - app:app

The app needs a random signing secret of at least 32 characters to start. It has no default admin password. Without the admin hash configured, visitors can browse but cannot sign in. The legacy BAEL_ADMIN_PASSWORD variable is supported for compatibility only; prefer the hash. The app does not load .env itself outside Compose; pass variables via the service environment.

## Back up before upgrades

Recipes, photos, and other stored data live together in SQLite. The application upgrades supported older schemas at startup. Make a backup before deploying a new version. Use the provided SQLite backup helper rather than copying a running database file, because writes may still be in its WAL file.

    python backup.py --database /path/to/bael.sqlite3 /path/to/new-backup.sqlite3

For Compose, write to the data volume and then copy the snapshot somewhere safe:

    docker compose exec bael python backup.py /data/bael-backup.sqlite3
    docker compose cp bael:/data/bael-backup.sqlite3 ./bael-backup.sqlite3

Use a fresh backup filename each time. Keep backups private; they can include unpublished personal imports. For a restore, stop the app, keep the existing database and any WAL/SHM files together as a rollback copy, and restore the snapshot into a fresh writable directory or volume before restarting. Do not mix the restored file with old WAL/SHM files.

## Main routes and backend behaviour

| Route | Purpose |
| --- | --- |
| GET / | Animated landing page and featured published recipe, if available |
| GET /recipes | Searchable public collection, private import UI, and admin editor |
| GET /recipes/{id}/{slug} | Shareable recipe page; #science links directly to its science view |
| GET /my-recipes/{id} | Temporary private import scoped to the current browser session |
| GET /recipe-photos/{id}.jpg | Public image for a published recipe |
| GET /healthz | Verifies the app can query its database |
| GET /api/session | Session authentication state and CSRF token |
| POST /api/login; POST /api/logout | Single-admin authentication and sign-out |
| GET /api/recipes; GET /api/recipes/{id} | Public recipe JSON |
| POST /api/recipes; PUT /api/recipes/{id}; DELETE /api/recipes/{id} | Admin-only publishing, editing and deletion |
| POST /api/import; GET /api/imports | Create and list private imports from compatible pages |

Write requests require the session’s CSRF token. Recipe writes accept JSON, or multipart form data with a recipe JSON field and a photo file. The 5 MiB image limit is separate from the 32 KiB JSON limit. JPEG, PNG, or WebP files are decoded and resized, then served as JPEG without the original EXIF metadata.

Admin sessions expire after 12 hours and are revoked server-side on logout. Sign-in attempts are rate limited. The importer extracts Recipe JSON-LD from compatible public HTTP/S sites; it refuses private addresses, revalidates redirects, and limits response size and frequency. Importing a recipe does not publish it. A site's own access rules can still prevent an import.

## Tests

    python -m pip install -r requirements-dev.txt
    python -m pytest -q

Tests use temporary databases and synthetic fixtures. They cover the landing and collection, recipe links, publishing, editing, admin expiry and logout, photo uploads, migration, private imports, and backup. No tests publish data or deploy the app.

## Science quizzes and revision with Viro

Set the optional `VIRO_API_KEY` in the Flask process environment. For Windows PowerShell, use the masked prompt below and launch Bael from the same window. With Docker Compose, set it in the untracked `.env` used by the service and recreate the app container. For a hosted Flask deployment, use the host's private runtime secrets settings. Never commit the key or place it in a browser, public teaser, or GitHub Actions logs.

    $env:VIRO_API_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'Viro API key' -AsSecureString)).Password
    .\.venv\Scripts\python.exe run_local.py

1. Publish a recipe with your own science notes, then choose **Study pack** next to it in **Admin**.
2. Select **Generate private draft**. Bael sends only the published recipe title and science notes to Viro. Review the quiz, flashcards and takeaways, then **Approve and publish study pack**. Regeneration does not replace a published pack until you approve it.
3. Students can take the quiz in **The Science** and browse flashcards in **Revision**. These views reuse SQLite data and never call Viro. Changing a recipe's title or science notes removes its old study material until you review a fresh draft.

Generation calls are limited to one per 20 seconds and 20 per hour for the site. Existing material remains readable without a key. Bael uses [Viro’s Clean router](https://console.viro.app/docs/routing), which limits inference to providers Viro verifies use renewable energy rather than falling back to unverified infrastructure. This describes AI inference, not the site's overall energy or carbon footprint.
