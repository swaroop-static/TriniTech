import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

_DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "app.db"
DB_PATH = Path(os.environ.get("SIKE_DB_PATH", str(_DEFAULT_DB_PATH)))
MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"

_MIGRATION_NAME_RE = re.compile(r"^(\d+)_.*\.sql$")


def get_conn():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # WAL instead of the default rollback journal: readers no longer block
    # writers (or vice versa), which matters once more than one request can
    # be touching the DB at the same time -- the default mode serializes
    # every writer, including ones that never conflict on the same rows.
    # busy_timeout covers the remaining case (two writers at the exact same
    # instant) by retrying briefly instead of raising "database is locked".
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def _pending_migrations(applied: set[int]) -> list[tuple[int, Path]]:
    found = []
    for path in MIGRATIONS_DIR.glob("*.sql"):
        m = _MIGRATION_NAME_RE.match(path.name)
        if not m:
            continue
        version = int(m.group(1))
        if version not in applied:
            found.append((version, path))
    return sorted(found, key=lambda pair: pair[0])


def init_db():
    """Applies every migration in migrations/ not yet recorded as run,
    in order, each in its own transaction -- see migrations/README.md.
    Safe to call on every startup: a fully-migrated DB just finds nothing
    pending and does nothing."""
    conn = get_conn()
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    conn.commit()
    applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}

    for version, path in _pending_migrations(applied):
        sql = path.read_text(encoding="utf-8")
        conn.executescript(sql)
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
            (version, datetime.now(timezone.utc).isoformat()),
        )
        conn.commit()
    conn.close()
