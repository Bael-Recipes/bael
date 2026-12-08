"""Start a local-only Bael instance with a separate recipe database."""
import getpass
import os
import secrets
from pathlib import Path

from werkzeug.security import generate_password_hash

if __name__ == "__main__":
    password = getpass.getpass("Choose an admin password for this local run (12+ characters): ")
    if len(password) < 12:
        raise SystemExit("Use at least 12 characters.")
    os.environ.update(
        BAEL_SECRET_KEY=secrets.token_urlsafe(48),
        BAEL_ADMIN_PASSWORD_HASH=generate_password_hash(password),
        BAEL_DATABASE=str(Path(__file__).resolve().with_name("bael-local.sqlite3")),
        BAEL_COOKIE_SECURE="0",
        BAEL_TRUSTED_PROXY_HOPS="0",
    )
    from app import app
    app.run(host="127.0.0.1", port=8000, debug=False)
