"""Make a consistent SQLite snapshot, including uploaded photos."""
import argparse
import contextlib
import os
import sqlite3
import tempfile
from pathlib import Path


def backup(source: Path, destination: Path) -> None:
    source = source.resolve(strict=True)
    destination = destination.absolute()
    if destination.exists():
        raise FileExistsError(f"Refusing to replace {destination}")
    if not destination.parent.is_dir():
        raise FileNotFoundError(f"Create the output directory first: {destination.parent}")

    fd, temp_name = tempfile.mkstemp(prefix=".bael-backup-", dir=destination.parent)
    os.close(fd)
    temporary = Path(temp_name)
    try:
        with contextlib.closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=8)) as src:
            with contextlib.closing(sqlite3.connect(temporary)) as copy:
                src.backup(copy, pages=256)
                if copy.execute("PRAGMA quick_check").fetchone() != ("ok",):
                    raise RuntimeError("Snapshot failed the SQLite integrity check")
        # Both names are in the same directory. A hard link publishes a completed
        # file without overwriting an existing backup, even on concurrent runs.
        os.link(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--database", type=Path, default=Path(os.getenv(
        "BAEL_DATABASE", str(Path(__file__).resolve().with_name("bael.sqlite3")))))
    args = parser.parse_args()
    try:
        backup(args.database, args.destination)
    except (OSError, sqlite3.Error, RuntimeError) as exc:
        parser.exit(1, f"Backup failed: {exc}\n")
    print(f"Saved SQLite backup to {args.destination}")
